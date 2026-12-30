"""Whisper, run as a command by the Python of one library stack (see `worker.hardware.Stack`).

The service never imports faster-whisper: it starts this module with the stack that can use the Worker's GPU.  A
transcription that crashes (or is cancelled) ends with its process, and the GPU's memory is released between jobs.

Progress is printed to stdout, one JSON object per line.  The transcription is written to `--output` as JSON.

Never downloads while transcribing: a model is downloaded only by `download`.

Imported only as a command: the service and its tests have no faster-whisper (see `worker.models`).
"""
import argparse
import json
import pathlib
import sys
from typing import List, Optional

import ctranslate2
import numpy
from faster_whisper import WhisperModel, download_model

from worker.models import MODELS, SAMPLE_RATE, choose_compute_type


def emit(**message):
    print(json.dumps(message), flush=True)


def load_model(model_path: str, device: str, compute_type: str, models: Optional[pathlib.Path] = None):
    return WhisperModel(model_path, device=device, compute_type=compute_type,
                        download_root=str(models) if models else None, local_files_only=True)


def self_test(model_path: str, device: str) -> int:
    """Transcribe one second of silence on `device`.  Prints the compute type that worked.

    Loading a model proves little: a GPU that this stack has no code for fails only when it computes."""
    compute_type = choose_compute_type(device, ctranslate2.get_supported_compute_types(device))
    if not compute_type:
        print(f'CTranslate2 supports no compute type on {device}', file=sys.stderr)
        return 1
    model = load_model(model_path, device, compute_type)
    segments, _ = model.transcribe(numpy.zeros(SAMPLE_RATE, dtype=numpy.float32), language='en')
    list(segments)
    emit(ok=True, compute_type=compute_type)
    return 0


def transcribe(audio: pathlib.Path, output: pathlib.Path, model: str, models: pathlib.Path, device: str,
               compute_type: str, language: Optional[str] = None) -> int:
    whisper = load_model(MODELS[model], device, compute_type, models)
    # The voice filter skips silence, where Whisper invents text.
    segments, info = whisper.transcribe(str(audio), language=language or None, vad_filter=True)
    emit(language=info.language, duration=info.duration)
    result = []
    for segment in segments:
        result.append(dict(start=round(segment.start, 3), end=round(segment.end, 3), text=segment.text.strip()))
        if info.duration:
            emit(progress=round(min(segment.end / info.duration, 1) * 100, 1))
    output.write_text(json.dumps(dict(language=info.language, duration=info.duration, model=model, segments=result)))
    return 0


def download(model: str, models: pathlib.Path) -> int:
    models.mkdir(parents=True, exist_ok=True)
    download_model(MODELS[model], cache_dir=str(models))
    return 0


def main(argv: List[str] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)

    command = commands.add_parser('self-test')
    command.add_argument('--model-path', required=True, help='Directory of a converted model')
    command.add_argument('--device', required=True, choices=('cuda', 'cpu'))

    command = commands.add_parser('transcribe')
    command.add_argument('--audio', required=True, type=pathlib.Path)
    command.add_argument('--output', required=True, type=pathlib.Path)
    command.add_argument('--model', required=True, choices=sorted(MODELS))
    command.add_argument('--models', required=True, type=pathlib.Path)
    command.add_argument('--device', required=True, choices=('cuda', 'cpu'))
    command.add_argument('--compute-type', required=True)
    command.add_argument('--language')

    command = commands.add_parser('download')
    command.add_argument('--model', required=True, choices=sorted(MODELS))
    command.add_argument('--models', required=True, type=pathlib.Path)

    args = parser.parse_args(argv)
    if args.command == 'self-test':
        return self_test(args.model_path, args.device)
    if args.command == 'transcribe':
        return transcribe(args.audio, args.output, args.model, args.models, args.device, args.compute_type,
                          args.language)
    return download(args.model, args.models)


if __name__ == '__main__':
    sys.exit(main())
