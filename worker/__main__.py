"""Run the Worker: `python -m worker` (see `worker.service`)."""
import argparse
import logging
import os
import tempfile
from pathlib import Path

from worker.service import Worker, create_app


def main():
    parser = argparse.ArgumentParser(description='WROLPi Worker: runs heavy jobs for one or more WROLPi')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8080)
    parser.add_argument('--models', type=Path, default=Path(os.environ.get('WORKER_MODELS', '/models')),
                        help='Where downloaded models are kept (default /models, or WORKER_MODELS)')
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    with tempfile.TemporaryDirectory(prefix='wrolpi-worker-') as work_directory:
        app = create_app(Worker(args.models, Path(work_directory)))
        app.run(host=args.host, port=args.port, single_process=True, access_log=False, motd=False)


if __name__ == '__main__':
    main()
