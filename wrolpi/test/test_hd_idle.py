"""
Tests of how WROLPi installs and configures hd-idle, which spins down idle hard drives.
"""
import shlex
import subprocess

import pytest

from wrolpi.vars import PROJECT_DIR

CONFIG = PROJECT_DIR / 'etc/raspberrypios/hd-idle'


def _hd_idle_opts() -> list:
    result = subprocess.run(['/bin/bash', '-c', f'set -e; source "{CONFIG}"; echo "$HD_IDLE_OPTS"'],
                            capture_output=True, text=True, check=True)
    return shlex.split(result.stdout)


def test_config():
    """Every sd* disk, not named ones (drives are swapped), stopped with ATA STANDBY: the default SCSI stop leaves USB
    drives in SLEEP, which the Controller's SMART check wakes without hd-idle noticing, so they never stop again."""
    opts = _hd_idle_opts()
    assert '-a' not in opts
    assert opts[opts.index('-c') + 1] == 'ata'
    idle = int(opts[opts.index('-i') + 1])
    # Long enough that a library in use is not stopped and started over and over.
    assert idle >= 1200


@pytest.mark.parametrize('script', ['repair.sh', 'pi-gen/stage2/04-wrolpi/03-run-chroot.sh',
                                    'debian-live-config/config/hooks/normal/9999-wrolpi.hook.chroot'])
def test_config_is_installed(script):
    """The package's own config stops every disk after 10 minutes with the SCSI stop."""
    assert 'cp /opt/wrolpi/etc/raspberrypios/hd-idle /etc/default/hd-idle' in (PROJECT_DIR / script).read_text()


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
