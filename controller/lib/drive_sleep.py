"""Whether the media drive is asleep, for the navigation: an asleep drive takes seconds to answer WROLPi.

A hard drive that hd-idle (or its own firmware) has spun down answers nothing until it has spun up again, about
10 seconds; every API request that reads the media drive waits that long.  The Controller runs from the root
filesystem, so it can say so while the API waits.

* I/O completed since the last look means the drive is awake (`/proc/diskstats`; no command reaches the drive).
* The drive is asked whether it sleeps with `smartctl -n standby`, which never wakes it: once it has done no I/O for
  `IDLE_SECONDS`, at most every `CHECK_SECONDS`; and on every poll while it seems asleep (an asleep drive answers in
  milliseconds).
* A drive spinning up answers nothing until it is ready, so an asleep drive that has not answered for
  `SLOW_ANSWER_SECONDS` is waking.  (The kernel's in-flight count is no help: behind a USB bridge it stays 0 while the
  drive spins up.)

The status worker `poll`s, and may ask the drive; `/api/stats` `peek`s, never waiting on the drive (it asks an
asleep drive in the background).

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

# No I/O for this long before an awake drive is asked whether it sleeps.
IDLE_SECONDS = 60
# Ask an awake drive at most this often.
CHECK_SECONDS = 30
# An asleep drive answers in milliseconds; one that has not answered in this long is spinning up.
SLOW_ANSWER_SECONDS = 1
# Find the disk under the media directory again this often; it may be remounted.
DISK_SECONDS = 60
# Give up on an answer after this long.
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


def read_diskstats(disk: str) -> Optional[int]:
    """I/Os `disk` has completed, or None if it is gone."""
    try:
        for line in DISKSTATS.read_text().splitlines():
            fields = line.split()
            if len(fields) > 7 and fields[2] == disk:
                # Reads completed, writes completed.
                return int(fields[3]) + int(fields[7])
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
    """Tracks the media drive.  `poll` (the status worker, every few seconds) may ask the drive; `peek` (each
    `/api/stats` request) never waits on it.  The lock guards the state only, never a question to the drive."""

    def __init__(self):
        self.lock = threading.Lock()
        self.disk = None
        self.disk_found_at = None
        self.spinning = set()
        self.state = None
        self.ios = None
        self.last_io_at = None
        self.checked_at = None
        # When the question being asked now was asked, or None.
        self.asking_since = None
        # The question `peek` asked in the background, last.
        self.asker = None

    def _reset(self, disk: Optional[str], now: float):
        self.disk, self.disk_found_at = disk, now
        self.state = self.ios = self.checked_at = self.asking_since = None
        self.last_io_at = now

    def _set(self, state: str):
        if state != self.state and self.disk in self.spinning:
            logger.info('Media drive %s is %s', self.disk, state)
        self.state = state

    def _observe(self, now: float) -> bool:
        """Read the drive's I/O counters (with the lock held).  False when there is no drive to report."""
        if self.disk_found_at is None or now - self.disk_found_at >= DISK_SECONDS:
            disk = find_media_disk(get_media_directory())
            if disk != self.disk:
                self._reset(disk, now)
            self.disk_found_at = now
        if not self.disk:
            return False
        ios = read_diskstats(self.disk)
        if ios is None:
            self._reset(None, now)
            return False
        if self.ios is not None and ios != self.ios:
            # It did I/O: it is awake.
            self._set(ACTIVE)
            self.last_io_at = now
        elif self.state is None:
            self._set(ACTIVE)
        self.ios = ios
        return True

    def _result(self, now: float) -> Optional[dict]:
        if self.disk not in self.spinning:
            return None
        state = self.state
        if state in (ASLEEP, WAKING) and self.asking_since is not None \
                and now - self.asking_since >= SLOW_ANSWER_SECONDS:
            state = WAKING
        return dict(device=self.disk, state=state)

    def peek(self, now: float = None) -> Optional[dict]:
        """{'device': 'sdb', 'state': 'active' | 'asleep' | 'waking'}, or None when unknown.  Never waits on the
        drive.

        An asleep drive is asked again in the background: the status worker polls every few seconds, and may not ask
        during a spin-up that short, but the navigation asks for the status every few seconds while anyone looks."""
        if is_docker_mode():
            return None
        now = time.monotonic() if now is None else now
        with self.lock:
            if not self._observe(now):
                return None
            result = self._result(now)
            ask = self.disk in self.spinning and self.state in (ASLEEP, WAKING) and self.asking_since is None
        if ask:
            self.asker = threading.Thread(target=self.poll, args=(now,), name='media-drive-sleep', daemon=True)
            self.asker.start()
        return result

    def poll(self, now: float = None) -> Optional[dict]:
        """Like `peek`, but asks the drive whether it sleeps when that is due."""
        if is_docker_mode():
            return None
        now = time.monotonic() if now is None else now
        with self.lock:
            if not self._observe(now):
                return None
            idle = now - self.last_io_at >= IDLE_SECONDS
            due = self.asking_since is None and (
                self.state in (ASLEEP, WAKING)
                or (idle and (self.checked_at is None or now - self.checked_at >= CHECK_SECONDS)))
            if not due:
                return self._result(now)
            self.asking_since = self.checked_at = now
            disk, last_io_at = self.disk, self.last_io_at

        # Not under the lock: a drive spinning up does not answer for seconds, and `peek` must not wait for it.
        output = standby_check(disk)

        with self.lock:
            self.asking_since = None
            if disk == self.disk and output is not None:
                if ROTATION_RATE.search(output):
                    self.spinning.add(disk)
                asleep = 'STANDBY' in output.upper() or 'SLEEP' in output.upper()
                # I/O while it was asked means it is awake, whatever it answered.
                if self.last_io_at == last_io_at:
                    self._set(ASLEEP if asleep else ACTIVE)
            elif disk == self.disk and self.state in (ASLEEP, WAKING):
                # No answer in time: it is spinning up.
                self._set(WAKING)
            return self._result(now)


media_drive_sleep = MediaDriveSleep()
