"""Tests for controller.lib.drive_sleep: whether the media drive is asleep."""
import threading
from unittest import mock

import pytest

from controller.lib import drive_sleep
from controller.lib.drive_sleep import ACTIVE, ASLEEP, WAKING, IDLE_SECONDS, CHECK_SECONDS, SLOW_ANSWER_SECONDS, \
    MediaDriveSleep

AWAKE_HDD = 'Device Model:     WDC WD100EMAZ\nRotation Rate:    5400 rpm\nPower mode is:    ACTIVE or IDLE\n'
ASLEEP_HDD = 'Device is in STANDBY mode, exit(2)\n'
# A USB flash drive says it sleeps while it answers reads at once, and cannot identify itself.
FLASH = 'Device is in SLEEP mode, exit(2)\n'


class Drive:
    """A fake media drive: its I/O counter, and smartctl's answers (the last is repeated).  An answer may be a
    function, called when the drive is asked."""

    def __init__(self, standby_answers):
        self.ios = 100
        self.standby_answers = list(standby_answers)
        self.checks = 0

    def standby_check(self, disk):
        assert disk == 'sdb'
        self.checks += 1
        answer = self.standby_answers.pop(0) if len(self.standby_answers) > 1 else self.standby_answers[0]
        return answer() if callable(answer) else answer


@pytest.fixture
def drive():
    made = []

    def make(*standby_answers):
        drive_ = Drive(standby_answers or [AWAKE_HDD])
        patches = [
            mock.patch.object(drive_sleep, 'is_docker_mode', return_value=False),
            mock.patch.object(drive_sleep, 'find_media_disk', return_value='sdb'),
            mock.patch.object(drive_sleep, 'read_diskstats', side_effect=lambda disk: drive_.ios),
            mock.patch.object(drive_sleep, 'standby_check', side_effect=drive_.standby_check),
        ]
        for patch in patches:
            patch.start()
        made.append(patches)
        return drive_

    yield make
    for patches in made:
        for patch in patches:
            patch.stop()


def _asleep(sleep: MediaDriveSleep) -> float:
    """Poll a drive (answering AWAKE_HDD, then ASLEEP_HDD) until it is known asleep; returns the time."""
    assert sleep.poll(0) is None
    assert sleep.poll(IDLE_SECONDS)['state'] == ACTIVE
    now = IDLE_SECONDS + CHECK_SECONDS
    assert sleep.poll(now)['state'] == ASLEEP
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


def test_waking_while_it_does_not_answer(drive):
    """A drive spinning up answers nothing until it is ready.  `peek` (each /api/stats request) says it is waking
    meanwhile, and does not wait for the answer."""
    asked, answer = threading.Event(), threading.Event()

    def spinning_up():
        asked.set()
        answer.wait(5)
        return AWAKE_HDD

    drive(AWAKE_HDD, ASLEEP_HDD, spinning_up)
    sleep = MediaDriveSleep()
    now = _asleep(sleep)

    asking = threading.Thread(target=sleep.poll, args=(now + 5,))
    asking.start()
    try:
        assert asked.wait(5)
        # An asleep drive answers in milliseconds.
        assert sleep.peek(now + 5 + SLOW_ANSWER_SECONDS / 2)['state'] == ASLEEP
        assert sleep.peek(now + 5 + SLOW_ANSWER_SECONDS)['state'] == WAKING
        assert sleep.peek(now + 12)['state'] == WAKING
    finally:
        answer.set()
        asking.join(5)
    assert not asking.is_alive()
    assert sleep.peek(now + 15)['state'] == ACTIVE


def test_io_while_waking_means_awake(drive):
    """The request that woke the drive finished before the drive answered."""
    asked, answer = threading.Event(), threading.Event()

    def spinning_up():
        asked.set()
        answer.wait(5)
        # The answer is stale: the drive did I/O since it was asked.
        return ASLEEP_HDD

    drive_ = drive(AWAKE_HDD, ASLEEP_HDD, spinning_up)
    sleep = MediaDriveSleep()
    now = _asleep(sleep)
    asking = threading.Thread(target=sleep.poll, args=(now + 5,))
    asking.start()
    try:
        assert asked.wait(5)
        drive_.ios += 1
        assert sleep.peek(now + 10)['state'] == ACTIVE
    finally:
        answer.set()
        asking.join(5)
    assert sleep.peek(now + 11)['state'] == ACTIVE


def test_no_answer_in_time_is_waking(drive):
    drive_ = drive(AWAKE_HDD, ASLEEP_HDD, None)
    sleep = MediaDriveSleep()
    now = _asleep(sleep)
    assert sleep.poll(now + 5)['state'] == WAKING
    drive_.ios += 1
    assert sleep.peek(now + 10)['state'] == ACTIVE


def test_asleep_drive_is_asked_every_poll(drive):
    """An asleep drive answers in milliseconds; asking it each poll is how waking is noticed."""
    drive_ = drive(AWAKE_HDD, ASLEEP_HDD)
    sleep = MediaDriveSleep()
    now = _asleep(sleep)
    checks = drive_.checks
    for i in range(1, 4):
        sleep.poll(now + i * 5)
    assert drive_.checks == checks + 3


def test_peek_asks_only_an_asleep_drive_in_the_background(drive):
    """Each /api/stats request asks an asleep drive (milliseconds), without waiting: the status worker may not ask
    during a spin-up of a few seconds."""
    asked, answer = threading.Event(), threading.Event()

    def spinning_up():
        asked.set()
        answer.wait(5)
        return AWAKE_HDD

    drive_ = drive(AWAKE_HDD, ASLEEP_HDD, spinning_up)
    sleep = MediaDriveSleep()
    now = _asleep(sleep)
    try:
        # Returns at once; the question is asked in the background.
        assert sleep.peek(now + 3)['state'] == ASLEEP
        assert asked.wait(5)
        assert sleep.peek(now + 3 + SLOW_ANSWER_SECONDS)['state'] == WAKING
        # Not asked again while it is being asked.
        checks = drive_.checks
        sleep.peek(now + 6)
        assert drive_.checks == checks
    finally:
        answer.set()
        sleep.asker.join(5)
    assert sleep.peek(now + 9)['state'] == ACTIVE
    # An awake drive is not asked by peek.
    checks = drive_.checks
    for i in range(1, 10):
        sleep.peek(now + 9 + i * IDLE_SECONDS)
    assert drive_.checks == checks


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
    """Something may wake the drive without I/O (its firmware, hdparm)."""
    drive(AWAKE_HDD, ASLEEP_HDD, AWAKE_HDD)
    sleep = MediaDriveSleep()
    now = _asleep(sleep)
    assert sleep.poll(now + 5)['state'] == ACTIVE


def test_flash_drive_is_never_reported(drive):
    """A USB flash drive answers the standby check with SLEEP while awake; it never identified itself as spinning."""
    drive(FLASH)
    sleep = MediaDriveSleep()
    for now in range(0, IDLE_SECONDS + CHECK_SECONDS * 4, 5):
        assert sleep.poll(now) is None
        assert sleep.peek(now) is None


def test_docker_reports_nothing(drive):
    drive(AWAKE_HDD)
    with mock.patch.object(drive_sleep, 'is_docker_mode', return_value=True):
        assert MediaDriveSleep().poll(IDLE_SECONDS * 2) is None
        assert MediaDriveSleep().peek(IDLE_SECONDS * 2) is None


def test_no_media_disk(drive):
    drive(AWAKE_HDD)
    with mock.patch.object(drive_sleep, 'find_media_disk', return_value=None):
        assert MediaDriveSleep().poll(IDLE_SECONDS * 2) is None


def test_changes_are_logged(drive, caplog):
    """So a slow or missed change on a real drive can be explained from the Controller's log."""
    drive_ = drive(AWAKE_HDD, ASLEEP_HDD)
    sleep = MediaDriveSleep()
    with caplog.at_level('INFO', logger='controller.lib.drive_sleep'):
        now = _asleep(sleep)
        drive_.ios += 1
        sleep.poll(now + 5)
    assert [r.getMessage() for r in caplog.records] == ['Media drive sdb is asleep', 'Media drive sdb is active']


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
        '   8      16 sdb 2545493 517048 275986250 6545835 1150578 1748328 238567016 1994904 0 5418340 8540740 0 0 0 0\n'
        '   8      17 sdb1 2545000 517048 275986250 6545835 1150000 1748328 238567016 1994904 0 5418340 8540740 0 0 0 0\n')
    with mock.patch.object(drive_sleep, 'DISKSTATS', stats):
        assert drive_sleep.read_diskstats('sdb') == 2545493 + 1150578
        assert drive_sleep.read_diskstats('sdc') is None
