"""Client of a WROLPi Worker (worker/): a service, usually on another computer, that runs heavy jobs such as Whisper.

This WROLPi always connects to the Worker; the Worker never connects back.  A job is sent, then asked for until it is
finished (`GET /jobs/<id>?wait=`).  The Worker identifies a job by its input, so sending it again (the Worker
restarted and forgot it) continues or repeats the same job.
"""
import asyncio
import pathlib
import re
import time
import uuid
from http import HTTPStatus
from typing import Callable, Optional, Tuple
from urllib.parse import urlparse

import aiohttp
from sanic import Blueprint
from sanic.request import Request
from sanic_ext.extensions.openapi import openapi

from wrolpi.api_utils import json_response
from wrolpi.common import logger, get_wrolpi_config, aiohttp_session, wrol_mode_check
from wrolpi.errors import APIError
from wrolpi.vars import PYTEST

logger = logger.getChild(__name__)

# A request that does not wait for a job.
REQUEST_TIMEOUT = 30
# How long one request waits for a job to finish; the Worker answers sooner when it does.
JOB_WAIT = 30
# Sending a job uploads its input.
UPLOAD_TIMEOUT = 30 * 60
# A Worker that cannot be reached (it is restarting, the network dropped) is tried again for this long.
UNREACHABLE_TIMEOUT = 15 * 60
# This WROLPi's name at the Worker, which gives each of its clients a turn.  Random, and new each time this process
# starts: it says nothing about this WROLPi, and the Worker needs it only while it holds this process's jobs.
CLIENT_HEADER = 'X-WROLPi-Client'
CLIENT_ID = uuid.uuid4().hex
RETRY_SLEEP = 0.01 if PYTEST else 10
# A model's name is put in the path of a request to the Worker.
MODEL_PATTERN = re.compile(r'[a-z0-9][a-z0-9.-]{0,40}')


class WorkerError(APIError):
    code = 'WORKER_ERROR'
    summary = 'The Worker failed.'
    status_code = HTTPStatus.BAD_GATEWAY


class WorkerNotConfigured(WorkerError):
    code = 'WORKER_NOT_CONFIGURED'
    summary = 'No Worker is configured.  Set the Worker URL in Settings.'
    status_code = HTTPStatus.BAD_REQUEST


class WorkerUnreachable(WorkerError):
    code = 'WORKER_UNREACHABLE'
    summary = 'The Worker cannot be reached.'


class WorkerStarting(WorkerUnreachable):
    code = 'WORKER_STARTING'
    summary = 'The Worker is starting.'


class WorkerJobLost(WorkerError):
    """The Worker does not know the job; it restarted."""
    code = 'WORKER_JOB_LOST'
    summary = 'The Worker no longer has the job.'


def normalize_worker_url(url: Optional[str]) -> Optional[str]:
    """The URL as it is saved: 'http://host[:port]', None when empty.

    @raise ValueError: when it is anything else."""
    url = (url or '').strip().rstrip('/')
    if not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ValueError('Worker URL must start with http:// or https://, like http://192.0.2.5:8090')
    if parsed.username or parsed.password:
        # The URL is logged, and shown in Settings.
        raise ValueError('Worker URL must not contain a user name or password')
    if parsed.path or parsed.query or parsed.fragment:
        raise ValueError('Worker URL must not have a path, like http://192.0.2.5:8090')
    return url


def get_worker_url() -> str:
    """The configured Worker.  Validated here too: wrolpi.yaml may have been edited by hand.

    @raise WorkerNotConfigured: when there is none, or it is not a URL a Worker can have."""
    try:
        url = normalize_worker_url(get_wrolpi_config().worker_url)
    except ValueError as e:
        raise WorkerNotConfigured(str(e))
    if not url:
        raise WorkerNotConfigured()
    return url


def _only(value, keys: tuple) -> Optional[dict]:
    """The named keys of a dict from the Worker; None when it is not a dict."""
    return {i: value.get(i) for i in keys} if isinstance(value, dict) else None


def describe_worker_status(status: dict) -> dict:
    """The parts of a Worker's status that WROLPi shows; anything else the server at that URL sent is dropped."""
    engine = _only(status.get('engine'), ('device', 'stack', 'compute_type', 'reason', 'gpu'))
    if engine:
        engine['gpu'] = _only(engine['gpu'], ('name', 'driver', 'memory_mib', 'compute_capability'))
    models = status.get('models')
    downloads = status.get('downloads')
    return dict(
        ready=status.get('ready') is True,
        engine=engine,
        recommended_model=status.get('recommended_model'),
        models={str(k): v is True for k, v in models.items()} if isinstance(models, dict) else {},
        running=status.get('running'),
        queued=status.get('queued') or 0,
        # Model downloads that are not finished, or that failed.
        downloads={str(k): _only(v, ('status', 'error')) for k, v in downloads.items() if isinstance(v, dict)}
        if isinstance(downloads, dict) else {},
    )


async def _http(method: str, url: str, params: dict, data, timeout: int) -> Tuple[int, object]:
    """One HTTP request; returns (status, the JSON body).

    A redirect is never followed: a Worker does not redirect, and the server at that URL must not choose where
    this WROLPi's requests go."""
    async with aiohttp_session(timeout) as session:
        async with session.request(method, url, params=params, data=data, allow_redirects=False,
                                   headers={CLIENT_HEADER: CLIENT_ID}) as response:
            if 300 <= response.status < 400:
                return response.status, None
            return response.status, await response.json(content_type=None)


async def worker_request(method: str, path: str, params: dict = None, data=None,
                         timeout: int = REQUEST_TIMEOUT) -> dict:
    """Send one request to the Worker; returns its JSON.

    @raise WorkerUnreachable: no answer.
    @raise WorkerJobLost: the Worker has no such job.
    @raise WorkerError: the Worker refused, with its reason."""
    url = get_worker_url()
    params = {k: str(v) for k, v in (params or {}).items() if v is not None}
    try:
        status, body = await _http(method, f'{url}{path}', params, data, timeout)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
        raise WorkerUnreachable(f'Cannot reach the Worker at {url}: {e or type(e).__name__}') from e
    if status == HTTPStatus.NOT_FOUND:
        raise WorkerJobLost()
    if status == HTTPStatus.SERVICE_UNAVAILABLE:
        error = body.get('error') if isinstance(body, dict) else None
        raise WorkerStarting(error or 'The Worker is not ready')
    if status >= 300 or not isinstance(body, dict):
        error = body.get('error') if isinstance(body, dict) else None
        raise WorkerError(error or f'The Worker answered {status}')
    return body


async def get_worker_status() -> dict:
    return await worker_request('GET', '/status', timeout=10)


async def _send_whisper(audio: pathlib.Path, model: Optional[str], language: Optional[str]) -> dict:
    """Send the audio as a job.  A Worker that is starting (it is testing its GPU) is asked again until it is
    ready; one that cannot be reached at all fails at once."""
    started = time.monotonic()
    while True:
        try:
            with audio.open('rb') as fh:
                return await worker_request('POST', '/jobs/whisper', params=dict(model=model, language=language),
                                            data=fh, timeout=UPLOAD_TIMEOUT)
        except WorkerStarting:
            if time.monotonic() - started > UNREACHABLE_TIMEOUT:
                raise
            await asyncio.sleep(RETRY_SLEEP)


async def cancel_worker_job(job_id: str):
    """Ask the Worker to stop a job.  Never raises: the job may be gone, or the Worker with it."""
    try:
        await worker_request('DELETE', f'/jobs/{job_id}', timeout=10)
    except Exception as e:
        logger.warning(f'Could not cancel Worker job {job_id}', exc_info=e)


async def transcribe(audio: pathlib.Path, model: str = None, language: str = None,
                     on_update: Callable[[dict], None] = None) -> dict:
    """Have the Worker transcribe `audio` with Whisper; returns {language, duration, model, segments}.

    `on_update` is called with the Worker's job each time it is asked for.  Cancelling this coroutine cancels the
    job on the Worker.

    @raise WorkerError: the job failed, or the Worker could not be reached for too long."""
    job = await _send_whisper(audio, model, language)
    last_answer = time.monotonic()
    try:
        while True:
            if on_update:
                on_update(job)
            if job['status'] == 'done':
                return job['result']
            if job['status'] in ('failed', 'cancelled'):
                raise WorkerError(job.get('error') or f'The Worker {job["status"]} the job')
            try:
                job = await worker_request('GET', f'/jobs/{job["id"]}', params=dict(wait=JOB_WAIT),
                                           timeout=JOB_WAIT * 2)
            except WorkerJobLost:
                logger.warning('The Worker lost the job (it restarted); sending it again')
                job = await _send_whisper(audio, model, language)
            except WorkerUnreachable:
                if time.monotonic() - last_answer > UNREACHABLE_TIMEOUT:
                    raise
                await asyncio.sleep(RETRY_SLEEP)
                continue
            last_answer = time.monotonic()
    except asyncio.CancelledError:
        # Shielded: this task is being cancelled, and the request must still be sent.
        await asyncio.shield(cancel_worker_job(job['id']))
        raise


worker_bp = Blueprint('Worker', url_prefix='/api/worker')


def error_message(e: Exception) -> str:
    """What went wrong, in words.  An APIError raised without a message only names its HTTP status ("Bad
    Gateway"); its summary says more."""
    message = str(e)
    if isinstance(e, APIError) and message == HTTPStatus(e.status_code).phrase:
        return e.summary
    return message or type(e).__name__


@worker_bp.get('/status')
@openapi.description("The configured Worker's status: its GPU, models, and queue.  `status` is null (and `error` "
                     "says why) when no Worker is configured or it cannot be reached.")
async def worker_status_request(_: Request):
    url = get_wrolpi_config().worker_url
    status = error = None
    if url:
        try:
            status = describe_worker_status(await get_worker_status())
        except WorkerError as e:
            error = error_message(e)
    return json_response({'url': url, 'status': status, 'error': error})


@worker_bp.post('/models/<model:str>/download')
@openapi.description('Have the Worker download a Whisper model.  The Worker needs the Internet for this.')
@wrol_mode_check
async def worker_download_model_request(_: Request, model: str):
    if not MODEL_PATTERN.fullmatch(model):
        raise WorkerError('Not the name of a model')
    job = await worker_request('POST', f'/models/{model}/download')
    return json_response({'job': _only(job, ('id', 'kind', 'params', 'status', 'progress', 'error'))})
