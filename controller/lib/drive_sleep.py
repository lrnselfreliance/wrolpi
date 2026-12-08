"""Whether the media drive is asleep, for the navigation: an asleep drive takes seconds to answer WROLPi.

A hard drive that hd-idle (or its own firmware) has spun down answers nothing until it has spun up again, about
10 seconds; every API request that reads the media drive waits that long.  The Controller runs from the root
filesystem, so it can say so while the API waits.

Cheap enough to run every few seconds:

* I/O completed since the last poll means the drive is awake (`/proc/diskstats`; no command reaches the drive).
* Only once it has done no I/O for `IDLE_SECONDS` is it asked whether it sleeps, with `smartctl -n standby`, which
  never wakes it, at most every `CHECK_SECONDS`.
* An asleep drive with requests in flight is waking.

`smartctl -n standby` is believed only for a drive that has identified itself as spinning ("Rotation Rate: 5400
rpm"): USB flash drives answer it with "SLEEP" while wide awake, and cannot identify themselves.
"""
import logging
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

from controller.lib.config import get_media_directory, is_docker_mode

logger = logging.getLogger(__name__)

ACTIVE = 'active'
ASLEEP = 'asleep'
WAKING = 'waking'

# No I/O for this long before the drive is asked whether it sleeps.
IDLE_SECONDS = 60
# Ask it at most this often.
CHECK_SECONDS = 30
# Find the disk under the media directory again this often; it may be remounted.
DISK_SECONDS = 60
# A drive spinning up answers nothing until it is ready.
SMARTCTL_TIMEOUT = 5

DISKSTATS = Path('/proc/diskstats')
ROTATION_RATE = re.compile(r'^Rotation Rate:\s+\d+ rpm', re.MULTILINE)


def find_media_disk(media_directory: Path) -> Optional[str]:
    """The disk (e.g. `sdb`) holding the media directory, or None."""
    try:
        source = subprocess.run(['findmnt', '-nvo', 'SOURCE', '--target', str(media_directory)],
                                capture_output=True, text=True, timeout=5, check=True).stdout.strip()
        if not source.startswith('/dev/'):
            return None
        lines = subprocess.run(['lsblk', '-nrso', 'NAME,TYPE', source],
                               capture_output=True, text=True, timeout=5, check=True).stdout.splitlines()
    except (subprocess.SubprocessError, OSError):
        return None
    disks = [line.split()[0] for line in lines if line.split()[1:] == ['disk']]
    # A filesystem across several disks has no one drive to report.
    return disks[0] if len(disks) == 1 else None


def read_diskstats(disk: str) -> Optional[tuple[int, int]]:
    """(I/Os completed, I/Os in flight) of `disk`, or None if it is gone."""
    try:
        for line in DISKSTATS.read_text().splitlines():
            fields = line.split()
            if len(fields) > 11 and fields[2] == disk:
                # Reads completed, writes completed; in flight.
                return int(fields[3]) + int(fields[7]), int(fields[11])
    except OSError:
        pass
    return None


def standby_check(disk: str) -> Optional[str]:
    """Ask the drive whether it sleeps, without waking it.  Returns `smartctl`'s output, or None if it did not answer
    in time (it is spinning up)."""
    try:
        return subprocess.run(['smartctl', '-n', 'standby', '-i', f'/dev/{disk}'],
                              capture_output=True, text=True, timeout=SMARTCTL_TIMEOUT).stdout
    except subprocess.TimeoutExpired:
        return None
    except OSError:
        # No smartctl.
        return ''


class MediaDriveSleep:
    """Tracks the media drive across polls; `poll` is called by the status worker every few seconds."""

    def __init__(self):
        self.lock = threading.Lock()
        self.disk = None
        self.disk_found_at = None
        self.spinning = set()
        self.state = None
        self.ios = None
        self.last_io_at = None
        self.checked_at = None

    def _reset(self, disk: Optional[str], now: float):
        self.disk, self.disk_found_at = disk, now
        self.state = self.ios = self.checked_at = None
        self.last_io_at = now

    def poll(self, now: float = None) -> Optional[dict]:
        """{'device': 'sdb', 'state': 'active' | 'asleep' | 'waking'}, or None when unknown."""
        if is_docker_mode():
            return None
        now = time.monotonic() if now is None else now
        with self.lock:
            if self.disk_found_at is None or now - self.disk_found_at >= DISK_SECONDS:
                disk = find_media_disk(get_media_directory())
                if disk != self.disk:
                    self._reset(disk, now)
                self.disk_found_at = now
            if not self.disk:
                return None

            stats = read_diskstats(self.disk)
            if stats is None:
                self._reset(None, now)
                return None
            ios, in_flight = stats
            previous = self.state

            if self.ios is not None and ios != self.ios:
                # It did I/O: it is awake.
                self.state, self.last_io_at = ACTIVE, now
            elif in_flight and self.state in (ASLEEP, WAKING):
                # Requests are waiting on it while it spins up.  Not asked: it would not answer until it is ready.
                self.state = WAKING
            elif now - self.last_io_at >= IDLE_SECONDS and \
                    (self.checked_at is None or now - self.checked_at >= CHECK_SECONDS):
                # Idle long enough that it may have gone to sleep, or asleep (something may have woken it without
                # I/O).
                self.checked_at = now
                self.state = self._check(in_flight)
            elif self.state is None:
                self.state = ACTIVE
            self.ios = ios
            if self.state != previous and self.disk in self.spinning:
                logger.info('Media drive %s is %s', self.disk, self.state)
            return dict(device=self.disk, state=self.state) if self.disk in self.spinning else None

    def _check(self, in_flight: int) -> str:
        output = standby_check(self.disk)
        if output is None:
            return WAKING if in_flight else ACTIVE
        if ROTATION_RATE.search(output):
            self.spinning.add(self.disk)
        asleep = 'STANDBY' in output.upper() or 'SLEEP' in output.upper()
        return ASLEEP if asleep else ACTIVE


media_drive_sleep = MediaDriveSleep()
