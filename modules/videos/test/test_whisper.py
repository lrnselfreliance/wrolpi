"""Tests for the Job that has a Worker transcribe a Video, and its API (see `modules.videos.whisper`)."""
import json
import pathlib
from unittest import mock

import pytest

from modules.videos import whisper
from modules.videos.models import Video
from modules.videos.whisper import caption_path_for, generate_video_captions_job
from wrolpi import jobs, worker_client
from wrolpi.captions import segments_to_vtt, format_vtt_timestamp, read_captions_with_timestamps
from wrolpi.cmd import CommandResult
from wrolpi.common import get_wrolpi_config

SEGMENTS = [
    dict(start=0.0, end=1.68, text="Don't forget to lube your chain."),
    dict(start=1.68, end=3661.5, text='And put air in the tires.'),
]
RESULT = dict(language='en', duration=3661.5, model='large-v3-turbo', segments=SEGMENTS)


@pytest.mark.parametrize('seconds,expected', [
    (0, '00:00:00.000'),
    (1.68, '00:00:01.680'),
    (59.9996, '00:01:00.000'),
    (3661.5, '01:01:01.500'),
    (-1, '00:00:00.000'),
])
def test_format_vtt_timestamp(seconds, expected):
    assert format_vtt_timestamp(seconds) == expected


def test_segments_to_vtt(test_directory):
    """The file written is one WROLPi's own caption reader understands."""
    segments = SEGMENTS + [
        dict(start=3662, end=3663, text='  two\nlines --> one  '),
        dict(start=3663, end=3664, text='   '),  # Nothing was said.
    ]
    vtt = segments_to_vtt(segments)
    assert vtt == '''WEBVTT

00:00:00.000 --> 00:00:01.680
Don't forget to lube your chain.

00:00:01.680 --> 01:01:01.500
And put air in the tires.

01:01:02.000 --> 01:01:03.000
two lines -> one
'''
    path = test_directory / 'captions.en.vtt'
    path.write_text(vtt)
    assert read_captions_with_timestamps(path) == [
        dict(start_seconds=0.0, text="Don't forget to lube your chain."),
        dict(start_seconds=1.68, text='And put air in the tires.'),
        dict(start_seconds=3662.0, text='two lines -> one'),
    ]


@pytest.mark.parametrize('language,name', [
    ('en', 'My Video.en.vtt'),
    ('haw', 'My Video.haw.vtt'),
    # Never a path of the Worker's choosing.
    ('../../etc', 'My Video.und.vtt'),
    ('EN', 'My Video.und.vtt'),
    (None, 'My Video.und.vtt'),
])
def test_caption_path_for(language, name):
    assert caption_path_for(pathlib.Path('/media/wrolpi/videos/My Video.mp4'), language) == \
           pathlib.Path('/media/wrolpi/videos') / name


@pytest.fixture
def worker_url(async_client, test_wrolpi_config):
    get_wrolpi_config().worker_url = 'http://worker.test:8090'


@pytest.fixture
def fake_ffmpeg():
    """ffmpeg "extracts" audio: it writes the file it was told to.  Yields the commands run."""
    commands = []

    async def run_command(cmd, **kwargs):
        commands.append(cmd)
        pathlib.Path(cmd[-1]).write_bytes(b'opus audio')
        return CommandResult(return_code=0, cancelled=False, stdout=b'', stderr=b'', elapsed=1)

    with mock.patch('wrolpi.cmd.run_command', side_effect=run_command):
        yield commands


@pytest.fixture
def fake_worker():
    """The Worker transcribes whatever it is sent.  Yields the calls made, and the dict it returns."""
    calls = []
    result = dict(RESULT)

    async def transcribe(audio, model=None, language=None, on_update=None):
        calls.append(dict(audio=audio.read_bytes(), model=model, language=language))
        for update in (dict(status='queued', position=2, progress=None),
                       dict(status='running', position=None, progress=42.0),
                       dict(status='done', position=None, progress=100)):
            on_update(update)
        return result

    with mock.patch.object(worker_client, 'transcribe', side_effect=transcribe):
        yield calls, result


@pytest.mark.asyncio
async def test_generate_video_captions_job(test_session, test_directory, async_client, video_factory, worker_url,
                                           fake_ffmpeg, fake_worker):
    """The Video's audio is extracted and sent to the Worker; the transcription is written beside the Video and
    indexed as its captions."""
    calls, _ = fake_worker
    video = video_factory(title='My Video')
    test_session.commit()
    file_group_id = video.file_group_id
    video_path = video.video_path
    assert not video.caption_paths

    with mock.patch.object(jobs, 'JOB_LOG_LINES', 10_000):
        job_id = generate_video_captions_job.enqueue(description='Generate captions', file_group_id=file_group_id)
        record = await jobs.wait_for_job(job_id, timeout=60)

    assert record['status'] == jobs.COMPLETE, record
    assert record['result'] == {'path': 'videos/NO CHANNEL/My Video.en.vtt', 'language': 'en',
                                'model': 'large-v3-turbo'}

    # ffmpeg read the Video and wrote mono 16 kHz audio; the Worker was sent that audio.
    (cmd,) = fake_ffmpeg
    assert video_path in cmd and '-vn' in cmd and ('-ar', '16000') == cmd[cmd.index('-ar'):cmd.index('-ar') + 2]
    assert calls == [dict(audio=b'opus audio', model=None, language=None)]
    # The temporary audio is gone.
    assert not pathlib.Path(cmd[-1]).exists()

    # The Worker's progress is the Job's.
    assert any('2 job(s) ahead' in i for i in record['log']), record['log']
    assert any('The Worker is transcribing' in i for i in record['log'])

    caption_path = test_directory / 'videos/NO CHANNEL/My Video.en.vtt'
    assert caption_path.read_text() == segments_to_vtt(SEGMENTS)

    test_session.expire_all()
    video = Video.find_by_file_group_id(test_session, file_group_id)
    assert video.caption_paths == [caption_path]
    assert video.get_caption_chunks() == [
        dict(start_seconds=0.0, text="Don't forget to lube your chain."),
        dict(start_seconds=1.68, text='And put air in the tires.'),
    ]
    # The captions are searchable text of the Video.
    assert 'lube your chain' in video.file_group.d_text


@pytest.mark.asyncio
async def test_generate_video_captions_job_language(test_session, async_client, video_factory, worker_url,
                                                    fake_ffmpeg, fake_worker):
    """A language given is passed to Whisper; the file is named for the language Whisper reports."""
    calls, result = fake_worker
    result['language'] = 'de'
    video = video_factory(title='Ein Video')
    test_session.commit()

    job_id = generate_video_captions_job.enqueue(file_group_id=video.file_group_id, language='de')
    record = await jobs.wait_for_job(job_id, timeout=60)
    assert record['status'] == jobs.COMPLETE, record
    assert calls[0]['language'] == 'de'
    assert record['result']['path'] == 'videos/NO CHANNEL/Ein Video.de.vtt'


@pytest.mark.asyncio
async def test_generate_video_captions_job_keeps_existing_captions(test_session, async_client, video_factory,
                                                                   worker_url, fake_ffmpeg, fake_worker):
    """A Video's captions are never replaced."""
    calls, _ = fake_worker
    video = video_factory(with_caption_file=True)
    test_session.commit()
    (caption_path,) = video.caption_paths
    before = caption_path.read_bytes()

    job_id = generate_video_captions_job.enqueue(file_group_id=video.file_group_id)
    record = await jobs.wait_for_job(job_id, timeout=60)
    assert record['status'] == jobs.FAILED and 'already has captions' in record['error']
    assert calls == [] and fake_ffmpeg == []
    assert caption_path.read_bytes() == before


@pytest.mark.asyncio
async def test_generate_video_captions_job_caption_written_meanwhile(test_session, test_directory, async_client,
                                                                     video_factory, worker_url, fake_ffmpeg,
                                                                     fake_worker):
    """A caption file that appeared while the Worker transcribed is kept."""
    video = video_factory(title='My Video')
    test_session.commit()
    caption_path = test_directory / 'videos/NO CHANNEL/My Video.en.vtt'

    async def transcribe(audio, **kwargs):
        caption_path.write_text('WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nfrom a download\n')
        return RESULT

    with mock.patch.object(worker_client, 'transcribe', side_effect=transcribe):
        job_id = generate_video_captions_job.enqueue(file_group_id=video.file_group_id)
        record = await jobs.wait_for_job(job_id, timeout=60)
    assert record['status'] == jobs.FAILED and 'My Video.en.vtt already exists' in record['error']
    assert 'from a download' in caption_path.read_text()


@pytest.mark.asyncio
async def test_generate_video_captions_job_no_speech(test_session, test_directory, async_client, video_factory,
                                                     worker_url, fake_ffmpeg, fake_worker):
    _, result = fake_worker
    result['segments'] = []
    video = video_factory(title='Silent')
    test_session.commit()

    job_id = generate_video_captions_job.enqueue(file_group_id=video.file_group_id)
    record = await jobs.wait_for_job(job_id, timeout=60)
    assert record['status'] == jobs.FAILED and 'heard no speech' in record['error']
    assert not list((test_directory / 'videos/NO CHANNEL').glob('*.vtt'))


@pytest.mark.asyncio
async def test_generate_video_captions_job_ffmpeg_fails(test_session, async_client, video_factory, worker_url,
                                                        fake_worker):
    calls, _ = fake_worker
    video = video_factory()
    test_session.commit()

    async def run_command(cmd, **kwargs):
        return CommandResult(return_code=1, cancelled=False, stdout=b'', stderr=b'no audio stream', elapsed=1)

    with mock.patch('wrolpi.cmd.run_command', side_effect=run_command):
        job_id = generate_video_captions_job.enqueue(file_group_id=video.file_group_id)
        record = await jobs.wait_for_job(job_id, timeout=60)
    assert record['status'] == jobs.FAILED and 'Could not extract the audio' in record['error']
    assert calls == []


@pytest.mark.asyncio
async def test_generate_video_captions_job_wrol_mode(test_session, async_client, video_factory, worker_url,
                                                     fake_ffmpeg, fake_worker, wrol_mode_fixture):
    """A Job queued before WROL Mode was enabled changes nothing."""
    calls, _ = fake_worker
    video = video_factory()
    test_session.commit()
    job_id = generate_video_captions_job.enqueue(file_group_id=video.file_group_id)
    await wrol_mode_fixture(True)
    record = await jobs.wait_for_job(job_id, timeout=60)
    await wrol_mode_fixture(False)
    assert record['status'] == jobs.FAILED and 'WROL Mode' in record['error']
    assert calls == []


def test_captions_job_waits():
    """Its time is the Worker's: transcodes and other Jobs do not wait behind it."""
    assert 'generate_video_captions' in jobs.WAITING_JOBS
    assert 'transcode_video' not in jobs.WAITING_JOBS
    assert whisper.AUDIO_ARGS[whisper.AUDIO_ARGS.index('-ac') + 1] == '1'


@pytest.mark.asyncio
async def test_video_captions_api(async_client, test_session, video_factory, test_wrolpi_config, wrol_mode_fixture):
    """The captions endpoint validates the request, then queues a Job."""
    video = video_factory(title='My Video')
    captioned = video_factory(with_caption_file=True)
    test_session.commit()
    url = f'/api/videos/{video.file_group_id}/captions'

    # No Worker to send it to.
    request, response = await async_client.post(url, content=json.dumps({}))
    assert response.status == 400 and response.json['code'] == 'WORKER_NOT_CONFIGURED'

    get_wrolpi_config().worker_url = 'http://worker.test:8090'
    # Not a language.
    request, response = await async_client.post(url, content=json.dumps({'language': '../etc'}))
    assert response.status == 400
    # Unknown video.
    request, response = await async_client.post('/api/videos/999999/captions', content=json.dumps({}))
    assert response.status == 404
    # Captions are never replaced.
    request, response = await async_client.post(f'/api/videos/{captioned.file_group_id}/captions',
                                                content=json.dumps({}))
    assert response.status == 400 and 'already has captions' in response.json['error']
    assert jobs.get_jobs() == [], 'Nothing was queued'

    request, response = await async_client.post(url, content=json.dumps({'language': ' EN '}))
    assert response.status == 200, response.json
    record = jobs.get_job(response.json['job_id'])
    assert record['status'] == jobs.PENDING
    assert record['name'] == 'generate_video_captions'
    assert record['description'] == 'Generate captions for My Video.mp4'
    assert record['kwargs'] == {'file_group_id': video.file_group_id, 'language': 'en'}
    # Asked again while that Job waits: one video is not transcribed twice.
    request, again = await async_client.post(url, content=json.dumps({}))
    assert again.status == 400 and 'already being generated' in again.json['error']
    jobs.cancel_job(response.json['job_id'])

    # The language is optional: Whisper detects it.
    request, response = await async_client.post(url, content=json.dumps({}))
    assert response.status == 200, response.json
    assert jobs.get_job(response.json['job_id'])['kwargs'] == {'file_group_id': video.file_group_id,
                                                               'language': None}
    jobs.cancel_job(response.json['job_id'])

    # WROL mode forbids modifying files.
    await wrol_mode_fixture(True)
    request, response = await async_client.post(url, content=json.dumps({}))
    assert response.status == 403
    await wrol_mode_fixture(False)
