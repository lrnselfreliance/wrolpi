"""Tests for controller.lib.drive_sleep: whether the media drive is asleep."""
from unittest import mock

import pytest

from controller.lib import drive_sleep
from controller.lib.drive_sleep import ACTIVE, ASLEEP, WAKING, IDLE_SECONDS, CHECK_SECONDS, MediaDriveSleep

AWAKE_HDD = 'Device Model:     WDC WD100EMAZ\nRotation Rate:    5400 rpm\nPower mode is:    ACTIVE or IDLE\n'
ASLEEP_HDD = 'Device is in STANDBY mode, exit(2)\n'
# A USB flash drive says it sleeps while it answers reads at once, and cannot identify itself.
FLASH = 'Device is in SLEEP mode, exit(2)\n'


class Drive:
    """A fake media drive: its I/O counters, in-flight requests, and smartctl's answers."""

    def __init__(self, standby_answers):
        self.ios = 100
        self.in_flight = 0
        self.standby_answers = list(standby_answers)
        self.checks = 0

    def standby_check(self, disk):
        assert disk == 'sdb'
        self.checks += 1
        return self.standby_answers.pop(0) if len(self.standby_answers) > 1 else self.standby_answers[0]


@pytest.fixture
def drive():
    def make(*standby_answers):
        drive_ = Drive(standby_answers or [AWAKE_HDD])
        patches = [
            mock.patch.object(drive_sleep, 'is_docker_mode', return_value=False),
            mock.patch.object(drive_sleep, 'find_media_disk', return_value='sdb'),
            mock.patch.object(drive_sleep, 'read_diskstats', side_effect=lambda disk: (drive_.ios, drive_.in_flight)),
            mock.patch.object(drive_sleep, 'standby_check', side_effect=drive_.standby_check),
        ]
        for patch in patches:
            patch.start()
        made.append(patches)
        return drive_

    made = []
    yield make
    for patches in made:
        for patch in patches:
            patch.stop()


def _idle_until_checked(sleep: MediaDriveSleep, start: float) -> float:
    """Poll without I/O until the drive was asked; returns the time."""
    now = start
    sleep.poll(now)
    now += IDLE_SECONDS
    return now


def test_spun_down_drive_is_reported(drive):
    """A hard drive that went to sleep is reported once it has been idle long enough to ask."""
    drive_ = drive(AWAKE_HDD, ASLEEP_HDD)
    sleep = MediaDriveSleep()
    # Unknown until the drive has said it spins (it was awake for the first check).
    assert sleep.poll(0) is None
    assert sleep.poll(IDLE_SECONDS) == dict(device='sdb', state=ACTIVE)
    assert sleep.poll(IDLE_SECONDS + CHECK_SECONDS) == dict(device='sdb', state=ASLEEP)
    assert drive_.checks == 2


def test_waking_then_awake(drive):
    """A request waits on an asleep drive while it spins up; once the request finished, it is awake."""
    drive_ = drive(AWAKE_HDD, ASLEEP_HDD)
    sleep = MediaDriveSleep()
    sleep.poll(0)
    sleep.poll(IDLE_SECONDS)
    assert sleep.poll(IDLE_SECONDS + CHECK_SECONDS)['state'] == ASLEEP
    checks = drive_.checks

    drive_.in_flight = 1
    assert sleep.poll(IDLE_SECONDS + CHECK_SECONDS + 1)['state'] == WAKING
    # Not asked while it spins up: it would not answer until it is ready.
    assert sleep.poll(IDLE_SECONDS + 2 * CHECK_SECONDS + 1)['state'] == WAKING
    assert drive_.checks == checks

    drive_.in_flight, drive_.ios = 0, drive_.ios + 1
    assert sleep.poll(IDLE_SECONDS + 2 * CHECK_SECONDS + 5)['state'] == ACTIVE


def test_busy_drive_is_not_asked(drive):
    """Every poll of a drive doing I/O costs only /proc/diskstats."""
    drive_ = drive(AWAKE_HDD)
    sleep = MediaDriveSleep()
    for now in range(0, IDLE_SECONDS * 10, 5):
        drive_.ios += 1
        sleep.poll(now)
    assert drive_.checks == 0


def test_idle_drive_is_asked_at_most_every_check_seconds(drive):
    drive_ = drive(AWAKE_HDD)
    sleep = MediaDriveSleep()
    for now in range(0, IDLE_SECONDS + CHECK_SECONDS * 4, 5):
        sleep.poll(now)
    assert drive_.checks == 4


def test_asleep_drive_woken_without_io(drive):
    """Something may wake the drive without I/O (its firmware, hdparm); it is asked again while it seems asleep."""
    drive(AWAKE_HDD, ASLEEP_HDD, AWAKE_HDD)
    sleep = MediaDriveSleep()
    sleep.poll(0)
    sleep.poll(IDLE_SECONDS)
    assert sleep.poll(IDLE_SECONDS + CHECK_SECONDS)['state'] == ASLEEP
    assert sleep.poll(IDLE_SECONDS + 2 * CHECK_SECONDS)['state'] == ACTIVE


def test_flash_drive_is_never_reported(drive):
    """A USB flash drive answers the standby check with SLEEP while awake; it never identified itself as spinning."""
    drive(FLASH)
    sleep = MediaDriveSleep()
    for now in range(0, IDLE_SECONDS + CHECK_SECONDS * 4, 5):
        assert sleep.poll(now) is None


def test_slow_answer_while_requests_wait_is_waking(drive):
    """A drive that does not answer in time is spinning up."""
    drive_ = drive(AWAKE_HDD, None)
    sleep = MediaDriveSleep()
    sleep.poll(0)
    sleep.poll(IDLE_SECONDS)
    drive_.in_flight = 1
    assert sleep.poll(IDLE_SECONDS + CHECK_SECONDS)['state'] == WAKING


def test_docker_reports_nothing(drive):
    drive(AWAKE_HDD)
    with mock.patch.object(drive_sleep, 'is_docker_mode', return_value=True):
        assert MediaDriveSleep().poll(IDLE_SECONDS * 2) is None


def test_no_media_disk(drive):
    drive(AWAKE_HDD)
    with mock.patch.object(drive_sleep, 'find_media_disk', return_value=None):
        assert MediaDriveSleep().poll(IDLE_SECONDS * 2) is None


@pytest.mark.parametrize('lsblk,expected', [
    ('sdb1 part\nsdb disk\n', 'sdb'),
    ('vg-media lvm\nsdb1 part\nsdb disk\n', 'sdb'),
    # A filesystem across two disks has no one drive to report.
    ('md0 raid1\nsdb1 part\nsdb disk\nsdc1 part\nsdc disk\n', None),
])
def test_find_media_disk(lsblk, expected, tmp_path):
    def run(args, **kwargs):
        stdout = '/dev/sdb1\n' if args[0] == 'findmnt' else lsblk
        return mock.Mock(stdout=stdout)

    with mock.patch.object(drive_sleep.subprocess, 'run', side_effect=run):
        assert drive_sleep.find_media_disk(tmp_path) == expected


def test_find_media_disk_not_a_device(tmp_path):
    with mock.patch.object(drive_sleep.subprocess, 'run', return_value=mock.Mock(stdout='overlay\n')):
        assert drive_sleep.find_media_disk(tmp_path) is None


def test_read_diskstats(tmp_path):
    stats = tmp_path / 'diskstats'
    stats.write_text(
        '   8      16 sdb 2545493 517048 275986250 6545835 1150578 1748328 238567016 1994904 2 5418340 8540740 0 0 0 0\n'
        '   8      17 sdb1 2545000 517048 275986250 6545835 1150000 1748328 238567016 1994904 0 5418340 8540740 0 0 0 0\n')
    with mock.patch.object(drive_sleep, 'DISKSTATS', stats):
        assert drive_sleep.read_diskstats('sdb') == (2545493 + 1150578, 2)
        assert drive_sleep.read_diskstats('sdc') is None


def test_changes_are_logged(drive, caplog):
    """So a slow or missed change on a real drive can be explained from the Controller's log."""
    drive_ = drive(AWAKE_HDD, ASLEEP_HDD)
    sleep = MediaDriveSleep()
    with caplog.at_level('INFO', logger='controller.lib.drive_sleep'):
        for now in (0, IDLE_SECONDS, IDLE_SECONDS + CHECK_SECONDS, IDLE_SECONDS + CHECK_SECONDS + 5):
            sleep.poll(now)
        drive_.ios += 1
        sleep.poll(IDLE_SECONDS + CHECK_SECONDS + 10)
    assert [r.getMessage() for r in caplog.records] == ['Media drive sdb is asleep', 'Media drive sdb is active']
