import asyncio
import os
import subprocess
import sys
import time
import uuid

import pytest
import yaml

from worker import hardware, jobs as worker_jobs
from worker.__main__ import is_enabled, main
from worker.hardware import CURRENT, LEGACY, Engine, Gpu, Stack
from worker.jobs import CANCELLED, DONE, FAILED, QUEUED, RUNNING, JobQueue, job_id
from worker.models import MODELS, choose_compute_type, is_downloaded, model_directory
from worker.service import MAX_WAIT, Worker, create_app

GTX_980_TI = Gpu('NVIDIA GeForce GTX 980 Ti', '550.163.01', 6144, (5, 2))
RTX_3060 = Gpu('NVIDIA GeForce RTX 3060', '550.163.01', 12288, (8, 6))
GTX_770 = Gpu('NVIDIA GeForce GTX 770', '470.256.02', 2048, (3, 0))


def download(models, model: str):
    """Make `model` look downloaded, as Hugging Face lays it out."""
    snapshot = model_directory(models, model) / 'snapshots/abc123'
    snapshot.mkdir(parents=True)
    (snapshot / 'model.bin').write_bytes(b'model')
    (model_directory(models, model) / 'blobs').mkdir()


# Models.


def test_is_downloaded(tmp_path):
    assert not is_downloaded(tmp_path, 'small')
    download(tmp_path, 'small')
    assert is_downloaded(tmp_path, 'small')
    assert not is_downloaded(tmp_path, 'medium')


def test_interrupted_download_is_not_downloaded(tmp_path):
    download(tmp_path, 'small')
    (model_directory(tmp_path, 'small') / 'blobs/abc.incomplete').write_bytes(b'part')
    assert not is_downloaded(tmp_path, 'small')


def test_choose_compute_type():
    assert choose_compute_type('cuda', {'float16', 'float32', 'int8'}) == 'float16'
    # A GTX 980 Ti supports only float32.
    assert choose_compute_type('cuda', {'float32'}) == 'float32'
    assert choose_compute_type('cuda', set()) is None
    assert choose_compute_type('cpu', {'float32'}) == 'int8'


# Hardware.


@pytest.mark.parametrize('capability,current,legacy', [
    ((3, 0), False, False),  # GTX 770
    ((3, 5), False, True),  # GTX 780
    ((5, 2), False, True),  # GTX 980 Ti
    ((6, 1), False, True),  # GTX 1080
    ((7, 5), True, True),  # RTX 2080
    ((8, 9), True, True),  # RTX 4090
    ((12, 0), True, False),  # RTX 5090
    (None, True, True),  # A driver too old to say.
])
def test_stack_supports(capability, current, legacy):
    assert CURRENT.supports(capability) is current
    assert LEGACY.supports(capability) is legacy


def fake_nvidia_smi(monkeypatch, outputs: dict):
    """`outputs` maps the fields asked of nvidia-smi to (return code, stdout)."""

    def run(cmd, **_):
        assert cmd[0] == 'nvidia-smi'
        fields = cmd[1].split('=', 1)[1]
        code, stdout = outputs.get(fields, (1, ''))
        return subprocess.CompletedProcess(cmd, code, stdout, '')

    monkeypatch.setattr(hardware.subprocess, 'run', run)


def test_detect_gpu(monkeypatch):
    fake_nvidia_smi(monkeypatch, {
        'name,driver_version,memory.total,compute_cap': (0, 'NVIDIA GeForce GTX 980 Ti, 550.163.01, 6144, 5.2\n'),
    })
    assert hardware.detect_gpu() == GTX_980_TI


def test_detect_gpu_old_driver(monkeypatch):
    """A driver that does not know `compute_cap` fails the whole query; the GPU is still found."""
    fake_nvidia_smi(monkeypatch, {'name,driver_version,memory.total': (0, 'GeForce GTX 770, 470.256.02, 2048\n')})
    assert hardware.detect_gpu() == Gpu('GeForce GTX 770', '470.256.02', 2048, None)


def test_detect_gpu_none(monkeypatch):
    fake_nvidia_smi(monkeypatch, {})
    assert hardware.detect_gpu() is None

    def missing(*_, **__):
        raise FileNotFoundError('nvidia-smi')

    monkeypatch.setattr(hardware.subprocess, 'run', missing)
    assert hardware.detect_gpu() is None


@pytest.fixture
def self_tests(monkeypatch):
    """Decide which (stack, device) self-tests pass; records those that were run."""
    ran = []

    def make(gpu, passing: dict):
        def self_test(stack, device):
            ran.append((stack.name, device))
            compute_type = passing.get((stack.name, device))
            return (compute_type, '') if compute_type else (None, f'{stack.name} {device} failed')

        monkeypatch.setattr(hardware, 'detect_gpu', lambda: gpu)
        monkeypatch.setattr(hardware, 'self_test', self_test)
        return ran

    return make


def test_choose_engine_no_gpu(self_tests):
    ran = self_tests(None, {('current', 'cpu'): 'int8'})
    engine = hardware.choose_engine()
    assert (engine.device, engine.stack, engine.compute_type) == ('cpu', CURRENT, 'int8')
    assert engine.reason == 'No NVIDIA GPU was found.'
    assert ran == [('current', 'cpu')]


def test_choose_engine_old_gpu_uses_legacy(self_tests):
    """The current stack has no code for a GTX 980 Ti: it is not tried."""
    ran = self_tests(GTX_980_TI, {('legacy', 'cuda'): 'float32'})
    engine = hardware.choose_engine()
    assert (engine.device, engine.stack, engine.compute_type) == ('cuda', LEGACY, 'float32')
    assert engine.reason is None and engine.gpu == GTX_980_TI
    assert ran == [('legacy', 'cuda')]


def test_choose_engine_new_gpu_uses_current(self_tests):
    ran = self_tests(RTX_3060, {('current', 'cuda'): 'float16', ('legacy', 'cuda'): 'float16'})
    engine = hardware.choose_engine()
    assert (engine.device, engine.stack, engine.compute_type) == ('cuda', CURRENT, 'float16')
    assert ran == [('current', 'cuda')]


def test_choose_engine_falls_back_to_legacy(self_tests):
    """A GPU both stacks could use, with a driver too old for the current one."""
    ran = self_tests(RTX_3060, {('legacy', 'cuda'): 'float16'})
    engine = hardware.choose_engine()
    assert (engine.device, engine.stack) == ('cuda', LEGACY)
    assert ran == [('current', 'cuda'), ('legacy', 'cuda')]


def test_choose_engine_gpu_fails_every_stack(self_tests):
    ran = self_tests(RTX_3060, {('current', 'cpu'): 'int8'})
    engine = hardware.choose_engine()
    assert (engine.device, engine.stack, engine.compute_type) == ('cpu', CURRENT, 'int8')
    assert engine.gpu == RTX_3060
    # The reason names the GPU, its driver, and each stack's error.
    for text in ('RTX 3060', '550.163.01', 'current: current cuda failed', 'legacy: legacy cuda failed'):
        assert text in engine.reason
    assert ran == [('current', 'cuda'), ('legacy', 'cuda'), ('current', 'cpu')]


def test_choose_engine_gpu_too_old(self_tests):
    ran = self_tests(GTX_770, {('current', 'cpu'): 'int8'})
    engine = hardware.choose_engine()
    assert engine.device == 'cpu'
    assert engine.reason == 'NVIDIA GeForce GTX 770 is too old for GPU transcription.'
    assert ran == [('current', 'cpu')]


def test_choose_engine_cpu_self_test_fails(self_tests):
    """The CPU is still offered; the reason says its self-test failed."""
    self_tests(None, {})
    engine = hardware.choose_engine()
    assert (engine.device, engine.compute_type) == ('cpu', 'int8')
    assert 'current cpu failed' in engine.reason


def fake_stack(tmp_path, monkeypatch, script: str) -> Stack:
    """A stack whose Python is a script; it is run in place of `python -m worker.transcribe ...`."""
    monkeypatch.setattr(hardware, 'WORKER_DIRECTORY', tmp_path)
    python = tmp_path / 'fake/bin/python'
    python.parent.mkdir(parents=True)
    python.write_text(f'#!{sys.executable}\n{script}')
    python.chmod(0o755)
    return Stack('fake', oldest=(3, 5))


def test_self_test_passes(tmp_path, monkeypatch):
    stack = fake_stack(tmp_path, monkeypatch, '''
import json, sys
assert sys.argv[1:4] == ['-m', 'worker.transcribe', 'self-test'], sys.argv
assert sys.argv[-1] == 'cuda'
print('a library warning')
print(json.dumps(dict(ok=True, compute_type='float32')))
''')
    assert hardware.self_test(stack, 'cuda') == ('float32', '')


def test_self_test_fails_with_the_error(tmp_path, monkeypatch):
    stack = fake_stack(tmp_path, monkeypatch, '''
import sys
print('Traceback (most recent call last):', file=sys.stderr)
print('RuntimeError: parallel_for failed: cudaErrorNoKernelImageForDevice', file=sys.stderr)
sys.exit(1)
''')
    assert hardware.self_test(stack, 'cuda') == (
        None, 'RuntimeError: parallel_for failed: cudaErrorNoKernelImageForDevice')


def test_self_test_missing_stack(tmp_path, monkeypatch):
    """The legacy stack is not installed on every architecture."""
    monkeypatch.setattr(hardware, 'WORKER_DIRECTORY', tmp_path)
    compute_type, error = hardware.self_test(LEGACY, 'cuda')
    assert compute_type is None and error


def test_stack_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(hardware, 'WORKER_DIRECTORY', tmp_path)
    for library in ('cublas', 'cudnn'):
        (tmp_path / f'legacy/lib/python3.12/site-packages/nvidia/{library}/lib').mkdir(parents=True)
    env = LEGACY.environment()
    assert env['LD_LIBRARY_PATH'] == ':'.join(
        str(tmp_path / f'legacy/lib/python3.12/site-packages/nvidia/{i}/lib') for i in ('cublas', 'cudnn'))
    # `python -m worker.transcribe` must find this package.
    assert (hardware.PACKAGE_DIRECTORY / 'worker/transcribe.py').is_file()
    assert env['PYTHONPATH'] == str(hardware.PACKAGE_DIRECTORY)


def test_recommended_model():
    assert hardware.recommended_model(Engine('cuda', LEGACY, 'float32', gpu=GTX_980_TI)) == 'large-v3-turbo'
    assert hardware.recommended_model(Engine('cuda', LEGACY, 'float32', gpu=GTX_770)) == 'small'
    assert hardware.recommended_model(Engine('cpu', CURRENT, 'int8', gpu=GTX_980_TI)) == 'small'
    assert hardware.recommended_model(Engine('cpu', CURRENT, 'int8')) == 'small'


# Jobs.


class Runner:
    """A job runner the test finishes by hand."""

    def __init__(self):
        self.started = []
        self.release = asyncio.Event()
        self.error = None

    async def __call__(self, job, set_progress):
        self.started.append(job.id)
        set_progress(50)
        await self.release.wait()
        if self.error:
            raise self.error
        return dict(ran=job.params)


@pytest.fixture
def runner():
    return Runner()


@pytest.fixture
def queue(tmp_path, runner):
    return JobQueue(tmp_path / 'work', dict(whisper=runner))


def test_job_id():
    assert job_id('whisper', dict(model='small', language=None), b'audio') == \
           job_id('whisper', dict(language=None, model='small'), b'audio')
    assert job_id('whisper', dict(model='small'), b'audio') != job_id('whisper', dict(model='medium'), b'audio')
    assert job_id('whisper', dict(model='small'), b'audio') != job_id('whisper', dict(model='small'), b'other')


async def test_submit_same_job_once(queue, runner):
    """A WROLPi that sends a job again gets the job it already sent, while it waits, runs, and after it is done."""
    job = await queue.submit('whisper', dict(model='small'), b'audio')
    assert (job.directory / 'input').read_bytes() == b'audio'
    assert await queue.submit('whisper', dict(model='small'), b'audio') is job

    task = asyncio.ensure_future(queue.run_next())
    await asyncio.sleep(0.01)
    assert job.status == RUNNING and job.progress == 50
    assert await queue.submit('whisper', dict(model='small'), b'audio') is job

    runner.release.set()
    assert await task is job
    assert job.status == DONE and job.result == dict(ran=dict(model='small')) and job.progress == 100
    assert await queue.submit('whisper', dict(model='small'), b'audio') is job
    assert runner.started == [job.id]
    # The input is deleted once the job is finished.
    assert not job.directory.exists()


async def test_jobs_run_in_order(queue, runner):
    runner.release.set()
    submitted = [await queue.submit('whisper', dict(model='small'), f'audio {i}'.encode()) for i in range(3)]
    assert [queue.position(i) for i in submitted] == [0, 1, 2]
    while await queue.run_next():
        pass
    assert runner.started == [i.id for i in submitted]
    assert all(i.status == DONE and queue.position(i) is None for i in submitted)


async def test_position_counts_the_running_job(queue, runner):
    first = await queue.submit('whisper', dict(model='small'), b'1')
    second = await queue.submit('whisper', dict(model='small'), b'2')
    task = asyncio.ensure_future(queue.run_next())
    await asyncio.sleep(0.01)
    assert queue.position(first) is None and queue.position(second) == 1
    assert queue.describe(second)['position'] == 1
    runner.release.set()
    await task


async def test_failed_job_runs_again_when_sent_again(queue, runner):
    runner.release.set()
    runner.error = RuntimeError('CUDA failed with error out of memory')
    job = await queue.submit('whisper', dict(model='small'), b'audio')
    await queue.run_next()
    assert job.status == FAILED and job.error == 'CUDA failed with error out of memory'
    assert job.finished and not job.directory.exists()

    runner.error = None
    again = await queue.submit('whisper', dict(model='small'), b'audio')
    assert again is not job and again.id == job.id and again.status == QUEUED
    await queue.run_next()
    assert again.status == DONE


async def test_cancel_queued_job(queue, runner):
    runner.release.set()
    first = await queue.submit('whisper', dict(model='small'), b'1')
    second = await queue.submit('whisper', dict(model='small'), b'2')
    await queue.cancel(second)
    assert second.status == CANCELLED and not second.directory.exists()
    while await queue.run_next():
        pass
    assert runner.started == [first.id]


async def test_cancel_running_job(queue, runner):
    job = await queue.submit('whisper', dict(model='small'), b'audio')
    second = await queue.submit('whisper', dict(model='small'), b'2')
    task = asyncio.ensure_future(queue.run_next())
    await asyncio.sleep(0.01)
    await queue.cancel(job)
    # Cancelled by the time `cancel` returns: the WROLPi that asked is told so.
    assert job.status == CANCELLED
    assert await task is job
    assert queue.running is None
    # The queue goes on.
    runner.release.set()
    assert await queue.run_next() is second and second.status == DONE
    # Cancelling a finished job changes nothing.
    await queue.cancel(second)
    assert second.status == DONE


async def test_stopping_the_queue_is_not_a_cancelled_job(queue, runner):
    job = await queue.submit('whisper', dict(model='small'), b'audio')
    task = asyncio.ensure_future(queue.run_forever())
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert job.status == RUNNING


async def test_unknown_kind(queue):
    with pytest.raises(ValueError):
        await queue.submit('transcode', dict(), b'video')


async def test_wait(queue, runner):
    job = await queue.submit('whisper', dict(model='small'), b'audio')
    started = time.monotonic()
    await queue.wait(job, 0.05)
    assert 0.04 < time.monotonic() - started < 2 and not job.is_finished

    task = asyncio.ensure_future(queue.run_forever())
    waiter = asyncio.ensure_future(queue.wait(job, 30))
    await asyncio.sleep(0.01)
    assert not waiter.done()
    runner.release.set()
    await asyncio.wait_for(waiter, 5)
    assert job.status == DONE
    # A finished job is not waited for.
    await asyncio.wait_for(queue.wait(job, 30), 1)
    task.cancel()


async def test_run_forever_runs_later_jobs(queue, runner):
    runner.release.set()
    task = asyncio.ensure_future(queue.run_forever())
    await asyncio.sleep(0.01)
    job = await queue.submit('whisper', dict(model='small'), b'audio')
    await asyncio.wait_for(queue.wait(job, 30), 5)
    assert job.status == DONE
    task.cancel()


async def test_prune(queue, runner, monkeypatch):
    runner.release.set()
    old = await queue.submit('whisper', dict(model='small'), b'old')
    await queue.run_next()
    waiting = await queue.submit('whisper', dict(model='small'), b'waiting')
    waiting.created -= worker_jobs.RESULT_TTL * 2
    queue.prune()
    assert queue.get(old.id) is old

    old.finished -= worker_jobs.RESULT_TTL + 1
    queue.prune()
    assert queue.get(old.id) is None
    # A job that has not finished is never forgotten.
    assert queue.get(waiting.id) is waiting


# Service.


@pytest.fixture
async def worker(tmp_path, runner):
    worker = Worker(tmp_path / 'models', tmp_path / 'work', choose_engine=lambda: Engine(
        'cuda', LEGACY, 'float32', gpu=GTX_980_TI))
    worker.queue.runners['whisper'] = runner
    worker.queue.runners['download'] = runner
    (tmp_path / 'models').mkdir()
    return worker


@pytest.fixture
async def app(worker):
    app = create_app(worker, name=f'worker_{uuid.uuid4().hex}')
    # asgi_client starts and stops the app around every request; the tests run the queue themselves.
    worker.start = worker.stop = lambda: asyncio.sleep(0)
    worker._engine_task = asyncio.ensure_future(worker._choose_engine())
    await worker.get_engine()
    return app


async def test_status(app, worker, tmp_path):
    download(tmp_path / 'models', 'small')
    _, resp = await app.asgi_client.get('/status')
    assert resp.status == 200
    assert resp.json == dict(
        ready=True,
        engine=dict(device='cuda', stack='legacy', compute_type='float32', reason=None,
                    gpu=dict(name='NVIDIA GeForce GTX 980 Ti', driver='550.163.01', memory_mib=6144,
                             compute_capability='5.2')),
        recommended_model='large-v3-turbo',
        models={i: i == 'small' for i in MODELS},
        running=None,
        queued=0,
        downloads={},
    )


async def test_status_before_the_gpu_is_tested(worker):
    assert worker.status()['ready'] is False and worker.status()['engine'] is None


async def test_whisper_job(app, worker, runner, tmp_path):
    download(tmp_path / 'models', 'small')
    _, resp = await app.asgi_client.post('/jobs/whisper?model=small&language=en', content=b'audio')
    assert resp.status == 200, resp.json
    job = resp.json
    assert job['status'] == 'queued' and job['position'] == 0
    assert job['params'] == dict(model='small', language='en')

    # Sent again: the same job.
    _, resp = await app.asgi_client.post('/jobs/whisper?model=small&language=en', content=b'audio')
    assert resp.json['id'] == job['id'] and len(worker.queue.jobs) == 1

    _, resp = await app.asgi_client.get('/jobs')
    assert [i['id'] for i in resp.json['jobs']] == [job['id']]

    runner.release.set()
    await worker.queue.run_next()
    _, resp = await app.asgi_client.get(f'/jobs/{job["id"]}?wait=30')
    assert resp.json['status'] == 'done' and resp.json['result'] == dict(ran=dict(model='small', language='en'))
    # The list of jobs leaves results out.
    _, resp = await app.asgi_client.get('/jobs')
    assert resp.json['jobs'][0]['status'] == 'done' and resp.json['jobs'][0]['result'] is None


async def test_whisper_job_uses_the_recommended_model(app, worker, tmp_path):
    download(tmp_path / 'models', 'large-v3-turbo')
    _, resp = await app.asgi_client.post('/jobs/whisper', content=b'audio')
    assert resp.status == 200 and resp.json['params'] == dict(model='large-v3-turbo', language=None)


async def test_whisper_job_refused(app, worker, tmp_path):
    download(tmp_path / 'models', 'small')
    _, resp = await app.asgi_client.post('/jobs/whisper?model=small')
    assert resp.status == 400 and 'audio' in resp.json['error']
    _, resp = await app.asgi_client.post('/jobs/whisper?model=huge', content=b'audio')
    assert resp.status == 400 and 'Unknown model: huge' in resp.json['error']
    _, resp = await app.asgi_client.post('/jobs/whisper?model=medium', content=b'audio')
    assert resp.status == 409 and resp.json['error'] == 'The medium model has not been downloaded to this Worker.'
    assert not worker.queue.jobs


async def test_get_job(app, worker, tmp_path):
    _, resp = await app.asgi_client.get('/jobs/nope')
    assert resp.status == 404
    download(tmp_path / 'models', 'small')
    _, resp = await app.asgi_client.post('/jobs/whisper?model=small', content=b'audio')
    job_id_ = resp.json['id']
    _, resp = await app.asgi_client.get(f'/jobs/{job_id_}?wait=soon')
    assert resp.status == 400
    # Waits no longer than asked for a job that does not finish.
    started = time.monotonic()
    _, resp = await app.asgi_client.get(f'/jobs/{job_id_}?wait=0.05')
    assert resp.status == 200 and resp.json['status'] == 'queued'
    assert time.monotonic() - started < MAX_WAIT / 2


async def test_cancel_job(app, worker, tmp_path):
    download(tmp_path / 'models', 'small')
    _, resp = await app.asgi_client.post('/jobs/whisper?model=small', content=b'audio')
    _, resp = await app.asgi_client.delete(f'/jobs/{resp.json["id"]}')
    assert resp.status == 200 and resp.json['status'] == 'cancelled'
    _, resp = await app.asgi_client.delete('/jobs/nope')
    assert resp.status == 404


async def test_download_model(app, worker, runner):
    _, resp = await app.asgi_client.post('/models/huge/download')
    assert resp.status == 400
    _, resp = await app.asgi_client.post('/models/small/download')
    assert resp.status == 200 and resp.json['kind'] == 'download' and resp.json['params'] == dict(model='small')
    # Asked for again while it downloads: the same job.
    _, again = await app.asgi_client.post('/models/small/download')
    assert again.json['id'] == resp.json['id']


# Commands.


async def run_script(worker, script: str, progress: list):
    await worker.run_command([sys.executable, '-c', script, 'transcribe'], None, progress.append)


async def test_run_command_follows_progress(worker):
    progress = []
    await run_script(worker, '''
import json
print('loading the model')
for percent in (10.5, 55, 100):
    print(json.dumps(dict(progress=percent)), flush=True)
print(json.dumps(dict(language='en')))
''', progress)
    assert progress == [10.5, 55, 100]


async def test_run_command_raises_the_error(worker):
    with pytest.raises(RuntimeError, match='CUDA failed with error out of memory'):
        await run_script(worker, '''
import sys
print('Traceback (most recent call last):', file=sys.stderr)
print('RuntimeError: CUDA failed with error out of memory', file=sys.stderr)
sys.exit(1)
''', [])
    with pytest.raises(RuntimeError, match='exited with 3'):
        await run_script(worker, 'import sys; sys.exit(3)', [])


async def test_run_command_killed_when_cancelled(worker, tmp_path):
    """A cancelled job's transcription does not keep the GPU."""
    pid_file = tmp_path / 'pid'
    script = f'''
import os, pathlib, time
pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()))
time.sleep(600)
'''
    task = asyncio.ensure_future(run_script(worker, script, []))
    for _ in range(100):
        if pid_file.exists() and pid_file.read_text():
            break
        await asyncio.sleep(0.05)
    pid = int(pid_file.read_text())
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_run_whisper_command(worker, runner, tmp_path, monkeypatch):
    """The transcription is run by the engine's stack, and its output file is the job's result."""
    stack = fake_stack(tmp_path, monkeypatch, '''
import json, sys
args = sys.argv[1:]
assert args[:3] == ['-m', 'worker.transcribe', 'transcribe'], args
options = dict(zip(args[3::2], args[4::2]))
audio = open(options['--audio'], 'rb').read().decode()
print(json.dumps(dict(progress=40)), flush=True)
open(options['--output'], 'w').write(json.dumps(dict(options=options, audio=audio)))
''')
    worker.choose_engine = lambda: Engine('cuda', stack, 'float32', gpu=GTX_980_TI)
    worker._engine_task = asyncio.ensure_future(worker._choose_engine())
    worker.queue.runners['whisper'] = worker.run_whisper

    job = await worker.queue.submit('whisper', dict(model='small', language='de'), b'the audio')
    await worker.queue.run_next()
    assert job.status == DONE, job.error
    assert job.result['audio'] == 'the audio'
    options = job.result['options']
    assert (options['--model'], options['--device'], options['--compute-type'], options['--language']) == \
           ('small', 'cuda', 'float32', 'de')
    assert options['--models'] == str(worker.models)


# Off until its maintainer turns it on.


@pytest.mark.parametrize('config,enabled', [
    ('worker:\n  enabled: true\n', True),
    ('worker:\n  enabled: false\n', False),
    ('worker:\n  enabled: "yes"\n', False),
    ('worker: {}\n', False),
    ('hotspot:\n  ssid: WROLPi\n', False),
    ('{}\n', False),
    ('', False),
])
def test_is_enabled(tmp_path, config, enabled):
    """The Worker runs only when controller.yaml says it was turned on (controller/lib/worker.py)."""
    path = tmp_path / 'controller.yaml'
    path.write_text(config)
    assert is_enabled(path) is enabled


def test_is_enabled_without_the_controllers_config(tmp_path):
    # A config that is not there yet: the Worker was never turned on.
    assert is_enabled(tmp_path / 'controller.yaml') is False
    # Run by hand, with no Controller: always on.
    assert is_enabled(None) is True


async def test_clients_take_turns(queue, runner):
    """One client's many jobs do not hold up another client's job: the clients take turns."""
    runner.release.set()
    a = [await queue.submit('whisper', dict(model='small'), f'a{i}'.encode(), client='a') for i in range(4)]
    b = [await queue.submit('whisper', dict(model='small'), f'b{i}'.encode(), client='b') for i in range(2)]
    c = [await queue.submit('whisper', dict(model='small'), b'c0', client='c')]

    expected = [a[0], b[0], c[0], a[1], b[1], a[2], a[3]]
    assert queue.queued == expected
    # The position a client is told is its place in that order.
    assert [queue.position(i) for i in expected] == list(range(7))
    assert queue.position(c[0]) == 2

    while await queue.run_next():
        pass
    assert runner.started == [i.id for i in expected]


async def test_client_that_waited_longest_goes_first(queue, runner):
    """A client that just had a job run waits for the others, even when its next job is the oldest."""
    runner.release.set()
    a0 = await queue.submit('whisper', dict(model='small'), b'a0', client='a')
    a1 = await queue.submit('whisper', dict(model='small'), b'a1', client='a')
    assert await queue.run_next() is a0

    # b arrives after a's second job, and is next: a has had a turn.
    b0 = await queue.submit('whisper', dict(model='small'), b'b0', client='b')
    a2 = await queue.submit('whisper', dict(model='small'), b'a2', client='a')
    assert queue.queued == [b0, a1, a2]
    assert await queue.run_next() is b0

    # Both have had a turn; a's was longer ago.
    b1 = await queue.submit('whisper', dict(model='small'), b'b1', client='b')
    assert queue.queued == [a1, b1, a2]
    while await queue.run_next():
        pass
    assert runner.started == [i.id for i in (a0, b0, a1, b1, a2)]


async def test_position_with_a_running_job_of_another_client(queue, runner):
    a0 = await queue.submit('whisper', dict(model='small'), b'a0', client='a')
    a1 = await queue.submit('whisper', dict(model='small'), b'a1', client='a')
    task = asyncio.ensure_future(queue.run_next())
    await asyncio.sleep(0.01)
    b0 = await queue.submit('whisper', dict(model='small'), b'b0', client='b')
    # One job is running, then b's (its first turn), then a's second.
    assert queue.position(a0) is None
    assert queue.position(b0) == 1 and queue.position(a1) == 2
    runner.release.set()
    await task


async def test_shared_job_keeps_its_first_client(queue, runner):
    """The same job sent by a second client is the first client's job: it is not queued twice, or moved."""
    job = await queue.submit('whisper', dict(model='small'), b'audio', client='a')
    assert await queue.submit('whisper', dict(model='small'), b'audio', client='b') is job
    assert job.client == 'a' and queue.queued == [job]


async def test_turns_of_departed_clients_are_forgotten(queue, runner, monkeypatch):
    """Clients are not remembered forever: a WROLPi has a new name each time it restarts."""
    runner.release.set()
    for i in range(3):
        await queue.submit('whisper', dict(model='small'), f'{i}'.encode(), client=f'client {i}')
    while await queue.run_next():
        pass
    assert set(queue._turns) == {'client 0', 'client 1', 'client 2'}

    monkeypatch.setattr('worker.jobs.RESULT_TTL', -1)
    job = await queue.submit('whisper', dict(model='small'), b'new', client='new')  # Prunes the finished jobs.
    assert await queue.run_next() is job
    assert set(queue._turns) == {'new'}


async def test_whisper_jobs_take_turns_by_client(app, worker, runner, tmp_path):
    """A WROLPi names itself in a header; the Worker gives each name a turn."""
    download(tmp_path / 'models', 'small')

    async def send(audio: bytes, client: str = None) -> dict:
        headers = {'X-WROLPi-Client': client} if client else {}
        _, resp = await app.asgi_client.post('/jobs/whisper?model=small', content=audio, headers=headers)
        assert resp.status == 200, resp.json
        return resp.json

    first, second, third = await send(b'1', 'alpha'), await send(b'2', 'alpha'), await send(b'3', 'alpha')
    other = await send(b'4', 'beta')
    assert (first['position'], second['position'], third['position'], other['position']) == (0, 1, 2, 1)
    assert [i.client for i in worker.queue.queued] == ['alpha', 'beta', 'alpha', 'alpha']

    # The position of a job that was overtaken is told to its client the next time it asks.
    _, resp = await app.asgi_client.get(f'/jobs/{second["id"]}')
    assert resp.json['position'] == 2

    # A name the Worker does not accept is not used: the client is known by its address, as one without a name is.
    unnamed, invalid = await send(b'5'), await send(b'6', 'not a name!')
    jobs = worker.queue.jobs
    assert jobs[unnamed['id']].client == jobs[invalid['id']].client
    assert jobs[invalid['id']].client not in ('', 'not a name!', 'alpha', 'beta')


def test_unreadable_config_is_not_a_worker_that_is_off(tmp_path, monkeypatch, caplog):
    """A config that is there and cannot be read may say the Worker is on.  The Worker says what is wrong and fails,
    rather than telling its maintainer to turn on what they already turned on."""
    path = tmp_path / 'controller.yaml'
    path.write_text('worker: [enabled\n')  # Not YAML.
    with pytest.raises(yaml.YAMLError):
        is_enabled(path)
    directory = tmp_path / 'directory.yaml'
    directory.mkdir()
    with pytest.raises(OSError):
        is_enabled(directory)

    monkeypatch.setattr('sys.argv', ['worker', '--controller-config', str(path)])
    with caplog.at_level('INFO'), pytest.raises(SystemExit) as e:
        main()
    assert e.value.code == 1
    assert 'Cannot read' in caplog.text and 'The Worker is off' not in caplog.text

    # A config that was read, and does not turn the Worker on: off, and not a failure.
    path.write_text('worker:\n  enabled: false\n')
    caplog.clear()
    with caplog.at_level('INFO'), pytest.raises(SystemExit) as e:
        main()
    assert e.value.code == 0 and 'The Worker is off' in caplog.text


async def test_cancel_only_stops_a_job_no_client_wants(queue, runner):
    """A job two clients share is stopped when both have cancelled it, not when the first does."""
    job = await queue.submit('whisper', dict(model='small'), b'audio', client='a')
    assert await queue.submit('whisper', dict(model='small'), b'audio', client='b') is job
    task = asyncio.ensure_future(queue.run_next())
    await asyncio.sleep(0.01)
    assert job.status == RUNNING

    await queue.cancel(job, client='a')
    assert job.status == RUNNING and job.clients == {'b'}
    # A client that never asked for it cannot stop it either.
    await queue.cancel(job, client='stranger')
    assert job.status == RUNNING

    await queue.cancel(job, client='b')
    assert job.status == CANCELLED
    await task


async def test_cancel_queued_job_shared_by_clients(queue, runner):
    job = await queue.submit('whisper', dict(model='small'), b'audio', client='a')
    await queue.submit('whisper', dict(model='small'), b'audio', client='b')
    await queue.cancel(job, client='b')
    assert job.status == QUEUED
    await queue.cancel(job, client='a')
    assert job.status == CANCELLED
    # Sent again after it was cancelled: a new job, wanted only by the client that sent it.
    again = await queue.submit('whisper', dict(model='small'), b'audio', client='c')
    assert again is not job and again.clients == {'c'}


async def test_cancel_api_is_for_the_client_that_asks(app, worker, runner, tmp_path):
    download(tmp_path / 'models', 'small')
    _, first = await app.asgi_client.post('/jobs/whisper?model=small', content=b'audio',
                                          headers={'X-WROLPi-Client': 'alpha'})
    _, second = await app.asgi_client.post('/jobs/whisper?model=small', content=b'audio',
                                           headers={'X-WROLPi-Client': 'beta'})
    assert first.json['id'] == second.json['id']
    job_id_ = first.json['id']

    _, resp = await app.asgi_client.delete(f'/jobs/{job_id_}', headers={'X-WROLPi-Client': 'alpha'})
    assert resp.status == 200 and resp.json['status'] == 'queued'
    _, resp = await app.asgi_client.delete(f'/jobs/{job_id_}', headers={'X-WROLPi-Client': 'beta'})
    assert resp.json['status'] == 'cancelled'


async def test_whisper_without_a_model_while_starting(worker, tmp_path):
    """A job that names no model needs the engine to choose one.  While the engine is still being chosen the
    client is told to come back, rather than held past the time a request may take."""
    app = create_app(worker, name=f'worker_{uuid.uuid4().hex}')
    worker.start = worker.stop = lambda: asyncio.sleep(0)
    download(tmp_path / 'models', 'small')
    download(tmp_path / 'models', 'large-v3-turbo')

    assert worker.engine is None
    _, resp = await app.asgi_client.post('/jobs/whisper', content=b'audio')
    assert resp.status == 503 and 'starting' in resp.json['error']
    assert not worker.queue.jobs
    # A job that names its model does not need the engine to be queued.
    _, resp = await app.asgi_client.post('/jobs/whisper?model=small', content=b'audio')
    assert resp.status == 200 and resp.json['params']['model'] == 'small'

    # Once the engine is chosen, the job gets the model recommended for it.
    worker._engine_task = asyncio.ensure_future(worker._choose_engine())
    await worker.get_engine()
    _, resp = await app.asgi_client.post('/jobs/whisper', content=b'audio')
    assert resp.status == 200 and resp.json['params']['model'] == 'large-v3-turbo'


async def test_status_reports_model_downloads(app, worker, runner):
    """A download that is waiting, running, or failed is in the status, so a WROLPi can show it; one that is done
    is not (the model is then in `models`)."""
    assert worker.status()['downloads'] == {}
    job = await worker.queue.submit('download', dict(model='small'))
    assert worker.status()['downloads'] == {'small': dict(status='queued', error=None)}

    await worker.queue._finish(job, 'failed', error='No Internet')
    assert worker.status()['downloads'] == {'small': dict(status='failed', error='No Internet')}

    # Tried again: the new try is what is reported.
    job = await worker.queue.submit('download', dict(model='small'))
    assert worker.status()['downloads'] == {'small': dict(status='queued', error=None)}
    await worker.queue._finish(job, 'done', result=dict(model='small'))
    assert worker.status()['downloads'] == {}
