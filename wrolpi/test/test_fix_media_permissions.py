"""
Tests that scripts/fix_media_permissions.sh leaves the library readable by every service (Caddy serves media as its
own user), and leaves WROLPi's config directory private.
"""
import os
import re
import stat
import subprocess

import pytest

from wrolpi.vars import PROJECT_DIR

SCRIPT = PROJECT_DIR / 'scripts/fix_media_permissions.sh'


def _function(name: str) -> str:
    match = re.search(rf'^{name}\(\) \{{\n.*?^\}}\n', SCRIPT.read_text(), re.MULTILINE | re.DOTALL)
    assert match, f'{name} is not defined in {SCRIPT}'
    return match.group(0)


@pytest.fixture(autouse=True)
def umask_022():
    """The counts include directories the test only makes, whose modes come from the umask."""
    previous = os.umask(0o022)
    yield
    os.umask(previous)


def _mode(path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def _fix_modes(media) -> list[str]:
    """Run the script's fix_modes on `media` (as this user; it only adds permission bits), return the counts."""
    script = _function('fix_modes') + 'errors=0\nfix_modes "$1"\necho "$dirs_fixed $files_fixed $errors"\n'
    result = subprocess.run(['bash', '-c', script, 'bash', media if isinstance(media, str) else str(media)],
                            capture_output=True, text=True, check=True)
    return result.stdout.split()


def test_library_is_readable_by_every_service(tmp_path):
    media = tmp_path / 'media'
    channel = media / 'videos/Astronomy/Learn the Sky'
    (channel / '2016').mkdir(parents=True)
    video = channel / '2016/video.mp4'
    video.write_bytes(b'video')
    for path in (channel, channel / '2016'):
        path.chmod(0o700)
    video.chmod(0o700)
    poster = channel / '2016/video.jpg'
    poster.write_bytes(b'jpg')
    poster.chmod(0o600)
    # Already readable: left as it is (bits are only ever added; group-writable stays group-writable).
    shared = media / 'docs'
    shared.mkdir()
    shared.chmod(0o775)
    note = shared / 'note.txt'
    note.write_text('note')
    note.chmod(0o664)

    assert _fix_modes(media) == ['2', '2', '0']

    assert _mode(channel) == 0o755
    assert _mode(channel / '2016') == 0o755
    assert _mode(video) == 0o744
    assert _mode(poster) == 0o644
    assert _mode(shared) == 0o775
    assert _mode(note) == 0o664


def test_config_stays_private(tmp_path):
    """config/ holds the VPN's key and login (and more); it is never opened to other users."""
    media = tmp_path / 'media'
    vpn = media / 'config/vpn'
    vpn.mkdir(parents=True)
    vpn.chmod(0o700)
    key = vpn / 'wireguard.conf'
    key.write_text('PrivateKey = secret')
    key.chmod(0o600)
    lost_and_found = media / 'lost+found'
    lost_and_found.mkdir()
    lost_and_found.chmod(0o700)

    # WROLPi must still be able to write its own config.
    tags = media / 'config/tags.yaml'
    tags.write_text('tags: {}')
    tags.chmod(0o400)
    locked = media / 'config/backup'
    locked.mkdir()
    locked.chmod(0o500)

    assert _fix_modes(media) == ['1', '1', '0']

    assert _mode(vpn) == 0o700
    assert _mode(key) == 0o600
    assert _mode(tags) == 0o600
    assert _mode(locked) == 0o700
    assert _mode(lost_and_found) == 0o700


@pytest.mark.parametrize('slashes', ['/', '//'])
def test_config_stays_private_with_trailing_slash(tmp_path, slashes):
    """MEDIA_DIRECTORY may come from .env with a trailing slash; config/ must still be skipped."""
    media = tmp_path / 'media'
    vpn = media / 'config/vpn'
    vpn.mkdir(parents=True)
    vpn.chmod(0o700)
    key = vpn / 'wireguard.conf'
    key.write_text('PrivateKey = secret')
    key.chmod(0o600)
    ssl = media / 'config/ssl'
    ssl.mkdir()
    ca_key = ssl / 'ca.key'
    ca_key.write_text('secret')
    ca_key.chmod(0o600)
    lost_and_found = media / 'lost+found'
    lost_and_found.mkdir()
    lost_and_found.chmod(0o700)
    channel = media / 'videos/Learn the Sky'
    channel.mkdir(parents=True)
    channel.chmod(0o700)

    assert _fix_modes(f'{media}{slashes}') == ['1', '0', '0']

    assert _mode(vpn) == 0o700
    assert _mode(key) == 0o600
    assert _mode(ca_key) == 0o600
    assert _mode(lost_and_found) == 0o700
    assert _mode(channel) == 0o755


def test_runs_fix_modes():
    """The script runs it, after fixing ownership, and reports what it changed."""
    text = SCRIPT.read_text()
    main = text[text.index(_function('fix_modes')) + len(_function('fix_modes')):]
    assert 'fix_modes "${MEDIA_DIRECTORY}"' in main
    assert main.index('chown -R wrolpi:wrolpi') < main.index('fix_modes "${MEDIA_DIRECTORY}"')
    assert 'Ownership fixed:' in main
