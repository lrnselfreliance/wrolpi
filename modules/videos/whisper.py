"""Captions for a Video, transcribed with Whisper by a WROLPi Worker (see `wrolpi.worker_client`).

Whisper is too slow to run on a Raspberry Pi.  This WROLPi extracts the Video's audio (small, and cheap to make),
sends it to the Worker, and writes the transcription beside the Video as `<video>.<language>.vtt`.
"""
import asyncio
import pathlib
import re
import tempfile
from typing import Optional

from wrolpi import worker_client
from wrolpi.captions import segments_to_vtt
from wrolpi.cmd import FFMPEG_BIN
from wrolpi.common import logger, get_relative_to_media_directory, wrol_mode_enabled
from wrolpi.db import get_db_session
from wrolpi.jobs import register_job, get_current_job

logger = logger.getChild(__name__)

# What Whisper hears: 16 kHz mono.  Opus at this bitrate is about 11 MB an hour.
AUDIO_ARGS = ('-vn', '-ac', '1', '-ar', '16000', '-c:a', 'libopus', '-b:a', '24k')
# Reading a long video from a slow drive.
EXTRACT_TIMEOUT = 60 * 60
# The language codes Whisper reports are two or three letters.
LANGUAGE_PATTERN = re.compile(r'[a-z]{2,3}')

# Waiting Jobs all run at once; only one of them reads a video at a time.  Jobs run in one process (the perpetual
# process), so a lock of this process is enough.
_extract_lock: Optional[asyncio.Lock] = None


def _get_extract_lock() -> asyncio.Lock:
    global _extract_lock
    if _extract_lock is None:
        _extract_lock = asyncio.Lock()
    return _extract_lock


def caption_path_for(video_path: pathlib.Path, language: str) -> pathlib.Path:
    """Where a Video's captions in `language` are written: beside it, named as yt-dlp names them."""
    if not LANGUAGE_PATTERN.fullmatch(language or ''):
        language = 'und'
    return video_path.with_name(f'{video_path.stem}.{language}.vtt')


async def extract_audio(video_path: pathlib.Path, audio_path: pathlib.Path):
    """Write the Video's audio as Whisper hears it."""
    if not FFMPEG_BIN:
        raise RuntimeError('ffmpeg is not installed')
    cmd = (FFMPEG_BIN, '-nostdin', '-y', '-i', video_path, *AUDIO_ARGS, audio_path)
    async with _get_extract_lock():
        result = await get_current_job().run_command(cmd, timeout=EXTRACT_TIMEOUT)
    if result.return_code != 0 or not audio_path.is_file() or not audio_path.stat().st_size:
        raise RuntimeError(f'Could not extract the audio of {video_path.name}')


@register_job('generate_video_captions', waits=True)
async def generate_video_captions_job(file_group_id: int, language: Optional[str] = None) -> dict:
    """Have the Worker transcribe a Video, write the captions beside it, then index them.

    A waiting Job: most of its time is the Worker's, so other Jobs do not wait for it."""
    from modules.videos.models import Video
    from wrolpi.files.worker import file_worker

    # The API refuses to queue in WROL Mode; this catches a Job queued before it was enabled.
    if wrol_mode_enabled():
        raise RuntimeError('Cannot generate captions while WROL Mode is enabled')

    job = get_current_job()
    with get_db_session() as session:
        video = Video.find_by_file_group_id(session, file_group_id)
        video_path = video.video_path
        if not video_path or not video_path.is_file():
            raise RuntimeError(f'Video file does not exist: {video_path}')
        if video.caption_paths:
            raise RuntimeError(f'{video_path.name} already has captions')

    last = dict()

    def on_update(worker_job: dict):
        """Show the Worker's progress as this Job's."""
        status, position = worker_job['status'], worker_job.get('position')
        if (status, position) != (last.get('status'), last.get('position')):
            if status == 'queued':
                job.log(f'Waiting for the Worker: {position or 0} job(s) ahead')
            elif status == 'running':
                job.log('The Worker is transcribing')
        last.update(status=status, position=position)
        if status == 'running' and worker_job.get('progress') is not None:
            job.set_progress(worker_job['progress'])

    with tempfile.TemporaryDirectory(prefix='wrolpi-captions-') as directory:
        audio_path = pathlib.Path(directory) / 'audio.opus'
        job.log(f'Extracting the audio of {video_path.name}')
        await extract_audio(video_path, audio_path)
        job.log(f'Sending {audio_path.stat().st_size // 1024} KiB of audio to the Worker')
        result = await worker_client.transcribe(audio_path, language=language, on_update=on_update)

    if not result.get('segments'):
        raise RuntimeError(f'The Worker heard no speech in {video_path.name}')

    caption_path = caption_path_for(video_path, result.get('language'))
    if caption_path.exists():
        # Written while the Worker was transcribing (a download finished, a file was uploaded).
        raise RuntimeError(f'{caption_path.name} already exists')
    caption_path.write_text(segments_to_vtt(result['segments']), encoding='utf-8')
    job.log(f'Wrote {caption_path.name} ({len(result["segments"])} captions, model {result.get("model")})')

    # The Video has text it did not have: the modeler must read its captions when the refresh finds the file.
    with get_db_session(commit=True) as session:
        Video.find_by_file_group_id(session, file_group_id).file_group.indexed = False

    refresh_id = file_worker.queue_refresh([caption_path], send_events=False)
    await file_worker.wait_for_job(refresh_id)

    return {'path': str(get_relative_to_media_directory(caption_path)), 'language': result.get('language'),
            'model': result.get('model')}
