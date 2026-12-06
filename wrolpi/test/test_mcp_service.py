"""The wrolpi-mcp service (the MCP server for AI assistants) is installed, enabled, and served on every deployment."""
import re
from pathlib import Path

import yaml

REPOSITORY = Path(__file__).parent.parent.parent


def read(path: str) -> str:
    return (REPOSITORY / path).read_text()


def test_pinned_to_a_commit():
    """Every WROLPi installs one wrolpi-mcp commit: a full hash, which a tag is not (it can be moved)."""
    lines = [i.strip() for i in read('scripts/wrolpi-mcp.ref').splitlines() if i.strip() and not i.startswith('#')]
    assert len(lines) == 1 and re.fullmatch(r'[0-9a-f]{40}', lines[0]), lines
    # The installer and the Docker image both read the pin, and do not name a version of their own.
    for path in ('scripts/install_mcp_service.sh', 'docker/mcp/Dockerfile'):
        text = read(path)
        assert 'wrolpi-mcp.ref' in text and 'git+https://github.com/wrolpi/mcp@$' in text, path


def test_installer_compares_the_installed_commit():
    """Upgrades run the installer offline too, so pip runs only when the installed package is not the pinned commit.
    The installed commit is the one pip recorded for the package (direct_url.json), not a file of our own that could
    disagree with it."""
    script = read('scripts/install_mcp_service.sh')
    assert 'installed.ref' not in script
    assert "direct_url.json" in script and "commit_id" in script
    pip = next(i for i in script.splitlines() if 'pip3 install' in i)
    assert script.index('!= "${REF}"') < script.index(pip)


def test_installer_replaces_a_same_version_commit():
    """pip leaves an installed package alone when a new commit has the same version, unless forced.  Forcing only
    wrolpi-mcp (not its dependencies) replaces it after the new commit is built, so a failed offline attempt keeps
    the working install."""
    script = read('scripts/install_mcp_service.sh')
    forced = [i for i in script.splitlines() if 'pip3 install' in i and '--force-reinstall' in i]
    assert len(forced) == 1 and '--no-deps' in forced[0]
    assert 'pip3 uninstall' not in script
    # The pin is confirmed from what pip installed before the service is restarted.
    assert script.index('--force-reinstall') < script.rindex('installed_commit') < script.index('try-restart')


def test_service_installed_and_enabled_everywhere():
    for path in ('scripts/install_raspberrypios.sh', 'scripts/install_debian.sh', 'scripts/upgrade.sh',
                 'pi-gen/stage2/04-wrolpi/04-run-chroot.sh',
                 'debian-live-config/config/hooks/normal/9999-wrolpi.hook.chroot',
                 'scripts/reset_virtual_environments.sh'):
        assert '/opt/wrolpi/scripts/install_mcp_service.sh' in read(path), path
    for path in ('repair.sh', 'pi-gen/stage2/04-wrolpi/03-run-chroot.sh',
                 'debian-live-config/config/includes.chroot/usr/local/sbin/wrolpi-bootstrap.sh',
                 'etc/raspberrypios/wrolpi.target'):
        assert 'wrolpi-mcp.service' in read(path), path
    # A Python upgrade rebuilds its venv like the others.
    assert '/opt/wrolpi-mcp/venv/pyvenv.cfg' in read('scripts/upgrade.sh')


def test_unit_serves_behind_caddy():
    unit = read('etc/raspberrypios/wrolpi-mcp.service')
    assert '--transport http --host 127.0.0.1 --port 9089' in unit
    assert 'WROLPI_API_URL=https://127.0.0.1' in unit
    assert 'User=wrolpi' in unit and 'PartOf=wrolpi.target' in unit
    # Without the program (the first install could not reach GitHub) the service is skipped, not restarted forever.
    assert 'ConditionPathExists=/opt/wrolpi-mcp/venv/bin/wrolpi-mcp' in unit


def test_caddy_serves_mcp():
    """HTTPS at /mcp on 443, plain HTTP on 8089, and a 503 (not the fallback page) while it is down."""
    for path, upstream in (('etc/raspberrypios/Caddyfile', '127.0.0.1:9089'), ('docker/web/Caddyfile', 'mcp:9089')):
        caddyfile = read(path)
        assert caddyfile.count(f'reverse_proxy {upstream}') == 2, path
        assert 'http://:8089 {' in caddyfile, path
        errors = caddyfile[caddyfile.index('handle_errors'):]
        assert errors.index('@mcp_error') < errors.index('fallback=true'), path
        # The plain-HTTP site answers the same 503, not an empty 502, while the service is stopped.
        plain = caddyfile[caddyfile.index('http://:8089 {'):]
        plain = plain[:plain.index('\n}\n')]
        assert 'handle_errors 502 503 504' in plain and 'is not running." 503' in plain, path


def test_docker_compose_mcp():
    compose = yaml.safe_load(read('docker-compose.yml'))
    mcp = compose['services']['mcp']
    assert mcp['build']['dockerfile'] == 'docker/mcp/Dockerfile'
    assert 'WROLPI_API_URL=https://web' in mcp['environment']
    assert 'WROLPI_LINK_HTTPS_PORT=${WEB_HTTPS_PORT-8443}' in mcp['environment']
    web = compose['services']['web']
    assert 'mcp' in web['depends_on'] and '8089:8089' in web['ports']
