"""The wrolpi-mcp service (the MCP server for AI assistants) is installed, enabled, and served on every deployment."""
from pathlib import Path

import yaml

REPOSITORY = Path(__file__).parent.parent.parent


def read(path: str) -> str:
    return (REPOSITORY / path).read_text()


def test_installed_from_this_repo():
    """Every WROLPi runs the wrolpi-mcp of its own checkout (mcp/), so the server always matches the API it reads."""
    assert 'name = "wrolpi-mcp"' in read('mcp/pyproject.toml')
    assert not (REPOSITORY / 'scripts/wrolpi-mcp.ref').exists()
    script, dockerfile = read('scripts/install_mcp_service.sh'), read('docker/mcp/Dockerfile')
    assert 'SOURCE=/opt/wrolpi/mcp' in script
    assert 'COPY mcp /opt/wrolpi-mcp' in dockerfile and 'pip3 install --no-cache-dir /opt/wrolpi-mcp' in dockerfile
    # Neither fetches the server from another repository.
    for text in (script, dockerfile):
        assert 'git+' not in text and 'github.com' not in text


def test_installer_compares_the_installed_source():
    """Upgrades run the installer offline too, so pip runs only when the source is not the one installed.  The hash
    of the installed source is recorded after pip has installed it, so a failed install is tried again."""
    script = read('scripts/install_mcp_service.sh')
    pip = next(i for i in script.splitlines() if 'pip3 install' in i)
    assert script.index('!= "${HASH}"') < script.index(pip)
    assert script.index('--force-reinstall') < script.index('>${INSTALLED}') < script.index('try-restart')
    # Everything the package is built from is hashed.
    hashed = next(i for i in script.splitlines() if 'find ' in i)
    for name in ('pyproject.toml', 'wrolpi_mcp'):
        assert name in hashed


def test_installer_replaces_a_same_version_source():
    """pip leaves an installed package alone when new source has the same version, unless forced.  Forcing only
    wrolpi-mcp (not its dependencies) replaces it after the new source is built, so a failed offline attempt keeps
    the working install."""
    script = read('scripts/install_mcp_service.sh')
    forced = [i for i in script.splitlines() if 'pip3 install' in i and '--force-reinstall' in i]
    assert len(forced) == 1 and '--no-deps' in forced[0]
    assert 'pip3 uninstall' not in script


def test_help_served_from_this_repo():
    """The Help documents are in this repo (help/) and are served from the checkout on every deployment."""
    assert (REPOSITORY / 'help/mkdocs.yml').is_file() and (REPOSITORY / 'help/docs').is_dir()
    assert not (REPOSITORY / '.gitmodules').exists()
    script = read('scripts/install_help_service.sh')
    assert 'git clone' not in script and '/opt/wrolpi/help/requirements.txt' in script
    assert 'WorkingDirectory=/opt/wrolpi/help/' in read('etc/raspberrypios/wrolpi-help.service')
    # The unit is loaded and a running server restarted by the installer itself: until then systemd would start
    # the old unit in the directory the installer emptied.
    assert script.index('wrolpi-help.service /etc/systemd/system/') < script.index('daemon-reload') \
           < script.index('try-restart wrolpi-help.service')
    assert 'COPY help /opt/wrolpi-help' in read('docker/help/Dockerfile')
    compose = yaml.safe_load(read('docker-compose.yml'))
    assert './help:/opt/wrolpi-help' in compose['services']['help']['volumes']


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
    # Without the program (the first install could not reach the internet) the service is skipped, not restarted forever.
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
