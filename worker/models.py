"""The Whisper models a Worker offers.  Imports nothing heavy: the service and both library stacks import it."""
import pathlib
from typing import Optional

# The models a WROLPi may ask for, and the Hugging Face repository each is downloaded from.  Repositories are named
# (rather than faster-whisper's own short names) because the legacy stack's faster-whisper does not know the newest.
MODELS = {
    'tiny': 'Systran/faster-whisper-tiny',
    'base': 'Systran/faster-whisper-base',
    'small': 'Systran/faster-whisper-small',
    'medium': 'Systran/faster-whisper-medium',
    'large-v3': 'Systran/faster-whisper-large-v3',
    'large-v3-turbo': 'mobiuslabsgmbh/faster-whisper-large-v3-turbo',
}

SAMPLE_RATE = 16000
# GPU compute types, most preferred first.  Old GPUs support only float32.
GPU_COMPUTE_TYPES = ('float16', 'float32')
CPU_COMPUTE_TYPE = 'int8'


def model_directory(models: pathlib.Path, model: str) -> pathlib.Path:
    """Where Hugging Face keeps a downloaded model within `models`."""
    return models / f'models--{MODELS[model].replace("/", "--")}'


def is_downloaded(models: pathlib.Path, model: str) -> bool:
    """True when every file of `model` is in `models`.  A download that was interrupted is not downloaded."""
    snapshots = model_directory(models, model) / 'snapshots'
    return any(i.is_file() for i in snapshots.glob('*/model.bin')) and not any(
        (model_directory(models, model) / 'blobs').glob('*.incomplete'))


def choose_compute_type(device: str, supported) -> Optional[str]:
    """The compute type to use on `device`, of those CTranslate2 supports there.  None when it supports none."""
    if device == 'cpu':
        return CPU_COMPUTE_TYPE
    return next((i for i in GPU_COMPUTE_TYPES if i in supported), None)
