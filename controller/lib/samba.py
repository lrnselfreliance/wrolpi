"""
Samba share management for WROLPi Controller.

Manages smb.conf generation, smbd/nmbd service control, and share CRUD.
Works in both native (systemd) and Docker modes.

The controller manages samba's lifecycle: samba is started when shares
are added and stopped when the last share is removed.
"""

import enum
import logging
import platform
import re
import subprocess
from pathlib import Path

from controller.lib.config import (
    get_config_value,
    get_media_directory,
    is_docker_mode,
    save_config,
    update_config,
)

logger = logging.getLogger(__name__)

# smbd runs as root, and smb.conf can tell it to run commands (`root preexec`).  A share's name, path and
# comment are each written to smb.conf as one value: none may hold a line break, which would start a
# directive of its own, or end with a backslash, which joins the next line to this one.
#
# Share name must be alphanumeric with hyphens, underscores, or spaces.
SHARE_NAME_RE = re.compile(r'\w[\w -]*')
# Sections that are not shares to smbd.  smbd compares a section name to these ignoring case and whitespace
# ("Glo bals" is the global section), and a share is compared the same way.
RESERVED_SHARE_NAMES = frozenset({'global', 'globals', 'homes', 'printers'})


def _one_line_error(value) -> str | None:
    """Why `value` cannot be one value of smb.conf, or None."""
    if not isinstance(value, str):
        return 'must be text'
    if any(not i.isprintable() for i in value):
        return 'must not contain line breaks or control characters'
    # smbd also continues a line that ends with a backslash and then spaces.
    if value.rstrip().endswith('\\'):
        return 'must not end with a backslash'
    return None


def _validate_share_name(name) -> str | None:
    """Returns error message or None."""
    if not isinstance(name, str) or not SHARE_NAME_RE.fullmatch(name):
        return 'Share name must be alphanumeric (hyphens/underscores/spaces allowed)'
    if ''.join(name.split()).lower() in RESERVED_SHARE_NAMES:
        return f'Share name is reserved: {name}'
    return None


def _validate_share_comment(comment) -> str | None:
    """Returns error message or None."""
    if error := _one_line_error(comment):
        return f'Share comment {error}'
    return None


def _is_in_media_directory(path: Path) -> bool:
    """True if `path` (already resolved) is the media directory, or inside it."""
    media_dir = get_media_directory().resolve()
    return path == media_dir or media_dir in path.parents


def _checked_share_path(path) -> str:
    """Returns the path to write to smb.conf for a share.  Raises ValueError if it may not be shared.

    The path is resolved once, and every check is made on the resolved path, which is the one returned: a
    link inside the media directory can lead outside it, or to a directory with a line break in its name.

    smbd replaces %-variables in a path, some with text the client sends (%U, the user name), so the
    directory smbd shares would not be the one checked here.  A path with a % is refused."""
    if error := _one_line_error(path):
        raise ValueError(f'Share path {error}')
    if not Path(path).is_absolute():
        raise ValueError(f'Share path must be under {get_media_directory()}')
    try:
        resolved = Path(path).resolve()
    except (ValueError, OSError) as e:
        raise ValueError(f'Invalid path: {path}') from e
    if not _is_in_media_directory(resolved):
        raise ValueError(f'Share path must be under {get_media_directory()}')
    if error := _one_line_error(str(resolved)):
        raise ValueError(f'Share path {error}')
    if '%' in str(resolved):
        raise ValueError('Share path must not contain %')
    return str(resolved)


def _checked_share(share) -> dict:
    """Returns the name, path, read_only and comment to write to smb.conf for a share of the config.  Raises
    ValueError if the share may not be written.

    The config is a file on the drive; a share in it is checked like one from a request.  The directory is
    not required to exist, its drive may not be mounted yet."""
    if not isinstance(share, dict):
        raise ValueError('share is not a mapping')
    if error := _validate_share_name(share.get('name')):
        raise ValueError(error)
    comment = share.get('comment') or ''
    if error := _validate_share_comment(comment):
        raise ValueError(error)
    return {
        'name': share['name'],
        'path': _checked_share_path(share.get('path')),
        'read_only': bool(share.get('read_only', True)),
        'comment': comment,
    }


class SambaStatus(enum.Enum):
    running = enum.auto()
    stopped = enum.auto()
    unavailable = enum.auto()
    unknown = enum.auto()


def _get_smb_conf_path() -> Path:
    """Get the smb.conf path for the current mode."""
    if is_docker_mode():
        return get_media_directory() / "config" / "smb.conf"
    return Path("/etc/samba/smb.conf")


def get_samba_status() -> SambaStatus:
    """Get Samba service status."""
    if is_docker_mode():
        from controller.lib.docker_services import can_manage_containers, get_container_status
        if not can_manage_containers():
            return SambaStatus.unavailable
        status = get_container_status("samba")
        container_status = status.get("status")
        if container_status == "running":
            return SambaStatus.running
        elif container_status in ("stopped", "not_found"):
            return SambaStatus.stopped
        return SambaStatus.unknown

    try:
        result = subprocess.run(
            ["systemctl", "is-active", "smbd"],
            capture_output=True, text=True, timeout=5,
        )
        active = result.stdout.strip()
        if active == "active":
            return SambaStatus.running
        elif active in ("inactive", "dead"):
            return SambaStatus.stopped
        return SambaStatus.unknown
    except FileNotFoundError:
        return SambaStatus.unavailable
    except (subprocess.TimeoutExpired, subprocess.SubprocessError):
        return SambaStatus.unknown


def get_samba_status_dict() -> dict:
    """Get Samba status as dict for API responses."""
    status = get_samba_status()
    shares = get_config_value("samba.shares", [])

    reason = None
    if status == SambaStatus.unavailable:
        reason = "Samba not available (Docker mode or not installed)"
    elif status == SambaStatus.unknown:
        reason = "Could not determine Samba status"

    return {
        "enabled": status == SambaStatus.running,
        "available": status != SambaStatus.unavailable,
        "reason": reason,
        "shares": shares,
    }


def _generate_smb_conf() -> str:
    """Generate smb.conf content from config."""
    shares = get_config_value("samba.shares", [])

    hostname = platform.node() or "WROLPi"

    lines = [
        "[global]",
        "   workgroup = WORKGROUP",
        f"   server string = {hostname}",
        "   security = user",
        "   map to guest = Bad User",
        "   guest account = nobody",
        "   log file = /var/log/samba/log.%m",
        "   max log size = 1000",
        "   logging = file",
        "   server role = standalone server",
        "",
    ]

    for share in shares:
        try:
            share = _checked_share(share)
        except ValueError as e:
            logger.warning("Leaving an invalid Samba share out of smb.conf: %s", e)
            continue
        name = share["name"]
        path = share["path"]
        read_only = "yes" if share["read_only"] else "no"
        comment = share["comment"]

        lines.extend([
            f"[{name}]",
            f"   comment = {comment}",
            f"   path = {path}",
            "   browseable = yes",
            f"   read only = {read_only}",
            "   guest ok = yes",
            "   create mask = 0644",
            "   directory mask = 0755",
            "",
        ])

    return "\n".join(lines)


def _start_samba():
    """Start samba services."""
    if is_docker_mode():
        from controller.lib.docker_services import can_manage_containers, start_container
        if can_manage_containers():
            start_container("samba")
    else:
        for service in ("smbd", "nmbd"):
            try:
                subprocess.run(["systemctl", "start", service],
                               capture_output=True, text=True, timeout=10)
            except (subprocess.SubprocessError, FileNotFoundError):
                pass


def _stop_samba():
    """Stop samba services."""
    if is_docker_mode():
        from controller.lib.docker_services import can_manage_containers, stop_container
        if can_manage_containers():
            stop_container("samba")
    else:
        for service in ("smbd", "nmbd"):
            try:
                subprocess.run(["systemctl", "stop", service],
                               capture_output=True, text=True, timeout=10)
            except (subprocess.SubprocessError, FileNotFoundError):
                pass


def _reload_samba():
    """Reload Samba config. Native uses smbcontrol, Docker restarts the container."""
    if is_docker_mode():
        from controller.lib.docker_services import can_manage_containers, restart_container
        if can_manage_containers():
            restart_container("samba")
    else:
        if get_samba_status() == SambaStatus.running:
            subprocess.run(
                ["smbcontrol", "all", "reload-config"],
                capture_output=True, text=True, timeout=10,
            )


def _write_smb_conf() -> dict:
    """Write smb.conf and reload Samba config if running."""
    try:
        content = _generate_smb_conf()
        conf_path = _get_smb_conf_path()
        conf_path.parent.mkdir(parents=True, exist_ok=True)
        conf_path.write_text(content)
        return {"success": True}
    except PermissionError:
        return {"success": False, "error": "Permission denied writing smb.conf"}
    except (subprocess.SubprocessError, OSError) as e:
        return {"success": False, "error": str(e)}


def add_share(name: str, path: str, read_only: bool = True, comment: str = "") -> dict:
    """Add a Samba share."""
    if name_error := _validate_share_name(name):
        return {"success": False, "error": name_error}

    if comment_error := _validate_share_comment(comment):
        return {"success": False, "error": comment_error}

    try:
        share_path = _checked_share_path(path)
    except ValueError as e:
        return {"success": False, "error": str(e)}
    if not Path(share_path).is_dir():
        return {"success": False, "error": f"Path does not exist: {path}"}

    shares = get_config_value("samba.shares", [])

    # Check for duplicate name.
    for s in shares:
        if s["name"].lower() == name.lower():
            return {"success": False, "error": f"Share '{name}' already exists"}

    new_share = {"name": name, "path": share_path, "read_only": read_only, "comment": comment}
    shares.append(new_share)
    update_config("samba.shares", shares)
    save_config()

    _write_smb_conf()

    # Start samba if it isn't running.
    if get_samba_status() != SambaStatus.running:
        _start_samba()
    else:
        _reload_samba()

    return {"success": True, "share": new_share}


def remove_share(name: str) -> dict:
    """Remove a Samba share by name."""
    shares = get_config_value("samba.shares", [])
    new_shares = [s for s in shares if s["name"].lower() != name.lower()]

    if len(new_shares) == len(shares):
        return {"success": False, "error": f"Share '{name}' not found"}

    update_config("samba.shares", new_shares)
    save_config()
    _write_smb_conf()

    if not new_shares:
        # Last share removed, stop samba.
        _stop_samba()
    else:
        _reload_samba()

    return {"success": True}


def apply_samba_from_config():
    """Apply Samba config on startup. Called from lifespan.

    Writes smb.conf and manages samba lifecycle based on configured shares.
    """
    shares = get_config_value("samba.shares", [])

    # Always write a valid smb.conf so samba doesn't crash if started manually.
    result = _write_smb_conf()
    if not result["success"]:
        logger.warning("Failed to write Samba config: %s", result.get("error"))
        return

    if shares:
        logger.info("Applied Samba config with %d shares, starting samba", len(shares))
        if get_samba_status() != SambaStatus.running:
            _start_samba()
    else:
        logger.info("No Samba shares configured, stopping samba")
        if get_samba_status() == SambaStatus.running:
            _stop_samba()
