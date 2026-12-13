"""
Tests of how WROLPi installs and configures hd-idle, which spins down idle hard drives.
"""
import shlex
import shutil
import subprocess

import pytest

from wrolpi.vars import PROJECT_DIR

CONFIG = PROJECT_DIR / 'etc/raspberrypios/hd-idle'
START = PROJECT_DIR / 'wrolpi/scripts/hd_idle_start.sh'


def _source_config() -> dict:
    result = subprocess.run(['/bin/bash', '-c', f'set -e; source "{CONFIG}"; echo "$START_HD_IDLE"; echo "$HD_IDLE_OPTS"'],
                            capture_output=True, text=True, check=True)
    start, opts = result.stdout.splitlines()
    return dict(start=start, opts=shlex.split(opts))


def test_config():
    """Every sd* disk is stopped with ATA STANDBY: the default SCSI stop leaves USB drives in SLEEP, which the
    Controller's SMART check wakes without hd-idle noticing, so they never stop again."""
    config = _source_config()
    # hd-idle exits at once when START_HD_IDLE is false, the package's default.
    assert config['start'] == 'true'
    opts = config['opts']
    # Drives are swapped and their letters change: the disks never to stop are found at start (`hd_idle_start.sh`).
    assert '-a' not in opts
    assert opts[opts.index('-c') + 1] == 'ata'
    idle = int(opts[opts.index('-i') + 1])
    # Long enough that a library in use is not stopped and started over and over.
    assert idle >= 1200


@pytest.mark.parametrize('script', ['repair.sh', 'pi-gen/stage2/04-wrolpi/03-run-chroot.sh',
                                    'debian-live-config/config/hooks/normal/9999-wrolpi.hook.chroot'])
def test_config_is_installed(script):
    """The package's own config never starts hd-idle, and its unit would stop the disk the system runs from."""
    text = (PROJECT_DIR / script).read_text()
    assert 'cp /opt/wrolpi/etc/raspberrypios/hd-idle /etc/default/hd-idle' in text
    assert 'cp /opt/wrolpi/etc/raspberrypios/hd-idle.service.conf /etc/systemd/system/hd-idle.service.d/wrolpi.conf' \
           in text


def test_unit_starts_through_the_script():
    unit = (PROJECT_DIR / 'etc/raspberrypios/hd-idle.service.conf').read_text().splitlines()
    # An empty ExecStart= clears the package's before setting ours.
    assert unit[unit.index('ExecStart=') + 1] == f'ExecStart=/opt/wrolpi/{START.relative_to(PROJECT_DIR)}'


def _start(tmp_path, mounts: dict, lsblk: dict) -> list:
    """Run hd_idle_start.sh with `mounts` ({mount point: source}) and `lsblk` ({source: "NAME TYPE" lines}); return
    the arguments it starts hd-idle with."""
    bin_ = tmp_path / 'bin'
    bin_.mkdir()
    findmnt_cases = ''.join(f'  "{mount}") echo "{source}" ;;\n' for mount, source in mounts.items())
    lsblk_cases = ''.join(f'  "{source}") printf "{lines}" ;;\n' for source, lines in lsblk.items())
    stubs = dict(
        findmnt=f'case "${{@: -1}}" in\n{findmnt_cases}  *) exit 1 ;;\nesac\n',
        lsblk=f'case "${{@: -1}}" in\n{lsblk_cases}esac\n',
        hd_idle=f'printf "%s\\n" "$@" > {tmp_path}/args\n',
    )
    for name, body in stubs.items():
        (bin_ / name).write_text(f'#!/bin/bash\n{body}')
        (bin_ / name).chmod(0o755)
    (bin_ / 'awk').symlink_to(shutil.which('awk'))
    script = tmp_path / 'start.sh'
    script.write_text(START.read_text().replace('/usr/sbin/hd-idle', str(bin_ / 'hd_idle')))
    env = {'PATH': str(bin_), 'HD_IDLE_OPTS': '-i 1800 -c ata'}
    result = subprocess.run(['/bin/bash', str(script)], capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr
    return (tmp_path / 'args').read_text().split()


@pytest.mark.parametrize('mounts,lsblk,never_stopped', [
    # A Debian install on a SATA disk, or a Raspberry Pi booted from USB.
    ({'/': '/dev/sda2'}, {'/dev/sda2': 'sda2 part\\nsda disk\\n'}, ['sda']),
    # LVM on LUKS on a partition.
    ({'/': '/dev/mapper/vg-root'},
     {'/dev/mapper/vg-root': 'vg-root lvm\\nsda3_crypt crypt\\nsda3 part\\nsda disk\\n'}, ['sda']),
    # WROLPi Portable: / is an overlay, the live medium is a USB drive.
    ({'/': 'overlay', '/run/live/medium': '/dev/sdb1'}, {'/dev/sdb1': 'sdb1 part\\nsdb disk\\n'}, ['sdb']),
    # A Raspberry Pi booted from its SD card; hd-idle ignores it anyway.
    ({'/': '/dev/mmcblk0p2'}, {'/dev/mmcblk0p2': 'mmcblk0p2 part\\nmmcblk0 disk\\n'}, ['mmcblk0']),
], ids=['sata', 'lvm-luks', 'portable', 'sd-card'])
def test_start_never_stops_the_system_disk(tmp_path, mounts, lsblk, never_stopped):
    """The disk the system runs from would stall the system (or never wake, behind some USB bridges) if stopped."""
    args = _start(tmp_path, mounts, lsblk)
    # The configured options come first: they are the default for every other disk.
    assert args[:4] == ['-i', '1800', '-c', 'ata']
    excluded = [args[i + 1] for i, arg in enumerate(args) if arg == '-a']
    assert excluded == never_stopped
    for disk in excluded:
        assert args[args.index(disk) + 1:args.index(disk) + 3] == ['-i', '0']


@pytest.mark.parametrize('packages', ['pi-gen/stage2/04-wrolpi/01-packages-nr',
                                      'debian-live-config/config/package-lists/wrolpi.list.chroot'])
def test_images_install_the_package(packages):
    assert 'hd-idle' in (PROJECT_DIR / packages).read_text().splitlines()


def _run_upgrade_block(tmp_path, installed: bool, online: bool) -> subprocess.CompletedProcess:
    """Run upgrade.sh's hd-idle install block under set -e."""
    upgrade = (PROJECT_DIR / 'scripts/upgrade.sh').read_text()
    start = upgrade.index('# Install hd-idle')
    block = upgrade[start:upgrade.index('\nfi\n', start) + 4]
    block = block.replace('/usr/sbin/hd-idle', str(tmp_path / 'hd-idle'))
    if installed:
        (tmp_path / 'hd-idle').write_text('#!/bin/sh\n')
        (tmp_path / 'hd-idle').chmod(0o755)
    bin_ = tmp_path / 'bin'
    bin_.mkdir()
    update = 'exit 0' if online else '[ "$1" != update ]'
    (bin_ / 'apt-get').write_text(f'#!/bin/sh\necho "$@" >> {tmp_path}/apt; {update}\n')
    (bin_ / 'apt-get').chmod(0o755)
    script = tmp_path / 'block.sh'
    script.write_text(f'set -e\n{block}\necho reached repair\n')
    return subprocess.run(['/bin/bash', str(script)], capture_output=True, text=True, env={'PATH': str(bin_)})


@pytest.mark.parametrize('online', [True, False], ids=['online', 'offline'])
def test_upgrade_installs_the_package(tmp_path, online):
    """Existing WROLPis get the package on upgrade; offline, the upgrade still reaches repair.sh."""
    result = _run_upgrade_block(tmp_path, installed=False, online=online)
    assert result.returncode == 0, result.stderr
    assert 'reached repair' in result.stdout
    installs = [i for i in (tmp_path / 'apt').read_text().splitlines() if i.startswith('install')]
    if online:
        assert len(installs) == 1 and installs[0].endswith(' hd-idle'), installs
    else:
        # Nothing is installed from stale lists.
        assert not installs


def test_upgrade_skips_an_installed_package(tmp_path):
    result = _run_upgrade_block(tmp_path, installed=True, online=True)
    assert result.returncode == 0, result.stderr
    assert 'reached repair' in result.stdout
    assert not (tmp_path / 'apt').exists()
