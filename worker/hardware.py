"""Which GPU this Worker has, and which library stack can use it.

NVIDIA's libraries stop supporting old GPUs, so one build of them cannot use every GPU.  The Worker's image has two
stacks of them, each in its own virtual environment, and tries the ones that could use its GPU: a stack is used only
after it has transcribed with the GPU (`self_test`).  When none can, the Worker uses the CPU and says why.
"""
import dataclasses
import json
import logging
import os
import pathlib
import subprocess
from typing import List, Optional, Tuple

from worker.models import CPU_COMPUTE_TYPE

logger = logging.getLogger(__name__)

WORKER_DIRECTORY = pathlib.Path(os.environ.get('WORKER_DIRECTORY', '/opt/worker'))
# A tiny model in the image; a stack is tested with it before any model is downloaded.
SELF_TEST_MODEL = WORKER_DIRECTORY / 'self-test-model'
SELF_TEST_TIMEOUT = 300
# The directory `worker` is in, so a stack's Python can import it.
PACKAGE_DIRECTORY = pathlib.Path(__file__).resolve().parent.parent

ComputeCapability = Tuple[int, int]


@dataclasses.dataclass(frozen=True)
class Stack:
    """A virtual environment with one generation of CTranslate2 and NVIDIA's libraries.

    `oldest` and `newest` are the GPU compute capabilities its libraries have code for."""
    name: str
    oldest: ComputeCapability
    newest: Optional[ComputeCapability] = None

    @property
    def directory(self) -> pathlib.Path:
        return WORKER_DIRECTORY / self.name

    @property
    def python(self) -> pathlib.Path:
        return self.directory / 'bin/python'

    def supports(self, capability: Optional[ComputeCapability]) -> bool:
        """An unknown capability (an old driver does not report it) may be supported: the self-test decides."""
        if capability is None:
            return True
        return self.oldest <= capability and (self.newest is None or capability <= self.newest)

    def environment(self) -> dict:
        """The stack's NVIDIA libraries are Python packages; CTranslate2 finds them only on the library path."""
        libraries = sorted(str(i) for i in self.directory.glob('lib/python3.*/site-packages/nvidia/*/lib'))
        return dict(os.environ, LD_LIBRARY_PATH=':'.join(libraries), PYTHONPATH=str(PACKAGE_DIRECTORY))


# cuDNN 9 supports nothing older than Turing (7.5).
CURRENT = Stack('current', oldest=(7, 5))
# CTranslate2 3 with CUDA 11: Kepler's GTX 780 (3.5) to Ada (8.9).
LEGACY = Stack('legacy', oldest=(3, 5), newest=(8, 9))
# Tried in this order.  The CPU always uses the first.
STACKS = (CURRENT, LEGACY)


@dataclasses.dataclass(frozen=True)
class Gpu:
    name: str
    driver: str
    memory_mib: int
    compute_capability: Optional[ComputeCapability] = None

    def __json__(self) -> dict:
        capability = '.'.join(map(str, self.compute_capability)) if self.compute_capability else None
        return dict(name=self.name, driver=self.driver, memory_mib=self.memory_mib, compute_capability=capability)


@dataclasses.dataclass(frozen=True)
class Engine:
    """How this Worker transcribes."""
    device: str  # 'cuda' or 'cpu'
    stack: Stack
    compute_type: str
    # Why the GPU is not used, in words a WROLPi's maintainer can act on.  None when it is.
    reason: Optional[str] = None
    gpu: Optional[Gpu] = None

    def __json__(self) -> dict:
        return dict(device=self.device, stack=self.stack.name, compute_type=self.compute_type, reason=self.reason,
                    gpu=self.gpu.__json__() if self.gpu else None)


def _nvidia_smi(fields: str) -> Optional[List[str]]:
    """The first GPU's `fields`, or None when nvidia-smi has no GPU (or does not know a field)."""
    cmd = ('nvidia-smi', f'--query-gpu={fields}', '--format=csv,noheader,nounits')
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = result.stdout.strip().splitlines()
    if result.returncode != 0 or not lines:
        return None
    return [i.strip() for i in lines[0].split(',')]


def detect_gpu() -> Optional[Gpu]:
    """The first NVIDIA GPU this container was given, if any."""
    values = _nvidia_smi('name,driver_version,memory.total,compute_cap')
    if not values:
        # Old drivers do not report the compute capability.
        values = _nvidia_smi('name,driver_version,memory.total')
    if not values:
        return None
    capability = None
    if len(values) > 3:
        try:
            major, _, minor = values[3].partition('.')
            capability = (int(major), int(minor or 0))
        except ValueError:
            pass
    try:
        memory = int(float(values[2]))
    except ValueError:
        memory = 0
    return Gpu(name=values[0], driver=values[1], memory_mib=memory, compute_capability=capability)


def self_test(stack: Stack, device: str) -> Tuple[Optional[str], str]:
    """Transcribe on `device` with `stack`.  Returns (the compute type that worked or None, the error's last line)."""
    cmd = (str(stack.python), '-m', 'worker.transcribe', 'self-test', '--model-path', str(SELF_TEST_MODEL),
           '--device', device)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=SELF_TEST_TIMEOUT,
                                env=stack.environment())
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, str(e)
    if result.returncode == 0:
        for line in reversed(result.stdout.strip().splitlines()):
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and message.get('ok'):
                return message['compute_type'], ''
    error = (result.stderr.strip().splitlines() or ['no output'])[-1]
    return None, error


def choose_engine() -> Engine:
    """Find the fastest way this Worker can transcribe.  Blocking, and slow: it loads a model for each stack tried."""
    gpu = detect_gpu()
    reason = None
    if not gpu:
        reason = 'No NVIDIA GPU was found.'
    else:
        stacks = [i for i in STACKS if i.supports(gpu.compute_capability)]
        if not stacks:
            reason = f'{gpu.name} is too old for GPU transcription.'
        errors = []
        for stack in stacks:
            compute_type, error = self_test(stack, 'cuda')
            if compute_type:
                logger.info(f'Using {gpu.name} with the {stack.name} stack ({compute_type})')
                return Engine(device='cuda', stack=stack, compute_type=compute_type, gpu=gpu)
            logger.warning(f'{gpu.name} failed the {stack.name} stack: {error}')
            errors.append(f'{stack.name}: {error}')
        if errors:
            reason = f'{gpu.name} (driver {gpu.driver}) could not transcribe.  ' + '  '.join(errors)

    logger.warning(f'Using the CPU: {reason}')
    compute_type, error = self_test(CURRENT, 'cpu')
    if not compute_type:
        # Report it, but still offer the CPU: a job's own error says more than refusing every job.
        reason = f'{reason}  The CPU self-test also failed: {error}'
        compute_type = CPU_COMPUTE_TYPE
    return Engine(device='cpu', stack=CURRENT, compute_type=compute_type, reason=reason, gpu=gpu)


def recommended_model(engine: Engine) -> str:
    """The model a job gets when it names none: the best one this Worker runs in reasonable time."""
    if engine.device == 'cuda' and engine.gpu and engine.gpu.memory_mib >= 5000:
        return 'large-v3-turbo'
    return 'small'
