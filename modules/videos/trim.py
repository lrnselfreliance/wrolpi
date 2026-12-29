"""Remove the start or the end of a Video without re-encoding it.

The streams are copied, so a trimmed start must begin on a video keyframe.  `find_keyframe` finds
the keyframe at or before the position the user chose; the trim keeps that extra moment rather
than cutting into what the user chose to keep.  An end can be cut anywhere.

The file is replaced in place (same path, same container), like a transcode.  Everything that
holds a time into the file follows it: caption cues, the info json's duration and chapters, and
the user's resume position.
"""
import asyncio
import json
import os
import pathlib
import re
import shutil
import time
from typing import List, Optional

from modules.videos.common import ffprobe_json
from modules.videos.transcode import (
    FASTSTART_CONTAINERS, MINIMUM_FREE_SPACE_RATIO,
    TRANSCODE_TIMEOUT, _acquire_transcode_lock, _duration, _verify_tail_decodes, get_stream_codec_names,
    make_ffmpeg_progress_parser, probe_for_verify, refresh_recorded_sha256, retarget_file_group,
)
from wrolpi.cmd import FFMPEG_BIN, FFPROBE_BIN, run_command
from wrolpi.common import logger, get_relative_to_media_directory, wrol_mode_enabled
from wrolpi.dates import now
from wrolpi.db import get_db_session
from wrolpi.files.progress import normalize_progress, save_recently_viewed_config
from wrolpi.jobs import register_job, get_current_job
from wrolpi.vars import DEFAULT_FILE_PERMISSIONS

logger = logger.getChild(__name__)

# How far before the chosen position `find_keyframe` looks for a keyframe, widest last.  Keyframes
# are usually seconds apart; a static "loading" screen can stretch that to tens of seconds.
KEYFRAME_SEARCH_WINDOWS = (30.0, 300.0)
KEYFRAME_PROBE_TIMEOUT = 60
# Less than this removed is not worth rewriting the file for.  The UI refuses the same (MINIMUM_TRIM_SECONDS in
# app/src/components/VideoEditMenu.js).
MINIMUM_TRIM_SECONDS = 1.0
# How far the trimmed file's duration may be from the cut that was asked for: a frame or two at the cut and the
# audio encoder's priming, never a percent of a long video.  The captions, chapters and resume position are moved
# by the cut that was asked for, so a file further off than this would not match them.
TRIM_DURATION_TOLERANCE_SECONDS = 2.0
# ffmpeg seeks this far before the position it is given when any stream of the input has B-frames (it is seeking
# by decode time, which is behind the presentation time).  A container which is seeked by presentation time
# (Matroska, WebM) would reach the keyframe before the one asked for, so the trim asks for this much later.
FFMPEG_SEEK_LEAD_SECONDS = 3 / 23
# Past the lead, so rounding the position cannot land a hair before the keyframe.
FFMPEG_SEEK_MARGIN_SECONDS = 0.002

CAPTION_SUFFIXES = ('.vtt', '.srt')
# A caption timestamp: [HH:]MM:SS.mmm (WebVTT) or HH:MM:SS,mmm (SRT).
_TIME = r'(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{3})'
_CUE_TIMING = re.compile(rf'^(\s*){_TIME}(\s*-->\s*){_TIME}(.*)$')
# WebVTT karaoke timestamps inside a cue's text (YouTube's automatic captions use them).
_INLINE_TIME = re.compile(rf'<{_TIME}>')


def trim_tmp_path(video_path: pathlib.Path) -> pathlib.Path:
    """Where ffmpeg writes the trimmed file before it replaces the original.  Hidden, so a refresh skips it,
    and in the same directory, so the replacement is an atomic rename."""
    return video_path.with_name(f'.{video_path.stem}.trim{video_path.suffix}')


def _float(value) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _keyframe_stream_index(probe: dict) -> Optional[int]:
    """The index of the first real video stream; an embedded thumbnail (attached picture) is not one."""
    for stream in probe.get('streams') or []:
        if stream.get('codec_type') == 'video' and not (stream.get('disposition') or {}).get('attached_pic'):
            return stream.get('index')
    return None


async def _probe_keyframes(video_path: pathlib.Path, stream_index: int, start: float, end: float) -> List[float]:
    """The presentation times of the keyframes of a stream between two absolute times."""
    cmd = (FFPROBE_BIN, '-v', 'error', '-select_streams', str(stream_index), '-skip_frame', 'nokey',
           '-show_entries', 'frame=pts_time,best_effort_timestamp_time',
           '-read_intervals', f'{start:.3f}%{end:.3f}', '-of', 'json', str(video_path))
    result = await run_command(cmd, timeout=KEYFRAME_PROBE_TIMEOUT)
    if result.return_code != 0:
        raise RuntimeError(f'ffprobe failed to read keyframes of {video_path}: {result.stderr.decode()[-500:]}')
    frames = json.loads(result.stdout or b'{}').get('frames') or []
    times = []
    for frame in frames:
        time = _float(frame.get('pts_time'))
        # A keyframe at 0.0 is a keyframe: test for None, not falsiness.
        times.append(time if time is not None else _float(frame.get('best_effort_timestamp_time')))
    return [i for i in times if i is not None]


async def find_keyframe(video_path: pathlib.Path, seconds: float) -> float:
    """The position (seconds from the start of the file, as a player counts) of the video keyframe at or before
    `seconds`.  A file without a video stream can be cut anywhere: `seconds` is returned.  0 when no keyframe
    is found close enough before `seconds`; a trim there removes nothing."""
    seconds = max(0.0, float(seconds))
    probe = await ffprobe_json(video_path)
    stream_index = _keyframe_stream_index(probe)
    if stream_index is None:
        return seconds

    # ffprobe reports absolute times; a player (and `ffmpeg -ss`) counts from the file's start time.
    start_time = _float((probe.get('format') or {}).get('start_time')) or 0.0
    target = start_time + seconds
    for window in KEYFRAME_SEARCH_WINDOWS:
        # A little past the target: a keyframe exactly at the target is the one wanted.
        times = await _probe_keyframes(video_path, stream_index, max(0.0, target - window), target + 1)
        # 1 ms of slack: the player's position and ffprobe's are rounded differently.
        before = [i for i in times if i <= target + 0.001]
        if before:
            return round(max(0.0, max(before) - start_time), 3)
        if target - window <= 0:
            break
    return 0.0


def _seconds(match: tuple) -> float:
    hours, minutes, seconds, millis = match
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds) + int(millis) / 1000


def _timestamp(seconds: float, srt: bool) -> str:
    millis = int(round(max(0.0, seconds) * 1000))
    hours, millis = divmod(millis, 3_600_000)
    minutes, millis = divmod(millis, 60_000)
    secs, millis = divmod(millis, 1000)
    return f'{hours:02d}:{minutes:02d}:{secs:02d}{"," if srt else "."}{millis:03d}'


def shift_time_range(begin: float, end: float, start: Optional[float], stop: Optional[float]) \
        -> Optional[tuple]:
    """Where a span of the original file lands in the trimmed file, which kept `start` (seconds, or None) to
    `stop` (seconds, or None) of the original.  None when none of the span was kept."""
    if stop is not None:
        if begin >= stop:
            return None
        end = min(end, stop)
    if start:
        begin, end = begin - start, end - start
        if end <= 0:
            return None
        begin = max(0.0, begin)
    return begin, end


def shift_captions(text: str, start: Optional[float], stop: Optional[float], srt: bool) -> str:
    """Rewrite WebVTT or SRT captions for a file trimmed to `start`..`stop`: cues move with the content they
    caption, and cues of the removed part are dropped.  SRT cues are numbered again."""
    # Only an empty line ends a cue: YouTube's captions put a line of one space inside their cues.
    blocks = text.replace('\r\n', '\n').split('\n\n')
    kept = []
    for block in blocks:
        lines = block.split('\n')
        timing = next((n for n, line in enumerate(lines) if _CUE_TIMING.match(line)), None)
        if timing is None:
            # The WEBVTT header, NOTE, STYLE, REGION: not a cue.
            kept.append(block)
            continue
        match = _CUE_TIMING.match(lines[timing])
        groups = match.groups()
        indent, arrow, settings = groups[0], groups[5], groups[10]
        span = shift_time_range(_seconds(groups[1:5]), _seconds(groups[6:10]), start, stop)
        if span is None:
            continue
        lines[timing] = f'{indent}{_timestamp(span[0], srt)}{arrow}{_timestamp(span[1], srt)}{settings}'
        if not srt:
            def inline(m):
                return f'<{_timestamp(min(max(_seconds(m.groups()) - (start or 0), span[0]), span[1]), False)}>'

            lines[timing + 1:] = [_INLINE_TIME.sub(inline, line) for line in lines[timing + 1:]]
        kept.append('\n'.join(lines))

    if srt:
        number = 0
        for n, block in enumerate(kept):
            lines = block.split('\n')
            if len(lines) > 1 and lines[0].strip().isdigit() and _CUE_TIMING.match(lines[1]):
                number += 1
                lines[0] = str(number)
                kept[n] = '\n'.join(lines)
    return '\n\n'.join(kept)


def shift_caption_file(path: pathlib.Path, start: Optional[float], stop: Optional[float]):
    """Shift a caption file in place.  Written beside it, then renamed over it: a failure leaves the original."""
    srt = path.suffix.lower() == '.srt'
    text = path.read_text(encoding='utf-8', errors='replace')
    tmp_path = path.with_name(f'.{path.name}.trim')
    try:
        tmp_path.write_text(shift_captions(text, start, stop, srt), encoding='utf-8')
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def shift_info_json(info_json: dict, start: Optional[float], stop: Optional[float], duration: Optional[float],
                    record: bool = True) -> dict:
    """The info json of a trimmed file: its duration and chapters follow the file, and (when `record`) the trim
    is recorded in the `wrolpi` section, which survives a metadata re-download (see `reapply_trims`)."""
    if duration is not None:
        info_json['duration'] = round(duration, 3)
    chapters = []
    for chapter in info_json.get('chapters') or []:
        begin, end = _float(chapter.get('start_time')), _float(chapter.get('end_time'))
        if begin is None or end is None:
            continue
        span = shift_time_range(begin, end, start, stop)
        if span:
            chapters.append({**chapter, 'start_time': round(span[0], 3), 'end_time': round(span[1], 3)})
    if info_json.get('chapters'):
        info_json['chapters'] = chapters
    if not record:
        return info_json
    wrolpi = info_json.setdefault('wrolpi', {})
    trim = {'start': start} if start else {'end': stop}
    wrolpi['trims'] = [*(wrolpi.get('trims') or []), trim]
    return info_json


def reapply_trims(info_json: dict, trims: List[dict]) -> dict:
    """A freshly downloaded info json describes the untrimmed video; move its duration and chapters by the trims
    recorded for the file (oldest first), as each trim did."""
    for trim in trims or []:
        start, stop = _float(trim.get('start')), _float(trim.get('end'))
        if not start and stop is None:
            continue
        duration = _float(info_json.get('duration'))
        if duration is not None:
            duration = max(0.0, duration - start) if start else min(duration, stop)
        shift_info_json(info_json, start, stop, duration, record=False)
    return info_json


def shift_resume_position(file_group, start: Optional[float], stop: Optional[float], duration: Optional[float]):
    """Keep the user's place in a trimmed file: a resume position moves with the content.

    The change is stamped now: a browser compares the server's position with the one it saved itself (when the
    user paused to trim) and keeps the newer, which must be this one."""
    position = file_group.position
    if not position or position.get('kind') != 'time' or not duration:
        return
    seconds = _float(position.get('seconds'))
    if seconds is None:
        return
    if stop is not None and seconds >= stop:
        # The user was in the part which was removed; everything they kept, they have seen.
        progress, new_position = 1.0, None
    else:
        seconds = max(0.0, seconds - (start or 0))
        progress = min(1.0, seconds / duration)
        new_position = {**position, 'seconds': round(seconds, 3), 'updated_at': int(time.time() * 1000)}
    file_group.progress, file_group.position = normalize_progress(progress, new_position)
    # Without a position, the browser dates the server's progress by when the file was viewed.
    file_group.viewed = now()
    save_recently_viewed_config.activate_switch()


def validate_trim_request(start: Optional[float], end: Optional[float], duration: Optional[float] = None):
    """@raise ValueError: unless exactly one of `start` and `end` is a positive number of seconds, which leaves
    some of a video of `duration` seconds (when it is known) to keep or to remove."""
    if (start is None) == (end is None):
        raise ValueError('Trim either the start or the end of the video')
    value = start if start is not None else end
    if not isinstance(value, (int, float)) or value != value or value <= 0:
        raise ValueError(f'The trim position must be a positive number of seconds, not {value!r}')
    if duration and value >= duration - MINIMUM_TRIM_SECONDS:
        if start is not None:
            raise ValueError(f'Cannot remove everything before {start:.1f}s of a {duration:.1f}s video')
        raise ValueError(f'There is nothing after {end:.1f}s of a {duration:.1f}s video to remove')


async def find_trim_start(video_path: pathlib.Path, start: float) -> float:
    """The keyframe that a trim which removes everything before `start` will cut at.

    @raise ValueError: when that keyframe is too close to the start of the video to be worth removing."""
    keyframe = await find_keyframe(video_path, start)
    if keyframe < MINIMUM_TRIM_SECONDS:
        raise ValueError(f'The keyframe before this point is less than {MINIMUM_TRIM_SECONDS:g} second from '
                         f'the start of the video; there is nothing worth removing')
    return keyframe


def keyframe_seek_position(probe: dict, keyframe: float) -> float:
    """The position to give `ffmpeg -ss` so that a stream copy starts on the keyframe at `keyframe`.

    Once ffmpeg has stepped back from the position, it must still be at or after the keyframe.  In a container
    seeked by decode time it then sits a few frames (the decode delay) past the keyframe's entry, which is the
    right one for as long as keyframes are further apart than that delay."""
    if any(int(i.get('has_b_frames') or 0) for i in probe.get('streams') or []):
        return keyframe + FFMPEG_SEEK_LEAD_SECONDS + FFMPEG_SEEK_MARGIN_SECONDS
    return keyframe


async def trim_video_file(video_path: pathlib.Path, start: Optional[float] = None, end: Optional[float] = None,
                          duration: Optional[float] = None) -> float:
    """Replace `video_path` with a copy which starts at `start` (a keyframe) or stops at `end`.  Streams are
    copied, never re-encoded.  Waits for the machine-wide transcode lock.  Returns the new duration.

    @raise RuntimeError: when ffmpeg fails, the output is not a complete copy, or there is not enough space.
    """
    if not FFMPEG_BIN:
        raise RuntimeError('ffmpeg was not found')
    lock = await _acquire_transcode_lock()
    try:
        return await _trim_video_file(video_path, start, end, duration)
    finally:
        lock.release()


async def _trim_video_file(video_path: pathlib.Path, start: Optional[float], end: Optional[float],
                           duration: Optional[float]) -> float:
    source_size = video_path.stat().st_size
    free = shutil.disk_usage(video_path.parent).free
    if free < MINIMUM_FREE_SPACE_RATIO * source_size:
        raise RuntimeError(f'Not enough free space to trim {video_path} ({free} bytes free, '
                           f'the video is {source_size} bytes)')

    source_probe = await probe_for_verify(video_path)
    source_duration = _duration(source_probe) or duration
    if not source_duration:
        raise RuntimeError(f'Cannot trim {video_path}: its duration is unknown')
    if start is not None and start >= source_duration - MINIMUM_TRIM_SECONDS:
        raise RuntimeError(f'Cannot remove everything before {start:.1f}s of a {source_duration:.1f}s video')
    if end is not None and end >= source_duration - MINIMUM_TRIM_SECONDS:
        raise RuntimeError(f'There is nothing after {end:.1f}s of a {source_duration:.1f}s video to remove')
    expected = source_duration - start if start is not None else end

    suffix = video_path.suffix.lstrip('.').lower()
    tmp_path = trim_tmp_path(video_path)
    seek = keyframe_seek_position(source_probe, start) if start is not None else None
    cmd = ('/usr/bin/nice', '-n19',
           FFMPEG_BIN, '-y',
           # Before the input: seek to the keyframe, and keep everything from it (stream copy).
           *(('-ss', f'{seek:.3f}') if seek is not None else ()),
           '-i', str(video_path),
           *(('-to', f'{end:.3f}') if end is not None else ()),
           # Every stream (thumbnails, subtitles, languages) and the chapters, which ffmpeg moves with the
           # cut; data streams (timecodes) cannot always be copied, and nothing plays them.
           '-map', '0', '-dn', '-ignore_unknown', '-map_chapters', '0',
           '-c', 'copy',
           # The kept part starts at 0.
           '-avoid_negative_ts', 'make_zero',
           *(('-movflags', '+faststart') if suffix in FASTSTART_CONTAINERS else ()),
           '-nostats', '-progress', 'pipe:1',
           str(tmp_path))
    what = f'before {start:.3f}s' if start is not None else f'after {end:.3f}s'
    logger.warning(f'Trimming {video_path}: removing everything {what}')
    try:
        job = get_current_job()
        runner = job.run_command if job else run_command
        if job:
            result = await job.run_command(cmd, cwd=video_path.parent, timeout=TRANSCODE_TIMEOUT,
                                           stdout_callback=make_ffmpeg_progress_parser(expected, job.set_progress))
        else:
            result = await run_command(cmd, cwd=video_path.parent, timeout=TRANSCODE_TIMEOUT)
        if result.return_code != 0:
            raise RuntimeError(f'ffmpeg exited with {result.return_code} while trimming {video_path}:'
                               f'\n{result.stderr.decode()[-2000:]}')

        # The original is only replaced by a complete copy of the part kept.
        output_probe = await probe_for_verify(tmp_path)
        verify_trim_output(source_probe, output_probe, expected, source_duration)
        await _verify_tail_decodes(tmp_path, runner)
    except BaseException:
        # Also a cancelled Job: never leave the partial output behind.
        tmp_path.unlink(missing_ok=True)
        raise

    fd = os.open(tmp_path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    # The old ffprobe sidecar describes the untrimmed file.
    video_path.with_suffix('.ffprobe.json').unlink(missing_ok=True)
    tmp_path.rename(video_path)
    video_path.chmod(DEFAULT_FILE_PERMISSIONS)
    fd = os.open(video_path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    except OSError:
        pass  # Some filesystems refuse directory fsync; the rename is still atomic.
    finally:
        os.close(fd)
    return _duration(output_probe) or expected


def verify_trim_output(source: dict, output: dict, expected_duration: float, source_duration: float):
    """The trimmed file must have every kind of stream the source has, with the same codecs, be shorter than the
    source, and last the expected duration (within TRIM_DURATION_TOLERANCE_SECONDS).

    @raise RuntimeError: describing the first failed check."""
    if not output or output.get('streams') is None:
        raise RuntimeError('Trim output could not be probed (no streams); its index may be missing')
    for kind in ('video', 'audio'):
        source_codecs = get_stream_codec_names(source, kind)
        output_codecs = get_stream_codec_names(output, kind)
        if source_codecs and output_codecs[:1] != source_codecs[:1]:
            raise RuntimeError(f'Trim output {kind} is {output_codecs[:1] or "missing"}, '
                               f'expected {source_codecs[0]}')
    output_duration = _duration(output)
    if output_duration is None:
        raise RuntimeError('Trim output has no duration')
    if abs(output_duration - expected_duration) > TRIM_DURATION_TOLERANCE_SECONDS:
        raise RuntimeError(f'Trim output duration is {output_duration:.1f}s, expected {expected_duration:.1f}s')
    # At least half of the smallest trim must be gone: an output as long as its source removed nothing.
    if output_duration > source_duration - MINIMUM_TRIM_SECONDS / 2:
        raise RuntimeError(f'Trim output ({output_duration:.1f}s) is not shorter than the video '
                           f'({source_duration:.1f}s)')


def apply_trim_to_sidecars(file_group_id: int, start: Optional[float], end: Optional[float],
                           duration: Optional[float]) -> List[str]:
    """Make the Video's captions, info json, search text and resume position match its trimmed file.  Committed.

    The file is already trimmed, so a step which fails does not stop the others; it is returned as a warning."""
    from modules.videos.models import Video

    warnings = []
    with get_db_session(commit=True) as session:
        video = Video.find_by_file_group_id(session, file_group_id)
        for path in video.file_group.my_paths():
            if path.suffix.lower() in CAPTION_SUFFIXES and path.is_file():
                try:
                    shift_caption_file(path, start, end)
                except Exception as e:
                    logger.error(f'Failed to shift the captions {path}', exc_info=e)
                    warnings.append(f'The captions {path.name} could not be moved to match: {e}')
        try:
            if info_json := video.get_info_json():
                video.replace_info_json(shift_info_json(info_json, start, end, duration), clean=False)
        except Exception as e:
            logger.error(f'Failed to update the info json of {video}', exc_info=e)
            warnings.append(f'The info json could not be updated: {e}')
        # The searchable caption text is read again from the shifted captions when the Video is modeled.
        video.file_group.d_text = None
        shift_resume_position(video.file_group, start, end, duration)
    return warnings


async def finish_trim(file_group_id: int, video_path: pathlib.Path, start: Optional[float], end: Optional[float],
                      duration: Optional[float]) -> List[str]:
    """Everything after the trimmed file replaced the original: the sidecars, a re-index, the recorded sums.

    None of it can undo the trim, so a failure is a warning, not a failed Job."""
    from wrolpi.files.worker import file_worker

    warnings = []
    try:
        warnings.extend(await asyncio.to_thread(apply_trim_to_sidecars, file_group_id, start, end, duration))
    except Exception as e:
        logger.error(f'Failed to update the files of the trimmed {video_path}', exc_info=e)
        warnings.append(f'The captions, info json or resume position could not be updated: {e}')
    try:
        # The streams changed: the FileGroup is re-modeled (length, ffprobe, captions) by the refresh.
        retarget_file_group(file_group_id, video_path, video_path)
        job_id = file_worker.queue_refresh([video_path], send_events=False)
        await file_worker.wait_for_job(job_id)
    except Exception as e:
        logger.error(f'Failed to refresh the trimmed {video_path}', exc_info=e)
        warnings.append(f'The video could not be refreshed; refresh it to show its new length: {e}')
    try:
        await refresh_recorded_sha256(file_group_id)
    except Exception as e:
        logger.error(f'Failed to hash the trimmed {video_path}', exc_info=e)
        warnings.append(f'The recorded sha256 could not be updated: {e}')
    for warning in warnings:
        logger.warning(warning)
    return warnings


@register_job('trim_video')
async def trim_video_job(file_group_id: int, start: Optional[float] = None, end: Optional[float] = None) -> dict:
    """Remove everything before `start` (from its keyframe) or after `end` of a Video's file, then re-index it.

    Run as a Job (`trim_video_job.enqueue(...)`) so the user can watch and cancel it.  Cancelling stops the trim
    only until the trimmed file replaces the original; after that, its files are always brought in line with it."""
    from modules.videos.models import Video

    if wrol_mode_enabled():
        raise RuntimeError('Cannot trim while WROL Mode is enabled')
    with get_db_session() as session:
        video = Video.find_by_file_group_id(session, file_group_id)
        video_path = video.video_path
        duration = video.file_group.length
        if not video_path or not video_path.is_file():
            raise RuntimeError(f'Video file does not exist: {video_path}')

    # The API refused what it could; the video may have changed since this Job was queued.
    validate_trim_request(start, end, duration)
    if start is not None:
        # The UI sends the keyframe it showed; finding it again also covers a request made without one.
        start = await find_trim_start(video_path, start)

    new_duration = await trim_video_file(video_path, start=start, end=end, duration=duration)

    # Shielded: a cancel arriving now must not leave the trimmed file with captions on the old timeline.
    finishing = asyncio.ensure_future(finish_trim(file_group_id, video_path, start, end, new_duration))
    try:
        warnings = await asyncio.shield(finishing)
    except asyncio.CancelledError:
        logger.warning(f'The trim of {video_path} was already applied; finishing it before cancelling')
        await finishing
        raise

    return {'path': str(get_relative_to_media_directory(video_path)), 'start': start, 'end': end,
            'duration': new_duration, 'warnings': warnings}
