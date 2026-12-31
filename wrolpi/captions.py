#! /usr/bin/env python3
import os
import pathlib
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Generator, List, Optional, Union

import webvtt

from wrolpi.cmd import FFMPEG_BIN
from wrolpi.common import logger
from wrolpi.vendor import srt

__all__ = ['read_captions', 'read_captions_with_timestamps', 'extract_captions',
           'strip_youtube_caption_positioning']

# YouTube auto-generated captions (downloaded via yt-dlp) stamp every cue's timing line with
# `align:start position:0%`, which pins the on-screen text to the bottom-left of the player and makes it hard
# to read.  This matches only that exact signature on a cue timing line so we never touch a deliberately
# positioned cue.  The `<c>` word-timing tags in the cue text are left untouched.
YOUTUBE_CUE_SETTINGS = re.compile(
    r'^(\d{2}:\d{2}:\d{2}\.\d{3} --> \d{2}:\d{2}:\d{2}\.\d{3}) align:start position:0%[ \t]*$',
    re.MULTILINE,
)


def strip_youtube_caption_positioning(caption_path: Union[str, Path]) -> bool:
    """Remove YouTube's `align:start position:0%` cue settings from a .vtt file so the browser renders the
    captions centered.  Rewrites the file in place only if something changed.

    This is intended for captions downloaded from youtube.com; the caller is responsible for that gate.

    :return: True if the file was modified.
    """
    caption_path = pathlib.Path(caption_path)
    text = caption_path.read_text()
    new_text = YOUTUBE_CUE_SETTINGS.sub(r'\1', text)
    if new_text == text:
        return False
    # Write to a temp file in the same directory, then atomically replace the original.  A failed or partial
    # write (e.g. the volume runs out of space) can never truncate/corrupt the existing caption file.
    tmp_path = caption_path.with_name(f'{caption_path.name}.tmp')
    try:
        tmp_path.write_text(new_text)
        os.replace(tmp_path, caption_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    logger.info(f'Centered YouTube captions in {caption_path}')
    return True


def _parse_vtt_timestamp(timestamp: str) -> float:
    """Parse a VTT timestamp like '00:01:05.269' to seconds as a float."""
    parts = timestamp.strip().split(':')
    if len(parts) == 3:
        hours, minutes, seconds = parts
    elif len(parts) == 2:
        hours = '0'
        minutes, seconds = parts
    else:
        return 0.0
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _parse_caption_file(caption_path: Union[str, Path]) -> List[dict]:
    """Parse a VTT or SRT file into raw caption chunks with timestamps.
    Returns a list of dicts with 'start_seconds' and 'text' keys."""
    raw_chunks = []
    caption_path = str(caption_path)
    if caption_path.endswith('vtt'):
        for caption in webvtt.read(caption_path):
            text = str(caption.text).strip()
            if text:
                start = _parse_vtt_timestamp(caption.start)
                raw_chunks.append({'start_seconds': start, 'text': text})
    else:
        with open(caption_path, 'rt') as fh:
            contents = fh.read()
            for subtitle in srt.parse(contents):
                text = subtitle.content.strip()
                if text:
                    start = subtitle.start.total_seconds()
                    raw_chunks.append({'start_seconds': start, 'text': text})
    return raw_chunks


def _deduplicate_caption_chunks(raw_chunks: List[dict]) -> List[dict]:
    """Deduplicate caption chunks by extracting only new lines from each chunk.

    YouTube auto-captions produce overlapping chunks where each chunk repeats lines from the previous one
    plus new content.  This extracts only the new lines and assigns the chunk's start timestamp."""
    chunks = []
    last_lines = []
    for chunk in raw_chunks:
        lines = [line for line in chunk['text'].split('\n') if line.strip()]
        new_lines = [line for line in lines if line not in last_lines]
        if new_lines:
            text = '\n'.join(new_lines)
            if not chunks or text != chunks[-1]['text']:
                chunks.append({'start_seconds': chunk['start_seconds'], 'text': text})
        last_lines = lines
    return chunks


def get_caption_text(caption_path: Union[str, Path]) -> Generator:
    """Return all text from each caption of a caption file."""
    for chunk in _parse_caption_file(caption_path):
        yield chunk['text']


def get_unique_caption_lines(caption_path: Union[str, Path]) -> Generator:
    """Return all unique lines from each caption of a caption file."""
    last_line = None
    for text in get_caption_text(caption_path):
        for line in text.split('\n'):
            if line and line != last_line:
                last_line = line
                yield line


def read_captions(caption_path: Path):
    """Parse video captions from the video's captions file.  Returns deduplicated caption text as a string."""
    try:
        lines = get_unique_caption_lines(str(caption_path))
        block = '\n'.join(lines)
        return block
    except UnicodeDecodeError:
        pass
    except webvtt.errors.MalformedFileError:
        pass
    except webvtt.errors.MalformedCaptionError:
        pass
    logger.debug(f'Failed to parse caption file {caption_path}')


def read_captions_with_timestamps(caption_path: Path) -> Optional[List[dict]]:
    """Parse video captions preserving timestamps. Returns a list of dicts with 'start_seconds' and 'text' keys.
    Overlapping and duplicate lines are deduplicated."""
    try:
        raw_chunks = _parse_caption_file(caption_path)
        chunks = _deduplicate_caption_chunks(raw_chunks)
        return chunks if chunks else None
    except UnicodeDecodeError:
        pass
    except webvtt.errors.MalformedFileError:
        pass
    except webvtt.errors.MalformedCaptionError:
        pass
    logger.debug(f'Failed to parse caption file {caption_path}')
    return None


def format_vtt_timestamp(seconds: float) -> str:
    """Seconds as a WebVTT timestamp: 3661.5 -> 01:01:01.500"""
    milliseconds = max(0, round(seconds * 1000))
    hours, milliseconds = divmod(milliseconds, 3_600_000)
    minutes, milliseconds = divmod(milliseconds, 60_000)
    seconds, milliseconds = divmod(milliseconds, 1000)
    return f'{hours:02d}:{minutes:02d}:{seconds:02d}.{milliseconds:03d}'


# The comment at the top of a caption file that WROLPi generated; downloaded captions do not have it.
GENERATED_NOTE = 'NOTE Generated by WROLPi with Whisper (model {model}, language {language})'
GENERATED_NOTE_PATTERN = re.compile(
    r'^NOTE Generated by WROLPi with Whisper \(model ([^,()]*), language ([^,()]*)\)\s*$', re.MULTILINE)


def read_generated_note(caption_path: pathlib.Path) -> Optional[dict]:
    """The {language, model} of a caption file WROLPi generated, or None when it does not say so (it was
    downloaded)."""
    try:
        with caption_path.open('rt', encoding='utf-8', errors='replace') as fh:
            head = fh.read(1024)
    except OSError:
        return None
    if match := GENERATED_NOTE_PATTERN.search(head):
        model, language = match.groups()
        return {'language': language, 'model': model}
    return None


def segments_to_vtt(segments: List[dict], model: str = None, language: str = None) -> str:
    """A WebVTT file of transcribed segments, each {start, end, text} with times in seconds.

    With a `model`, the file starts with a comment that says WROLPi generated it."""
    cues = []
    for segment in segments:
        # A cue ends at a blank line, and "-->" may only be in its timing line.
        text = ' '.join(segment['text'].split()).replace('-->', '->')
        if text:
            start, end = format_vtt_timestamp(segment['start']), format_vtt_timestamp(segment['end'])
            cues.append(f'{start} --> {end}\n{text}\n')
    note = ''
    if model:
        # A comment ends at a blank line, and may not contain "-->".
        note = GENERATED_NOTE.format(model=re.sub(r'[^\w.-]', '_', model),
                                     language=re.sub(r'[^\w.-]', '_', language or 'und')) + '\n\n'
    return 'WEBVTT\n\n' + note + '\n'.join(cues)


def extract_captions(path: pathlib.Path) -> str | None:
    """Extract captions that are embedded in a video file."""
    with tempfile.TemporaryDirectory() as directory:
        directory = pathlib.Path(directory)
        file_path = directory / 'captions.vtt'

        if file_path.exists():
            raise FileNotFoundError(f'Cannot not extract captions when file already exists {path}')

        cmd = (FFMPEG_BIN, '-i', str(path.absolute()), file_path)
        try:
            subprocess.check_call(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except subprocess.SubprocessError:
            logger.debug(f'Unable to extract subtitles {path}')
            return ''
        if file_path.stat().st_size > 0:
            captions = read_captions(file_path)
            return captions

    # No captions could be extracted.
    return None
