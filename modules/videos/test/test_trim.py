"""Tests for trimming the start or the end of a Video without re-encoding it."""
import asyncio
import json
import pathlib
import re
import shutil
import subprocess
from types import SimpleNamespace
from unittest import mock

import pytest

from modules.videos.models import Video
from modules.videos.trim import (
    find_keyframe, reapply_trims, shift_captions, shift_info_json, shift_resume_position, shift_time_range,
    trim_tmp_path, trim_video_job,
    validate_trim_request, verify_trim_output,
)
from wrolpi import jobs
from wrolpi.cmd import CommandResult, FFMPEG_BIN
from wrolpi.files.models import FileGroup

# A keyframe every 2 seconds: 0, 2, 4, 6, 8.
CLIP_SECONDS = 10
CLIP_GOP_SECONDS = 2


@pytest.fixture(scope='session')
def keyframe_clip(tmp_path_factory) -> pathlib.Path:
    """A 10 second h264/aac mp4 with a keyframe every 2 seconds (the shipped example has only one)."""
    path = tmp_path_factory.mktemp('trim') / 'clip.mp4'
    subprocess.run([FFMPEG_BIN, '-v', 'error', '-y',
                    '-f', 'lavfi', '-i', f'testsrc=duration={CLIP_SECONDS}:size=160x120:rate=10',
                    '-f', 'lavfi', '-i', f'sine=duration={CLIP_SECONDS}',
                    '-c:v', 'libx264', '-g', str(CLIP_GOP_SECONDS * 10), '-keyint_min', str(CLIP_GOP_SECONDS * 10),
                    '-sc_threshold', '0', '-c:a', 'aac', '-shortest', str(path)], check=True)
    return path


@pytest.fixture(scope='session')
def keyframe_clip_mkv(tmp_path_factory, keyframe_clip) -> pathlib.Path:
    """The keyframe clip in Matroska.  Its streams are the same (x264 uses B-frames by default), but Matroska is
    seeked by presentation time where mp4 is seeked by decode time."""
    path = tmp_path_factory.mktemp('trim') / 'clip.mkv'
    subprocess.run([FFMPEG_BIN, '-v', 'error', '-y', '-i', str(keyframe_clip), '-c', 'copy', str(path)], check=True)
    return path


@pytest.fixture(scope='session')
def audio_clip(tmp_path_factory) -> pathlib.Path:
    path = tmp_path_factory.mktemp('trim') / 'clip.m4a'
    subprocess.run([FFMPEG_BIN, '-v', 'error', '-y', '-f', 'lavfi', '-i', f'sine=duration={CLIP_SECONDS}',
                    '-c:a', 'aac', str(path)], check=True)
    return path


@pytest.mark.asyncio
@pytest.mark.parametrize('seconds,expected', [
    (5.0, 4.0),  # Between keyframes: the one before.
    (4.0, 4.0),  # On a keyframe: that one.
    (1.9, 0.0),  # Before the second keyframe: the first frame (nothing would be trimmed).
    (9.5, 8.0),
    (0, 0.0),
])
async def test_find_keyframe(keyframe_clip, seconds, expected):
    assert await find_keyframe(keyframe_clip, seconds) == pytest.approx(expected, abs=0.002)


@pytest.mark.asyncio
async def test_find_keyframe_audio(audio_clip):
    """Audio has no keyframes to wait for: it is cut where asked."""
    assert await find_keyframe(audio_clip, 4.37) == 4.37


def test_validate_trim_request():
    validate_trim_request(4.0, None)
    validate_trim_request(None, 7)
    for start, end in ((None, None), (4.0, 7.0), (0, None), (None, -1), (float('nan'), None), ('4', None)):
        with pytest.raises(ValueError):
            validate_trim_request(start, end)


def test_shift_time_range():
    # Start trimmed at 10: spans move back, spans before it are dropped, spans across it begin at 0.
    assert shift_time_range(12, 15, 10, None) == (2, 5)
    assert shift_time_range(3, 8, 10, None) is None
    assert shift_time_range(8, 12, 10, None) == (0, 2)
    # End trimmed at 10: spans after it are dropped, spans across it end there.
    assert shift_time_range(3, 8, None, 10) == (3, 8)
    assert shift_time_range(10, 12, None, 10) is None
    assert shift_time_range(8, 12, None, 10) == (8, 10)


VTT = '''WEBVTT
Kind: captions
Language: en

00:00:01.000 --> 00:00:03.500 align:start position:0%
the music

00:00:09.000 --> 00:00:11.000 align:start position:0%
welcome<00:00:09.500><c> to</c><00:00:10.250><c> the</c><00:00:10.750><c> show</c>

01:00.000 --> 01:02.000
a minute in
'''


def test_shift_captions_vtt_start():
    """Removing the first 10 s: the opening cue is dropped, the one across the cut begins at 0, the rest
    move back, inline karaoke timestamps move too, and the header is kept."""
    shifted = shift_captions(VTT, 10.0, None, srt=False)
    assert shifted == '''WEBVTT
Kind: captions
Language: en

00:00:00.000 --> 00:00:01.000 align:start position:0%
welcome<00:00:00.000><c> to</c><00:00:00.250><c> the</c><00:00:00.750><c> show</c>

00:00:50.000 --> 00:00:52.000
a minute in
'''


def test_shift_captions_vtt_whitespace_line():
    """YouTube's automatic captions put a line of one space inside a cue; only an empty line ends a cue, so
    the text after it belongs to the cue and is dropped (or kept) with it."""
    vtt = ('WEBVTT\n\n'
           '00:00:01.020 --> 00:00:03.350 align:start position:0%\n \nso<00:00:01.500><c> G</c>\n\n'
           '00:00:12.000 --> 00:00:14.000 align:start position:0%\nkept\n \n')
    assert shift_captions(vtt, 10.0, None, srt=False) == (
        'WEBVTT\n\n'
        '00:00:02.000 --> 00:00:04.000 align:start position:0%\nkept\n \n')


def test_shift_captions_vtt_end():
    shifted = shift_captions(VTT, None, 10.0, srt=False)
    assert '00:00:01.000 --> 00:00:03.500 align:start position:0%\nthe music' in shifted
    assert '00:00:09.000 --> 00:00:10.000 align:start position:0%' in shifted
    # The inline timestamp after the new end is held at it.
    assert '<00:00:10.000><c> the</c>' in shifted
    assert 'a minute in' not in shifted


SRT = '''1
00:00:01,000 --> 00:00:03,500
the music

2
00:00:09,000 --> 00:00:11,000
welcome

3
00:01:00,000 --> 00:01:02,000
a minute in
'''


def test_shift_captions_srt():
    """SRT keeps its comma timestamps, and the cues left are numbered again."""
    assert shift_captions(SRT, 2.0, None, srt=True) == '''1
00:00:00,000 --> 00:00:01,500
the music

2
00:00:07,000 --> 00:00:09,000
welcome

3
00:00:58,000 --> 00:01:00,000
a minute in
'''
    assert shift_captions(SRT, 9.5, None, srt=True) == '''1
00:00:00,000 --> 00:00:01,500
welcome

2
00:00:50,500 --> 00:00:52,500
a minute in
'''


def test_shift_info_json():
    info_json = {
        'duration': 100,
        'chapters': [
            {'start_time': 0, 'end_time': 30, 'title': 'Intro music'},
            {'start_time': 30, 'end_time': 70, 'title': 'Episode'},
            {'start_time': 70, 'end_time': 100, 'title': 'Outro'},
        ],
        'wrolpi': {'sha256': {}},
    }
    shifted = shift_info_json(info_json, 30.0, None, 70.0)
    assert shifted['duration'] == 70.0
    assert [(i['title'], i['start_time'], i['end_time']) for i in shifted['chapters']] == [
        ('Episode', 0, 40), ('Outro', 40, 70)]
    assert shifted['wrolpi'] == {'sha256': {}, 'trims': [{'start': 30.0}]}

    # A second trim is recorded after the first.
    shifted = shift_info_json(shifted, None, 40.0, 40.0)
    assert [i['title'] for i in shifted['chapters']] == ['Episode']
    assert shifted['wrolpi']['trims'] == [{'start': 30.0}, {'end': 40.0}]

    # No chapters: none are added.
    assert 'chapters' not in shift_info_json({'duration': 5}, None, 3.0, 3.0)


@mock.patch('modules.videos.trim.save_recently_viewed_config')
def test_shift_resume_position(mock_save):
    """A resume position moves with the content; one in a removed end means the user has seen it all."""
    saved_by_browser = {'kind': 'time', 'seconds': 1800.0, 'updated_at': 1_000}
    file_group = SimpleNamespace(position=saved_by_browser, progress=0.5, viewed=None)
    shift_resume_position(file_group, 600.0, None, 3000.0)
    assert file_group.position['seconds'] == 1200.0
    assert file_group.progress == pytest.approx(0.4)
    # Newer than the position the browser saved when the user paused to trim, so the browser takes this one.
    assert file_group.position['updated_at'] > saved_by_browser['updated_at']
    assert file_group.viewed is not None

    file_group = SimpleNamespace(position=dict(saved_by_browser), progress=0.5, viewed=None)
    shift_resume_position(file_group, None, 1700.0, 1700.0)
    assert (file_group.progress, file_group.position) == (1.0, None)
    assert file_group.viewed is not None, 'A finished file is dated by when it was viewed'

    # A position in a removed start: back to the beginning.
    file_group = SimpleNamespace(position={'kind': 'time', 'seconds': 300.0}, progress=0.1, viewed=None)
    shift_resume_position(file_group, 600.0, None, 3000.0)
    assert (file_group.progress, file_group.position) == (0.0, None)

    assert mock_save.activate_switch.call_count == 3, 'The recently viewed config is saved'

    # Nothing to move.
    file_group = SimpleNamespace(position=None, progress=None, viewed=None)
    shift_resume_position(file_group, 600.0, None, 3000.0)
    assert (file_group.progress, file_group.position) == (None, None)
    assert mock_save.activate_switch.call_count == 3


def test_reapply_trims():
    """A re-downloaded info json describes the untrimmed video; the recorded trims move it to the trimmed file."""
    fresh = {'duration': 100, 'chapters': [{'start_time': 0, 'end_time': 30, 'title': 'Intro music'},
                                           {'start_time': 30, 'end_time': 70, 'title': 'Episode'},
                                           {'start_time': 70, 'end_time': 100, 'title': 'Outro'}]}
    reapplied = reapply_trims(fresh, [{'start': 30.0}, {'end': 40.0}])
    assert reapplied['duration'] == 40.0
    assert [(i['title'], i['start_time'], i['end_time']) for i in reapplied['chapters']] == [('Episode', 0, 40)]
    assert 'wrolpi' not in reapplied, 'The trims are already recorded; they are not recorded again'


def test_verify_trim_output():
    source = {'streams': [{'codec_type': 'video', 'codec_name': 'h264'}, {'codec_type': 'audio', 'codec_name': 'aac'}],
              'format': {'duration': '10.0'}}
    verify_trim_output(source, {**source, 'format': {'duration': '6.2'}}, 6.0, 10.0)
    with pytest.raises(RuntimeError, match='duration'):
        verify_trim_output(source, {**source, 'format': {'duration': '9.9'}}, 6.0, 10.0)
    with pytest.raises(RuntimeError, match='audio'):
        verify_trim_output(source, {'streams': source['streams'][:1], 'format': {'duration': '6'}}, 6.0, 10.0)
    with pytest.raises(RuntimeError, match='no streams'):
        verify_trim_output(source, {}, 6.0, 10.0)


def test_verify_trim_output_long_video():
    """The slack is a few seconds however long the video: a two-hour file cut 30 s off is refused, and so is an
    output as long as its source."""
    streams = [{'codec_type': 'video', 'codec_name': 'h264'}, {'codec_type': 'audio', 'codec_name': 'aac'}]
    source = {'streams': streams, 'format': {'duration': '7200.0'}}
    verify_trim_output(source, {'streams': streams, 'format': {'duration': '7141.2'}}, 7140.0, 7200.0)
    with pytest.raises(RuntimeError, match='duration'):
        verify_trim_output(source, {'streams': streams, 'format': {'duration': '7170.0'}}, 7140.0, 7200.0)
    with pytest.raises(RuntimeError, match='not shorter'):
        verify_trim_output(source, {'streams': streams, 'format': {'duration': '7200.0'}}, 7198.5, 7200.0)


def _make_trim_video(test_session, test_directory, video_factory, keyframe_clip) -> Video:
    """A Video of the keyframe clip, with captions, an info json with chapters, and a resume position."""
    video_path = test_directory / f'videos/NO CHANNEL/episode{keyframe_clip.suffix}'
    video_path.parent.mkdir(parents=True, exist_ok=True)
    info_json = {'duration': 10, 'chapters': [{'start_time': 0, 'end_time': 5, 'title': 'Music'},
                                              {'start_time': 5, 'end_time': 10, 'title': 'Talking'}]}
    video = video_factory(with_video_file=video_path, with_info_json=info_json, with_caption_file=True)
    shutil.copy(keyframe_clip, video_path)
    video.video_path.with_suffix('.en.vtt').write_text(
        'WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nmusic\n\n00:00:06.000 --> 00:00:07.000\nhello\n')
    video.file_group.length = CLIP_SECONDS
    video.file_group.position = {'kind': 'time', 'seconds': 7.0}
    video.file_group.progress = 0.7
    test_session.commit()
    return video


@pytest.mark.asyncio
async def test_trim_video_job_start(test_session, test_directory, async_client, video_factory, keyframe_clip):
    """Removing the start cuts at the keyframe before the requested position, replaces the file in place, and
    moves the captions, chapters and resume position with the content; the FileGroup is the same one."""
    video = _make_trim_video(test_session, test_directory, video_factory, keyframe_clip)
    file_group_id, video_path = video.file_group_id, video.video_path

    job_id = trim_video_job.enqueue(description='Trim the start of episode.mp4', file_group_id=file_group_id,
                                    start=5.0)
    record = await jobs.wait_for_job(job_id)

    assert record['status'] == jobs.COMPLETE, record
    assert record['result']['warnings'] == []
    assert record['result']['start'] == pytest.approx(4.0, abs=0.002), 'Cut at the keyframe before 5 s'
    assert record['result']['duration'] == pytest.approx(6.0, abs=0.5)
    assert video_path.is_file()
    assert not trim_tmp_path(video_path).exists()

    test_session.expire_all()
    video = Video.find_by_file_group_id(test_session, file_group_id)
    assert test_session.query(FileGroup).count() == 1
    assert video.file_group.length == pytest.approx(6, abs=0.5), 'The refresh measured the trimmed file'
    assert video.ffprobe_json, 'The trimmed file was probed again'

    captions = video_path.with_suffix('.en.vtt').read_text()
    assert 'music' not in captions
    assert '00:00:02.000 --> 00:00:03.000\nhello' in captions
    assert 'hello' in video.file_group.d_text and 'music' not in video.file_group.d_text, \
        'Search reads the shifted captions'

    info_json = video.get_info_json()
    assert [(i['title'], i['start_time'], i['end_time']) for i in info_json['chapters']] == [
        ('Music', 0, 1), ('Talking', 1, pytest.approx(6, abs=0.5))]
    assert info_json['wrolpi']['trims'] == [{'start': pytest.approx(4.0, abs=0.002)}]
    # 3 s into a 6 s clip is "barely started" (see `normalize_progress`); `test_shift_resume_position` covers
    # a position which survives.
    assert video.file_group.position is None


@pytest.mark.asyncio
async def test_trim_video_job_start_matroska(test_session, test_directory, async_client, video_factory,
                                             keyframe_clip_mkv):
    """The trimmed file starts at the keyframe the captions are moved by, not at the keyframe before it.

    ffmpeg seeks a little before the position it is given when the video has B-frames.  mp4 is seeked by decode
    time, which that allows for; Matroska is seeked by presentation time, where it reaches the previous keyframe."""
    video = _make_trim_video(test_session, test_directory, video_factory, keyframe_clip_mkv)
    file_group_id, video_path = video.file_group_id, video.video_path
    # Some versions of ffmpeg start the remuxed streams a few hundredths of a second late.
    keyframe = await find_keyframe(keyframe_clip_mkv, 5.0)
    assert keyframe == pytest.approx(4.0, abs=0.1)

    job_id = trim_video_job.enqueue(description='Trim the start of episode.mkv', file_group_id=file_group_id,
                                    start=5.0)
    record = await jobs.wait_for_job(job_id)

    assert record['status'] == jobs.COMPLETE, record
    assert record['result']['start'] == pytest.approx(keyframe, abs=0.002)
    # The keyframes are 2 s apart: a cut at the previous one leaves 8 s.
    assert record['result']['duration'] == pytest.approx(6.0, abs=0.5), 'Cut at the keyframe before 5 s, not at 2 s'
    captions = video_path.with_suffix('.en.vtt').read_text()
    hours, minutes, seconds = re.search(r'(\d+):(\d+):([\d.]+) --> \S+\nhello', captions).groups()
    hello = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    assert hello == pytest.approx(6.0 - keyframe, abs=0.002), 'The captions moved by as much as was cut'


@pytest.mark.asyncio
async def test_trim_video_job_end(test_session, test_directory, async_client, video_factory, keyframe_clip):
    """Removing the end cuts at the requested position; a resume position in the removed part means the
    user has seen everything that is left."""
    video = _make_trim_video(test_session, test_directory, video_factory, keyframe_clip)
    file_group_id, video_path = video.file_group_id, video.video_path

    job_id = trim_video_job.enqueue(file_group_id=file_group_id, end=5.5)
    record = await jobs.wait_for_job(job_id)

    assert record['status'] == jobs.COMPLETE, record
    assert record['result']['duration'] == pytest.approx(5.5, abs=0.5)

    test_session.expire_all()
    video = Video.find_by_file_group_id(test_session, file_group_id)
    assert video.file_group.length == pytest.approx(5.5, abs=0.5)
    captions = video_path.with_suffix('.en.vtt').read_text()
    assert 'music' in captions and 'hello' not in captions
    assert [i['title'] for i in video.get_info_json()['chapters']] == ['Music', 'Talking']
    assert video.get_info_json()['wrolpi']['trims'] == [{'end': 5.5}]
    assert video.file_group.progress == 1.0
    assert video.file_group.position is None


@pytest.mark.asyncio
async def test_trim_video_job_nothing_before_first_keyframe(test_session, test_directory, async_client,
                                                            video_factory, keyframe_clip):
    """A start before the second keyframe would remove nothing: the Job fails and the file is untouched."""
    video = _make_trim_video(test_session, test_directory, video_factory, keyframe_clip)
    before = video.video_path.read_bytes()

    record = await jobs.wait_for_job(trim_video_job.enqueue(file_group_id=video.file_group_id, start=1.5))

    assert record['status'] == jobs.FAILED
    assert 'nothing worth removing' in record['error']
    assert video.video_path.read_bytes() == before


@pytest.mark.asyncio
async def test_trim_video_job_failure_keeps_original(test_session, test_directory, async_client, video_factory,
                                                     keyframe_clip):
    """A failed ffmpeg fails the Job and leaves the file, its captions and its info json as they were."""
    video = _make_trim_video(test_session, test_directory, video_factory, keyframe_clip)
    video_path = video.video_path
    before = video_path.read_bytes()
    captions = video_path.with_suffix('.en.vtt').read_text()

    async def fake_run_command(cmd, stdout_callback=None, **kwargs):
        trim_tmp_path(video_path).write_bytes(b'partial')
        return CommandResult(return_code=1, cancelled=False, stdout=b'', stderr=b'Conversion failed!', elapsed=1)

    with mock.patch('modules.videos.trim.find_keyframe', return_value=4.0), \
            mock.patch('wrolpi.cmd.run_command', side_effect=fake_run_command):
        record = await jobs.wait_for_job(trim_video_job.enqueue(file_group_id=video.file_group_id, start=5.0))

    assert record['status'] == jobs.FAILED
    assert 'Conversion failed!' in record['error']
    assert video_path.read_bytes() == before
    assert not trim_tmp_path(video_path).exists()
    assert video_path.with_suffix('.en.vtt').read_text() == captions
    assert 'trims' not in (video.get_info_json().get('wrolpi') or {})


@pytest.mark.asyncio
async def test_trim_video_job_after_replacing_is_not_a_failure(test_session, test_directory, async_client,
                                                              video_factory, keyframe_clip):
    """Once the trimmed file has replaced the original, a later step failing does not fail the Job (that would
    claim the original was kept, and invite a second trim): the trim completes and the failure is a warning."""
    video = _make_trim_video(test_session, test_directory, video_factory, keyframe_clip)

    with mock.patch('modules.videos.trim.retarget_file_group', side_effect=RuntimeError('database is locked')):
        record = await jobs.wait_for_job(trim_video_job.enqueue(file_group_id=video.file_group_id, end=5.5))

    assert record['status'] == jobs.COMPLETE, record
    assert any('database is locked' in i for i in record['result']['warnings'])
    # The other steps still ran.
    assert 'hello' not in video.video_path.with_suffix('.en.vtt').read_text()
    assert video.get_info_json()['wrolpi']['trims'] == [{'end': 5.5}]


@pytest.mark.asyncio
async def test_trim_video_job_cancel_after_replacing_finishes(test_session, test_directory, async_client,
                                                              video_factory, keyframe_clip):
    """A cancel which arrives after the trimmed file replaced the original cannot undo it; the captions and info
    json are still moved to match it."""
    video = _make_trim_video(test_session, test_directory, video_factory, keyframe_clip)
    from modules.videos import trim as trim_module
    real_finish = trim_module.finish_trim

    replaced = asyncio.Event()

    async def slow_finish(*args, **kwargs):
        replaced.set()
        await asyncio.sleep(jobs.JOB_CANCEL_POLL_SECONDS * 4)  # The runner cancels the Job meanwhile.
        return await real_finish(*args, **kwargs)

    with mock.patch('modules.videos.trim.finish_trim', side_effect=slow_finish):
        job_id = trim_video_job.enqueue(file_group_id=video.file_group_id, end=5.5)
        # In tests a Job runs while it is waited for.
        waiting = asyncio.create_task(jobs.wait_for_job(job_id))
        await asyncio.wait_for(replaced.wait(), timeout=30)
        assert video.video_path.stat().st_size < keyframe_clip.stat().st_size, 'The file was already trimmed'
        # Cancel as the UI does: from outside the Job.
        jobs.cancel_job(job_id)
        record = await waiting
        # The shielded finish outlives the cancelled Job; wait for it.
        for _ in range(100):
            if 'trims' in (video.get_info_json().get('wrolpi') or {}):
                break
            await asyncio.sleep(0.1)

    assert record['status'] == jobs.CANCELLED
    assert 'hello' not in video.video_path.with_suffix('.en.vtt').read_text()
    assert video.get_info_json()['wrolpi']['trims'] == [{'end': 5.5}]


@pytest.mark.asyncio
async def test_trim_video_job_wrol_mode(test_session, test_directory, async_client, video_factory, keyframe_clip,
                                        wrol_mode_fixture):
    """A trim queued before WROL Mode was enabled must not run."""
    video = _make_trim_video(test_session, test_directory, video_factory, keyframe_clip)
    before = video.video_path.read_bytes()

    await wrol_mode_fixture(True)
    record = await jobs.wait_for_job(trim_video_job.enqueue(file_group_id=video.file_group_id, end=5.0))
    await wrol_mode_fixture(False)

    assert record['status'] == jobs.FAILED
    assert 'WROL Mode' in record['error']
    assert video.video_path.read_bytes() == before


@pytest.mark.asyncio
async def test_video_keyframe_api(async_client, test_session, test_directory, video_factory, keyframe_clip):
    video = video_factory()
    shutil.copy(keyframe_clip, video.video_path)
    test_session.commit()

    request, response = await async_client.get(f'/api/videos/{video.file_group_id}/keyframe?seconds=5.3')
    assert response.status == 200, response.json
    assert response.json['seconds'] == pytest.approx(4.0, abs=0.002)

    for bad in ('abc', '-1', ''):
        request, response = await async_client.get(f'/api/videos/{video.file_group_id}/keyframe?seconds={bad}')
        assert response.status == 400, bad
    request, response = await async_client.get('/api/videos/999999/keyframe?seconds=1')
    assert response.status == 404


@pytest.mark.asyncio
async def test_video_trim_api_rejects_impossible_trims(async_client, test_session, test_directory, video_factory,
                                                      keyframe_clip):
    """A trim which could only fail as a Job is refused: nothing is queued."""
    video = _make_trim_video(test_session, test_directory, video_factory, keyframe_clip)
    url = f'/api/videos/{video.file_group_id}/trim'

    for body, reason in (
            ({'start': 0.5}, 'before the second keyframe'),
            ({'start': 1.9}, 'before the second keyframe'),
            ({'start': 9.5}, 'less than a second from the end'),
            ({'start': 500}, 'past the end'),
            ({'end': 9.5}, 'less than a second from the end'),
            ({'end': 500}, 'past the end'),
    ):
        request, response = await async_client.post(url, content=json.dumps(body))
        assert response.status == 400, (body, reason)
    assert jobs.get_jobs() == [], 'Nothing was queued'

    # The first and the last trims which are possible.
    for body in ({'start': 2.0}, {'end': 8.9}):
        request, response = await async_client.post(url, content=json.dumps(body))
        assert response.status == 200, (body, response.json)
        jobs.cancel_job(response.json['job_id'])


@pytest.mark.asyncio
async def test_video_trim_api(async_client, test_session, test_directory, video_factory, keyframe_clip,
                              wrol_mode_fixture):
    """The trim endpoint validates the request, then queues a Job."""
    video = _make_trim_video(test_session, test_directory, video_factory, keyframe_clip)
    url = f'/api/videos/{video.file_group_id}/trim'

    for body in ({}, {'start': 4, 'end': 8}, {'start': 0}, {'end': -3}):
        request, response = await async_client.post(url, content=json.dumps(body))
        assert response.status == 400, body
    request, response = await async_client.post('/api/videos/999999/trim', content=json.dumps({'start': 4}))
    assert response.status == 404
    assert jobs.get_jobs() == [], 'Nothing was queued'

    request, response = await async_client.post(url, content=json.dumps({'start': 4.5}))
    assert response.status == 200, response.json
    record = jobs.get_job(response.json['job_id'])
    assert record['name'] == 'trim_video'
    assert record['description'] == f'Trim the start of {video.video_path.name}'
    assert record['kwargs'] == {'file_group_id': video.file_group_id, 'start': 4.5, 'end': None}
    jobs.cancel_job(response.json['job_id'])

    request, response = await async_client.post(url, content=json.dumps({'end': 3}))
    assert response.status == 200, response.json
    assert jobs.get_job(response.json['job_id'])['description'] == f'Trim the end of {video.video_path.name}'
    jobs.cancel_job(response.json['job_id'])

    await wrol_mode_fixture(True)
    request, response = await async_client.post(url, content=json.dumps({'end': 3}))
    assert response.status == 403
    await wrol_mode_fixture(False)
