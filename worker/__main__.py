"""Run the Worker: `python -m worker` (see `worker.service`)."""
import argparse
import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import Optional

import yaml

from worker.service import Worker, create_app

logger = logging.getLogger(__name__)


def is_enabled(controller_config: Optional[Path]) -> bool:
    """True when the Controller's config says the Worker was turned on (see controller/lib/worker.py).

    With no config to read (the Worker is run by hand, not by WROLPi's docker-compose.yml) it is always on.  A
    config that does not exist yet is a Worker that was never turned on.

    @raise OSError, yaml.YAMLError: the config exists and cannot be read; the Worker may well have been turned on."""
    if not controller_config:
        return True
    try:
        config = yaml.safe_load(controller_config.read_text())
    except FileNotFoundError:
        return False
    worker = config.get('worker') if isinstance(config, dict) else None
    return isinstance(worker, dict) and worker.get('enabled') is True


def main():
    parser = argparse.ArgumentParser(description='WROLPi Worker: runs heavy jobs for one or more WROLPi')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8080)
    parser.add_argument('--models', type=Path, default=Path(os.environ.get('WORKER_MODELS', '/models')),
                        help='Where downloaded models are kept (default /models, or WORKER_MODELS)')
    parser.add_argument('--controller-config', type=Path,
                        default=os.environ.get('WORKER_CONTROLLER_CONFIG') or None,
                        help='controller.yaml; the Worker exits unless it is enabled there '
                             '(default WORKER_CONTROLLER_CONFIG, or always run)')
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    try:
        enabled = is_enabled(args.controller_config)
    except (OSError, yaml.YAMLError) as e:
        # Not "off": the Controller may have turned the Worker on in a file this user cannot read.
        logger.error(f'Cannot read {args.controller_config}, so cannot tell if the Worker is turned on: {e}')
        sys.exit(1)
    if not enabled:
        logger.info('The Worker is off.  Start it in the Services list of the Controller page.')
        sys.exit(0)
    with tempfile.TemporaryDirectory(prefix='wrolpi-worker-') as work_directory:
        app = create_app(Worker(args.models, Path(work_directory)))
        app.run(host=args.host, port=args.port, single_process=True, access_log=False, motd=False)


if __name__ == '__main__':
    main()
