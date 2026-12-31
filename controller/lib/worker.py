"""
The Worker container (worker/), which runs heavy jobs such as Whisper for one or more WROLPi.

The Worker is off until its maintainer starts it in the Services list.  `worker.enabled` in controller.yaml is the
only record of that: starting or stopping the container sets it, and the container reads it when it starts and
exits when it is not true.  So `docker compose up` cannot turn the Worker on, and a Worker that was turned on is
started again with the Controller.

Docker only: a WROLPi on a Raspberry Pi or Debian has no Worker.
"""

import logging

from controller.lib.config import get_config_value, is_docker_mode, save_config, update_config
from controller.lib.docker_services import can_manage_containers, get_container_status, start_container

logger = logging.getLogger(__name__)

WORKER_SERVICE = "worker"


def is_worker_enabled() -> bool:
    return get_config_value("worker.enabled", False) is True


def set_worker_enabled(enabled: bool) -> None:
    """Record that the Worker was turned on or off.  Raises RuntimeError when the config cannot be saved."""
    update_config("worker.enabled", enabled)
    save_config()


def apply_worker_from_config() -> None:
    """Start the Worker when it was turned on.  Called from lifespan.

    Never stops it: a Worker that is off has already exited on its own."""
    if not is_docker_mode() or not can_manage_containers() or not is_worker_enabled():
        return
    if get_container_status(WORKER_SERVICE).get("status") != "running":
        logger.info("The Worker is enabled, starting it")
        start_container(WORKER_SERVICE)
