"""This WROLPi as the client of a Worker.  The Worker here is the real service (`worker.service`) with a fake
Whisper: the client's requests are passed to its app, so both sides of the protocol are tested together."""
import asyncio
import json
import re
import uuid
from http import HTTPStatus

import pytest
from aiohttp import web

from worker.hardware import Engine, Gpu, LEGACY
from worker.models import model_directory
from worker.service import Worker, create_app
from wrolpi import worker_client
from wrolpi.common import get_wrolpi_config
from wrolpi.worker_client import normalize_worker_url, WorkerError, WorkerUnreachable, WorkerNotConfigured

WORKER_URL = 'http://worker.test:8090'
RESULT = dict(language='en', duration=4.0, model='small', segments=[dict(start=0.0, end=2.0, text='Hello there.')])


@pytest.mark.parametrize('url,expected', [
    ('http://192.0.2.5:8090', 'http://192.0.2.5:8090'),
    ('  https://worker.local/  ', 'https://worker.local'),
    ('', None),
    ('   ', None),
    (None, None),
])
def test_normalize_worker_url(url, expected):
    assert normalize_worker_url(url) == expected


@pytest.mark.parametrize('url', [
    '192.0.2.5:8090', 'ftp://192.0.2.5', 'http://', 'worker',
    # Shown and logged: no passwords.
    'http://user:secret@192.0.2.5:8090',
    # Only a server, never a path on one.
    'http://192.0.2.5:8090/api/settings', 'http://192.0.2.5:8090?a=b', 'http://192.0.2.5:8090/#x',
])
def test_normalize_worker_url_invalid(url):
    with pytest.raises(ValueError):
        normalize_worker_url(url)


async def test_worker_url_setting(async_client, test_wrolpi_config):
    """The Worker's URL is set, validated, and cleared through the settings API."""
    request, response = await async_client.get('/api/settings')
    assert response.json['worker_url'] is None

    request, response = await async_client.patch('/api/settings', content=json.dumps({'worker_url': '192.0.2.5'}))
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert get_wrolpi_config().worker_url is None

    request, response = await async_client.patch('/api/settings',
                                                 content=json.dumps({'worker_url': 'http://192.0.2.5:8090/'}))
    assert response.status_code == HTTPStatus.NO_CONTENT
    assert get_wrolpi_config().worker_url == 'http://192.0.2.5:8090'
    request, response = await async_client.get('/api/settings')
    assert response.json['worker_url'] == 'http://192.0.2.5:8090'

    # Another setting does not change it.
    request, response = await async_client.patch('/api/settings', content=json.dumps({'download_wait': 5}))
    assert response.status_code == HTTPStatus.NO_CONTENT
    assert get_wrolpi_config().worker_url == 'http://192.0.2.5:8090'

    # An empty string clears it.
    request, response = await async_client.patch('/api/settings', content=json.dumps({'worker_url': ''}))
    assert response.status_code == HTTPStatus.NO_CONTENT
    assert get_wrolpi_config().worker_url is None


class Whisper:
    """The Worker's Whisper, finished by the test."""

    def __init__(self):
        self.started = []
        self.release = asyncio.Event()
        self.error = None

    async def __call__(self, job, set_progress):
        self.started.append(job.id)
        set_progress(50)
        await self.release.wait()
        if self.error:
            raise RuntimeError(self.error)
        return RESULT


@pytest.fixture
async def worker_service(tmp_path, monkeypatch, async_client, test_wrolpi_config):
    """A running Worker that this WROLPi is configured to use.  Yields (the Worker, its Whisper)."""
    models = tmp_path / 'models'
    snapshot = model_directory(models, 'small') / 'snapshots/abc'
    snapshot.mkdir(parents=True)
    (snapshot / 'model.bin').write_bytes(b'model')
    gpu = Gpu('NVIDIA GeForce GTX 980 Ti', '550.163.01', 6144, (5, 2))
    worker = Worker(models, tmp_path / 'work', choose_engine=lambda: Engine('cuda', LEGACY, 'float32', gpu=gpu))
    whisper = Whisper()
    worker.queue.runners['whisper'] = whisper
    app = create_app(worker, name=f'worker_{uuid.uuid4().hex}')
    # asgi_client starts and stops the app around every request; the fixture runs the Worker.
    worker.start = worker.stop = lambda: asyncio.sleep(0)
    worker._engine_task = asyncio.ensure_future(worker._choose_engine())
    await worker.get_engine()
    queue_task = asyncio.ensure_future(worker.queue.run_forever())

    async def http(method, url, params, data, timeout):
        assert url.startswith(WORKER_URL), url
        content = data.read() if hasattr(data, 'read') else data
        _, response = await app.asgi_client.request(method, url[len(WORKER_URL):], params=params, content=content)
        return response.status, response.json

    monkeypatch.setattr(worker_client, '_http', http)
    monkeypatch.setattr(worker_client, 'JOB_WAIT', 0.05)
    get_wrolpi_config().worker_url = WORKER_URL
    yield worker, whisper
    queue_task.cancel()


@pytest.fixture
def audio(tmp_path):
    path = tmp_path / 'audio.opus'
    path.write_bytes(b'the audio')
    return path


async def test_worker_status_api(async_client, worker_service):
    request, response = await async_client.get('/api/worker/status')
    assert response.status_code == HTTPStatus.OK
    assert response.json['url'] == WORKER_URL and response.json['error'] is None
    status = response.json['status']
    assert status['ready'] is True
    assert status['engine']['gpu']['name'] == 'NVIDIA GeForce GTX 980 Ti'
    assert status['models']['small'] is True and status['models']['medium'] is False


async def test_worker_status_api_shows_only_a_workers_status(async_client, worker_service, monkeypatch):
    """Whatever answers at the Worker's URL, only the fields of a Worker's status are passed on."""

    async def http(method, url, *args):
        return 200, dict(ready=True, engine=dict(device='cpu', stack='current', compute_type='int8', reason=None,
                                                 gpu=None, secret='engine'),
                         models=dict(small=True, medium='yes'), queued=None, password='hunter2',
                         downloads=dict(small=dict(status='failed', error='No Internet', secret='x'), base='no'))

    monkeypatch.setattr(worker_client, '_http', http)
    request, response = await async_client.get('/api/worker/status')
    assert response.json['status'] == dict(
        ready=True, engine=dict(device='cpu', stack='current', compute_type='int8', reason=None, gpu=None),
        recommended_model=None, models=dict(small=True, medium=False), running=None, queued=0,
        downloads=dict(small=dict(status='failed', error='No Internet')))


async def test_worker_url_edited_by_hand(async_client, test_wrolpi_config, audio):
    """A URL in wrolpi.yaml that the settings API would have refused is not used."""
    get_wrolpi_config().worker_url = 'http://user:secret@192.0.2.5:8090'
    with pytest.raises(WorkerNotConfigured, match='user name or password'):
        await worker_client.transcribe(audio)


async def test_worker_redirect_is_not_followed(async_client, test_wrolpi_config):
    """The server at the Worker's URL cannot send this WROLPi's requests somewhere else."""
    followed = []

    async def redirect(_):
        raise web.HTTPFound('/elsewhere')

    async def elsewhere(_):
        followed.append(True)
        return web.json_response(dict(ready=True))

    app = web.Application()
    app.add_routes([web.get('/status', redirect), web.get('/elsewhere', elsewhere)])
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        site = web.TCPSite(runner, '127.0.0.1', 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        get_wrolpi_config().worker_url = f'http://127.0.0.1:{port}'
        with pytest.raises(WorkerError, match='The Worker answered 302'):
            await worker_client.get_worker_status()
        request, response = await async_client.get('/api/worker/status')
        assert response.json['status'] is None and response.json['error'] == 'The Worker answered 302'
    finally:
        await runner.cleanup()
    assert followed == []


async def test_worker_status_api_not_configured(async_client, test_wrolpi_config):
    request, response = await async_client.get('/api/worker/status')
    assert response.status_code == HTTPStatus.OK
    assert response.json == dict(url=None, status=None, error=None)


async def test_worker_status_api_unreachable(async_client, test_wrolpi_config):
    """A Worker that does not answer is reported, not raised: the Settings page shows why."""
    # Nothing listens on port 1.
    get_wrolpi_config().worker_url = 'http://127.0.0.1:1'
    request, response = await async_client.get('/api/worker/status')
    assert response.status_code == HTTPStatus.OK
    assert response.json['status'] is None
    assert 'Cannot reach the Worker at http://127.0.0.1:1' in response.json['error']


async def test_worker_download_model_api(async_client, worker_service, wrol_mode_fixture):
    worker, whisper = worker_service
    worker.queue.runners['download'] = whisper
    request, response = await async_client.post('/api/worker/models/medium/download')
    assert response.status_code == HTTPStatus.OK, response.json
    assert response.json['job']['kind'] == 'download' and response.json['job']['params'] == dict(model='medium')

    # The Worker's own refusal is passed on.
    request, response = await async_client.post('/api/worker/models/huge/download')
    assert response.status_code == HTTPStatus.BAD_GATEWAY
    assert 'Unknown model: huge' in response.json['error']
    # Not a name: never put in a request to the Worker.
    request, response = await async_client.post('/api/worker/models/..%2Fstatus/download')
    assert response.status_code in (HTTPStatus.BAD_GATEWAY, HTTPStatus.NOT_FOUND)
    assert 'Unknown model' not in json.dumps(response.json)

    # Downloading needs the Internet.
    await wrol_mode_fixture(True)
    request, response = await async_client.post('/api/worker/models/medium/download')
    assert response.status_code == HTTPStatus.FORBIDDEN
    await wrol_mode_fixture(False)


async def test_transcribe(worker_service, audio):
    """The audio is sent, the job is asked for until it is done, and its result is returned."""
    worker, whisper = worker_service
    updates = []
    task = asyncio.ensure_future(worker_client.transcribe(audio, model='small', language='en',
                                                          on_update=updates.append))
    while not whisper.started:
        await asyncio.sleep(0.01)
    # Asked for several times while the Worker transcribes.
    await asyncio.sleep(0.3)
    assert not task.done()
    whisper.release.set()
    assert await asyncio.wait_for(task, 10) == RESULT

    job = next(iter(worker.queue.jobs.values()))
    assert job.params == dict(model='small', language='en')
    statuses = [i['status'] for i in updates]
    assert statuses[0] == 'queued' and statuses[-1] == 'done' and 'running' in statuses
    assert any(i['progress'] == 50 for i in updates)
    assert len(whisper.started) == 1


async def test_transcribe_not_configured(async_client, test_wrolpi_config, audio):
    with pytest.raises(WorkerNotConfigured):
        await worker_client.transcribe(audio)


async def test_transcribe_job_fails(worker_service, audio):
    worker, whisper = worker_service
    whisper.error = 'CUDA failed with error out of memory'
    whisper.release.set()
    with pytest.raises(WorkerError, match='CUDA failed with error out of memory'):
        await asyncio.wait_for(worker_client.transcribe(audio, model='small'), 10)


async def test_transcribe_refused(worker_service, audio):
    """The Worker's reason for refusing a job is the error."""
    with pytest.raises(WorkerError, match='The medium model has not been downloaded to this Worker.'):
        await worker_client.transcribe(audio, model='medium')


async def test_transcribe_resends_a_lost_job(worker_service, audio):
    """A Worker that restarted has forgotten the job: it is sent again, not failed."""
    worker, whisper = worker_service
    task = asyncio.ensure_future(worker_client.transcribe(audio, model='small'))
    while not whisper.started:
        await asyncio.sleep(0.01)
    # The Worker "restarts": it forgets every job.
    first = next(iter(worker.queue.jobs.values()))
    worker.queue.jobs.clear()

    # The same job is sent again.
    while not worker.queue.jobs:
        await asyncio.sleep(0.01)
    again = next(iter(worker.queue.jobs.values()))
    assert again is not first and again.id == first.id
    whisper.release.set()
    assert await asyncio.wait_for(task, 10) == RESULT
    assert len(whisper.started) == 2


async def test_transcribe_waits_for_an_unreachable_worker(worker_service, audio, monkeypatch):
    """A Worker that stops answering for a while (the network dropped) is asked again."""
    worker, whisper = worker_service
    http = worker_client._http
    failures = []

    async def flaky_http(method, url, *args):
        if method == 'GET' and len(failures) < 3:
            failures.append(url)
            raise asyncio.TimeoutError()
        return await http(method, url, *args)

    monkeypatch.setattr(worker_client, '_http', flaky_http)
    whisper.release.set()
    assert await asyncio.wait_for(worker_client.transcribe(audio, model='small'), 10) == RESULT
    assert len(failures) == 3


async def test_transcribe_gives_up_on_an_unreachable_worker(worker_service, audio, monkeypatch):
    http = worker_client._http

    async def dead_http(method, url, *args):
        if method == 'GET':
            raise asyncio.TimeoutError()
        return await http(method, url, *args)

    monkeypatch.setattr(worker_client, '_http', dead_http)
    monkeypatch.setattr(worker_client, 'UNREACHABLE_TIMEOUT', 0.1)
    with pytest.raises(WorkerUnreachable, match='Cannot reach the Worker'):
        await asyncio.wait_for(worker_client.transcribe(audio, model='small'), 10)


async def test_cancelled_transcribe_cancels_the_workers_job(worker_service, audio):
    """Cancelling the Job here must not leave the Worker's GPU transcribing for nobody."""
    worker, whisper = worker_service
    task = asyncio.ensure_future(worker_client.transcribe(audio, model='small'))
    while not whisper.started:
        await asyncio.sleep(0.01)
    job = next(iter(worker.queue.jobs.values()))
    assert job.status == 'running'

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert job.status == 'cancelled'


@pytest.mark.asyncio
async def test_requests_name_this_wrolpi(async_client, test_wrolpi_config):
    """Every request carries this WROLPi's name at the Worker, which is how the Worker gives each WROLPi a turn."""
    seen = []

    async def handler(request):
        seen.append(request.headers.get(worker_client.CLIENT_HEADER))
        return web.json_response({'ready': True})

    app = web.Application()
    app.router.add_get('/status', handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    try:
        port = site._server.sockets[0].getsockname()[1]
        get_wrolpi_config().worker_url = f'http://127.0.0.1:{port}'
        await worker_client.get_worker_status()
        await worker_client.get_worker_status()
    finally:
        await runner.cleanup()

    # The same name each time, and one the Worker accepts.
    assert seen == [worker_client.CLIENT_ID] * 2
    assert re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', worker_client.CLIENT_ID)


async def test_transcribe_waits_for_a_worker_that_is_starting(worker_service, audio, monkeypatch):
    """A Worker that is still testing its GPU cannot choose a model yet: the job is sent again until it can."""
    worker, whisper = worker_service
    engine, worker.engine = worker.engine, None
    http = worker_client._http
    answers = []

    async def counting_http(method, url, *args):
        status, body = await http(method, url, *args)
        if method == 'POST':
            answers.append(status)
            if len(answers) == 3:
                worker.engine = engine  # The test finished.
        return status, body

    monkeypatch.setattr(worker_client, '_http', counting_http)
    whisper.release.set()
    # No model is named, as when a Video's captions are generated.  The engine recommends large-v3-turbo,
    # which this Worker does not have: that refusal is what shows the fourth request got past "starting".
    with pytest.raises(WorkerError, match='large-v3-turbo model has not been downloaded'):
        await asyncio.wait_for(worker_client.transcribe(audio), 10)
    assert answers == [503, 503, 503, 409]


async def test_transcribe_gives_up_on_a_worker_that_never_starts(worker_service, audio, monkeypatch):
    worker, _ = worker_service
    worker.engine = None
    monkeypatch.setattr(worker_client, 'UNREACHABLE_TIMEOUT', 0.1)
    with pytest.raises(WorkerUnreachable, match='starting'):
        await asyncio.wait_for(worker_client.transcribe(audio), 10)
