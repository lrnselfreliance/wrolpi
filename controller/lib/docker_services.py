"""
Docker container management for WROLPi Controller.

Used when running in Docker mode instead of systemd.
"""

import logging
import os

from controller.lib.config import is_docker_mode

logger = logging.getLogger(__name__)

# Import docker only if available (optional dependency)
try:
    import docker
    from docker.errors import NotFound, APIError

    DOCKER_AVAILABLE = True
except ImportError:
    DOCKER_AVAILABLE = False
    docker = None
    NotFound = Exception
    APIError = Exception

# Container name prefix (from docker-compose project)
CONTAINER_PREFIX = os.environ.get("COMPOSE_PROJECT_NAME", "wrolpi")

# Containers that should not have a "View" button (non-HTTP services)
NON_VIEWABLE_CONTAINERS = {"redis", "memcached", "samba", "rsyncd", "tiles", "mcp"}

# Containers that should use HTTPS
HTTPS_CONTAINERS = {"web"}

# What each docker-compose service is, for the Services list (systemd services have theirs in defaults.py).
# `via_web`: the container publishes no port of its own; the web container (Caddy) serves it over HTTPS on this
# container port (plain HTTP if `use_https` is False), so its View link uses the host port Docker publishes for that
# port of the web container.
DOCKER_SERVICES = {
    "api": {"description": "Python API (Sanic)"},
    "app": {"description": "React frontend", "via_web": 443},
    "archive": {"description": "Archiving (SingleFile and Readability)", "viewable": False},
    "controller": {"description": "Controller API (FastAPI)"},
    "help": {"description": "Help documentation", "via_web": 8086},
    # AI assistants connect to it at /mcp; no page to view.
    "mcp": {"description": "MCP server for AI assistants", "via_web": 8089, "use_https": False, "viewable": False},
    "rsyncd": {"description": "Library for secondary WROLPis (rsync)"},
    "samba": {"description": "Samba file sharing"},
    # Tiles for ATAK and iTAK, which ask for them; no page to view.
    "tiles": {"description": "Map tiles for ATAK and iTAK", "via_web": 8088, "use_https": False, "viewable": False},
    "vpn": {"description": "VPN and torrents (qBittorrent WebUI)", "via_web": 8091},
    "web": {"description": "HTTPS proxy (Caddy) for the app, maps, Zims, help, torrents and MCP", "via_web": 443},
    "zim": {"description": "Kiwix/Zim server", "via_web": 8085},
    # WROLPis send it jobs; no page to view.
    "worker": {"description": "Worker for heavy jobs (Whisper captions)", "viewable": False},
}
WEB_SERVICE = "web"


def _host_port(container, container_port: int = None):
    """The host port Docker publishes for `container_port` of `container` (any published port, if None)."""
    if container is None:
        return None
    ports = container.attrs.get("NetworkSettings", {}).get("Ports", {}) or {}
    for port, host_bindings in ports.items():
        if host_bindings and (container_port is None or port == f"{container_port}/tcp"):
            return int(host_bindings[0].get("HostPort", 0))
    return None


def _describe(name: str, container, web_container) -> dict:
    """A container's description, the port its View link uses, and how."""
    service = DOCKER_SERVICES.get(name, {})
    if "via_web" in service:
        port = _host_port(web_container, service["via_web"])
        use_https = service.get("use_https", True)
    else:
        port = _host_port(container)
        use_https = name.endswith("_https") or name in HTTPS_CONTAINERS
    return {
        "description": service.get("description", ""),
        "port": port,
        "viewable": service.get("viewable", name not in NON_VIEWABLE_CONTAINERS),
        "use_https": use_https,
    }


def can_manage_containers() -> bool:
    """Check if we can manage Docker containers."""
    if not is_docker_mode():
        return False
    if not DOCKER_AVAILABLE:
        return False
    if not os.path.exists("/var/run/docker.sock"):
        return False
    return True


def _get_client():
    """Get Docker client."""
    if not DOCKER_AVAILABLE:
        raise RuntimeError("Docker library not installed")
    return docker.from_env()


def _get_container_name(service_name: str) -> str:
    """Convert service name to container name."""
    # docker-compose names: {project}-{service}-{number}
    return f"{CONTAINER_PREFIX}-{service_name}-1"


def get_container_status(name: str) -> dict:
    """
    Get status of a Docker container.

    Args:
        name: Service name

    Returns:
        dict with status info
    """
    if not can_manage_containers():
        return {
            "name": name,
            "status": "unknown",
            "available": False,
            "reason": "Docker management not available",
        }

    try:
        client = _get_client()
        container_name = _get_container_name(name)
        container = client.containers.get(container_name)

        # Map Docker status to our status
        docker_status = container.status
        if docker_status == "running":
            status = "running"
        elif docker_status == "exited":
            status = "stopped"
        elif docker_status == "restarting":
            status = "restarting"
        else:
            status = docker_status

        web_container = container
        if name != WEB_SERVICE and "via_web" in DOCKER_SERVICES.get(name, {}):
            try:
                web_container = client.containers.get(_get_container_name(WEB_SERVICE))
            except NotFound:
                web_container = None

        return {
            "name": name,
            "container_name": container_name,
            "status": status,
            "docker_status": docker_status,
            "available": True,
            **_describe(name, container, web_container),
        }
    except NotFound:
        return {
            "name": name,
            "status": "not_found",
            "available": True,
        }
    except Exception as e:
        return {
            "name": name,
            "status": "error",
            "error": str(e),
            "available": False,
        }


def get_all_containers_status() -> list[dict]:
    """
    Get status of all WROLPi containers.

    Returns:
        list of container status dicts
    """
    if not can_manage_containers():
        return []

    try:
        client = _get_client()
        containers = client.containers.list(all=True)

        web_container = next((c for c in containers if c.name == _get_container_name(WEB_SERVICE)), None)
        results = []
        for container in containers:
            if container.name.startswith(CONTAINER_PREFIX):
                # Extract service name from container name
                parts = container.name.split("-")
                if len(parts) >= 2:
                    service_name = parts[1]
                else:
                    service_name = container.name

                results.append({
                    "name": service_name,
                    "container_name": container.name,
                    "status": "running" if container.status == "running" else "stopped",
                    "docker_status": container.status,
                    **_describe(service_name, container, web_container),
                })

        return results
    except Exception as e:
        return [{"error": str(e)}]


def start_container(name: str) -> dict:
    """Start a Docker container."""
    if not can_manage_containers():
        return {"success": False, "error": "Docker management not available"}

    logger.info("Starting container %s", name)
    try:
        client = _get_client()
        container_name = _get_container_name(name)
        container = client.containers.get(container_name)
        container.start()
        logger.info("Container %s started successfully", name)
        return {"success": True, "service": name, "action": "start"}
    except NotFound:
        logger.warning("Container not found: %s", name)
        return {"success": False, "error": f"Container not found: {name}"}
    except Exception as e:
        logger.warning("Failed to start container %s: %s", name, e)
        return {"success": False, "error": str(e)}


def stop_container(name: str) -> dict:
    """Stop a Docker container."""
    if not can_manage_containers():
        return {"success": False, "error": "Docker management not available"}

    logger.info("Stopping container %s", name)
    try:
        client = _get_client()
        container_name = _get_container_name(name)
        container = client.containers.get(container_name)
        container.stop(timeout=30)
        logger.info("Container %s stopped successfully", name)
        return {"success": True, "service": name, "action": "stop"}
    except NotFound:
        logger.warning("Container not found: %s", name)
        return {"success": False, "error": f"Container not found: {name}"}
    except Exception as e:
        logger.warning("Failed to stop container %s: %s", name, e)
        return {"success": False, "error": str(e)}


def restart_container(name: str) -> dict:
    """Restart a Docker container."""
    if not can_manage_containers():
        return {"success": False, "error": "Docker management not available"}

    logger.info("Restarting container %s", name)
    try:
        client = _get_client()
        container_name = _get_container_name(name)
        container = client.containers.get(container_name)
        container.restart(timeout=30)
        logger.info("Container %s restarted successfully", name)
        return {"success": True, "service": name, "action": "restart"}
    except NotFound:
        logger.warning("Container not found: %s", name)
        return {"success": False, "error": f"Container not found: {name}"}
    except Exception as e:
        logger.warning("Failed to restart container %s: %s", name, e)
        return {"success": False, "error": str(e)}


def get_container_logs(name: str, lines: int = 100) -> dict:
    """Get logs from a Docker container."""
    if not can_manage_containers():
        return {"error": "Docker management not available"}

    try:
        client = _get_client()
        container_name = _get_container_name(name)
        container = client.containers.get(container_name)
        logs = container.logs(tail=lines).decode("utf-8")
        return {
            "service": name,
            "lines": lines,
            "logs": logs,
        }
    except NotFound:
        return {"error": f"Container not found: {name}"}
    except Exception as e:
        return {"error": str(e)}
