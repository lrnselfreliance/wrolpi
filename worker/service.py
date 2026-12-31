"""The Worker's HTTP service.

    GET    /status                    How this Worker transcribes, its models, and its queue.
    POST   /jobs/whisper              Transcribe the audio in the body.  ?model= ?language=
    GET    /jobs/<id>                 A job, with its result once done.  ?wait= seconds to wait for it to finish.
    DELETE /jobs/<id>                 Cancel a job.
    GET    /jobs                      Every job, without results.
    POST   /models/<model>/download   Download a model (the only request that uses the Internet).

A WROLPi asks `GET /jobs/<id>?wait=30` again and again until the job is finished.
"""
import asyncio
import json
import logging
import pathlib
import re
from collections import deque
from http import HTTPStatus
from typing import Callable, Optional, Sequence

from sanic import Request, Sanic, response

from worker import hardware
from worker.hardware import Engine
from worker.jobs import DONE, Job, JobQueue
from worker.models import MODELS, is_downloaded

logger = logging.getLogger(__name__)

# The longest one request may wait for a job.
MAX_WAIT = 60
# An hour of the audio a WROLPi sends is about 11 MB.
MAX_UPLOAD = 1024 ** 3
# The header in which a WROLPi names itself, so the WROLPi that share this Worker take turns (see `worker.jobs`).
CLIENT_HEADER = 'X-WROLPi-Client'
CLIENT_PATTERN = re.compile(r'[A-Za-z0-9_.-]{1,64}')


class Worker:

    def __init__(self, models: pathlib.Path, work_directory: pathlib.Path,
                 choose_engine: Callable[[], Engine] = hardware.choose_engine):
        self.models = models
        self.choose_engine = choose_engine
        self.engine: Optional[Engine] = None
        self.queue = JobQueue(work_directory, dict(whisper=self.run_whisper, download=self.run_download))
        self._engine_task: Optional[asyncio.Task] = None
        self._queue_task: Optional[asyncio.Task] = None

    async def start(self):
        self.models.mkdir(parents=True, exist_ok=True)
        self._engine_task = asyncio.ensure_future(self._choose_engine())
        self._queue_task = asyncio.ensure_future(self.queue.run_forever())

    async def stop(self):
        for task in (self._queue_task, self._engine_task):
            if task:
                task.cancel()
        await asyncio.gather(*(i for i in (self._queue_task, self._engine_task) if i), return_exceptions=True)

    async def _choose_engine(self):
        # Slow (it loads a model for each stack it tries); jobs that arrive meanwhile wait for it.
        self.engine = await asyncio.to_thread(self.choose_engine)

    async def get_engine(self) -> Engine:
        await self._engine_task
        return self.engine

    def status(self) -> dict:
        engine = self.engine
        return dict(
            # False while the Worker is testing its GPU.
            ready=engine is not None,
            engine=engine.__json__() if engine else None,
            recommended_model=hardware.recommended_model(engine) if engine else None,
            models={i: is_downloaded(self.models, i) for i in MODELS},
            running=self.queue.running.id if self.queue.running else None,
            queued=len(self.queue.queued),
            downloads=self.downloads(),
        )

    def downloads(self) -> dict:
        """The model downloads that are not finished, or that failed: {model: {status, error}}.  A model that was
        downloaded is in `models`."""
        downloads = dict()
        for job in self.queue.jobs.values():  # Oldest first: a later try of a model replaces the earlier.
            if job.kind == 'download':
                downloads[job.params['model']] = dict(status=job.status, error=job.error)
        return {k: v for k, v in downloads.items() if v['status'] != DONE}

    # Runners.

    async def run_command(self, cmd: Sequence, env: dict, set_progress: Callable[[float], None]):
        """Run a `worker.transcribe` command, following the progress it prints.  Killed when cancelled."""
        process = await asyncio.create_subprocess_exec(*map(str, cmd), env=env, stdout=asyncio.subprocess.PIPE,
                                                       stderr=asyncio.subprocess.PIPE)
        errors = deque(maxlen=20)

        async def read_progress():
            async for line in process.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict) and 'progress' in message:
                    set_progress(message['progress'])

        async def read_errors():
            async for line in process.stderr:
                errors.append(line.decode(errors='replace').rstrip())

        try:
            await asyncio.gather(read_progress(), read_errors())
            code = await process.wait()
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        if code != 0:
            # The last line of a traceback is the error itself.
            raise RuntimeError(errors[-1] if errors else f'The {cmd[3]} command exited with {code}')

    async def run_whisper(self, job: Job, set_progress: Callable[[float], None]) -> dict:
        engine = await self.get_engine()
        output = job.directory / 'result.json'
        cmd = [engine.stack.python, '-m', 'worker.transcribe', 'transcribe', '--audio', job.directory / 'input',
               '--output', output, '--model', job.params['model'], '--models', self.models,
               '--device', engine.device, '--compute-type', engine.compute_type]
        if job.params.get('language'):
            cmd += ['--language', job.params['language']]
        await self.run_command(cmd, engine.stack.environment(), set_progress)
        return json.loads(output.read_text())

    async def run_download(self, job: Job, set_progress: Callable[[float], None]) -> dict:
        stack = hardware.CURRENT
        cmd = [stack.python, '-m', 'worker.transcribe', 'download', '--model', job.params['model'],
               '--models', self.models]
        await self.run_command(cmd, stack.environment(), set_progress)
        return dict(model=job.params['model'])


def client_of(request: Request) -> str:
    """Which client sent a request: the name it gave itself, or else its address.

    Only used to share the queue fairly.  An address alone can be shared by several WROLPi (behind NAT, or as
    Docker forwards them), which would then share one turn."""
    name = request.headers.get(CLIENT_HEADER) or ''
    if CLIENT_PATTERN.fullmatch(name):
        return name
    return request.remote_addr or request.ip or ''


def error(message: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST):
    return response.json(dict(error=message), status=status)


def create_app(worker: Worker, name: str = 'wrolpi_worker') -> Sanic:
    app = Sanic(name)
    # sanic-ext, where it is installed, would add OpenAPI docs and more, for nothing.
    app.config.AUTO_EXTEND = False
    app.config.REQUEST_MAX_SIZE = MAX_UPLOAD
    app.config.REQUEST_TIMEOUT = 600
    app.config.RESPONSE_TIMEOUT = MAX_WAIT * 2
    app.ctx.worker = worker

    @app.before_server_start
    async def start(app_):
        await app_.ctx.worker.start()

    @app.after_server_stop
    async def stop(app_):
        await app_.ctx.worker.stop()

    @app.get('/status')
    async def status(_: Request):
        return response.json(worker.status())

    @app.get('/jobs')
    async def jobs(_: Request):
        return response.json(dict(jobs=[dict(worker.queue.describe(i), result=None)
                                        for i in worker.queue.jobs.values()]))

    @app.post('/jobs/whisper')
    async def whisper(request: Request):
        if not request.body:
            return error('The body must be the audio to transcribe.')
        model = request.args.get('model')
        if not model:
            if not worker.engine:
                # Choosing the engine (testing the GPU) can take longer than a request may wait.  The client
                # tries again.
                return error('The Worker is starting: it is testing its GPU.', HTTPStatus.SERVICE_UNAVAILABLE)
            model = hardware.recommended_model(worker.engine)
        if model not in MODELS:
            return error(f'Unknown model: {model}.  The models are: {", ".join(MODELS)}')
        if not is_downloaded(worker.models, model):
            return error(f'The {model} model has not been downloaded to this Worker.', HTTPStatus.CONFLICT)
        params = dict(model=model, language=request.args.get('language') or None)
        job = await worker.queue.submit('whisper', params, request.body, client=client_of(request))
        return response.json(worker.queue.describe(job))

    @app.post('/models/<model>/download')
    async def download(request: Request, model: str):
        if model not in MODELS:
            return error(f'Unknown model: {model}.  The models are: {", ".join(MODELS)}')
        job = await worker.queue.submit('download', dict(model=model), client=client_of(request))
        return response.json(worker.queue.describe(job))

    @app.get('/jobs/<job_id>')
    async def get_job(request: Request, job_id: str):
        job = worker.queue.get(job_id)
        if not job:
            return error('No such job.  The Worker may have restarted: send the job again.', HTTPStatus.NOT_FOUND)
        try:
            wait = min(float(request.args.get('wait', 0)), MAX_WAIT)
        except ValueError:
            return error('wait must be a number of seconds.')
        if wait > 0:
            await worker.queue.wait(job, wait)
        return response.json(worker.queue.describe(job))

    @app.delete('/jobs/<job_id>')
    async def cancel_job(request: Request, job_id: str):
        job = worker.queue.get(job_id)
        if not job:
            return error('No such job.', HTTPStatus.NOT_FOUND)
        # Only for the client that asks: the same job may be another client's too.
        await worker.queue.cancel(job, client=client_of(request))
        return response.json(worker.queue.describe(job))

    return app
