"""Tests of the archive service (docker/archive/main.py), which the API calls when it runs in Docker."""
import base64
import functools
import gzip
import importlib.util
import io
import json
import pathlib
import stat
from types import SimpleNamespace
from unittest import mock

import pytest

from wrolpi.vars import PROJECT_DIR


@functools.cache
def load_archive_service():
    """Import docker/archive/main.py.  It refuses to be imported outside its container, where deno,
    single-file and the browser are missing, so those are faked while it is imported."""
    spec = importlib.util.spec_from_file_location('archive_service_main', PROJECT_DIR / 'docker/archive/main.py')
    module = importlib.util.module_from_spec(spec)
    with mock.patch.object(pathlib.Path, 'is_file', lambda self: True), \
            mock.patch.object(pathlib.Path, 'open', lambda self, *a, **kw: io.BytesIO(b'#!/bin/sh deno run\n')):
        spec.loader.exec_module(module)
    return module


def make_executable(path: pathlib.Path, script: str) -> pathlib.Path:
    path.write_text(f'#!/bin/sh\n{script}\n')
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.fixture
def archive_service(test_directory, monkeypatch):
    """The archive service, with harmless commands in place of deno, the browser and readability-extractor."""
    service = load_archive_service()
    bin_dir = test_directory / 'bin'
    bin_dir.mkdir()
    # Stands in for deno + single-file: write a page to the last argument (the output path).
    deno = make_executable(bin_dir / 'deno', 'for last; do :; done; echo "<html></html>" > "$last"')
    # Stands in for the browser: write a screenshot into the working directory.
    browser = make_executable(bin_dir / 'browser', 'echo png > screenshot.png')
    make_executable(bin_dir / 'readability-extractor', 'echo "{}"')
    monkeypatch.setattr(service, 'DENO_PATH', deno)
    monkeypatch.setattr(service, 'BROWSER_EXEC', browser)
    monkeypatch.setenv('PATH', f'{bin_dir}:/usr/bin:/bin')
    return service


# Every way a shell would run the `touch`: command substitution, and leaving the quotes the URL was put in.
SHELL_PAYLOADS = [
    'http://example.com/$(touch {marker})',
    'http://example.com/`touch {marker}`',
    'http://example.com/"; touch {marker}; "',
    "http://example.com/'; touch {marker}; '",
    'http://example.com/\n touch {marker}',
    'http://example.com/ & touch {marker}',
    'http://example.com/ | touch {marker}',
]


@pytest.mark.parametrize('payload', SHELL_PAYLOADS)
async def test_archive_service_url_is_not_run_by_a_shell(archive_service, test_directory, payload):
    """A URL is given to single-file, readability-extractor and the browser as one argument.  Nothing in
    the URL is run as a command."""
    marker = test_directory / 'marker'
    url = payload.format(marker=marker)
    page = test_directory / 'page.html'
    page.write_text('<html></html>')

    await archive_service.run_single_file(url, test_directory / 'output.html', compress=False)
    assert not marker.exists(), 'run_single_file ran a command from the URL'

    await archive_service.extract_readability(str(page), url)
    assert not marker.exists(), 'extract_readability ran a command from the URL'

    await archive_service.take_screenshot(url)
    assert not marker.exists(), 'take_screenshot ran a command from the URL'


async def test_archive_service_commands_receive_the_url(archive_service, test_directory, monkeypatch):
    """The commands still get the URL, whole, as their own argument."""
    url = 'https://example.com/a page?q=1&r=$HOME'
    calls = []
    real_check_output = archive_service.check_output

    async def check_output(cmd, *a, **kw):
        calls.append((cmd, kw))
        return await real_check_output(cmd, *a, **kw)

    monkeypatch.setattr(archive_service, 'check_output', check_output)
    page = test_directory / 'page.html'
    page.write_text('<html></html>')
    output = test_directory / 'output.html'

    return_code, html, _ = await archive_service.run_single_file(url, output, compress=True)
    assert return_code == 0 and html, 'the single-file stand-in wrote the output path'
    assert await archive_service.extract_readability(str(page), url) == {}
    assert await archive_service.take_screenshot(url) == b'png\n'

    (singlefile_cmd, singlefile_kw), (readability_cmd, _), (screenshot_cmd, _) = calls
    for cmd in (singlefile_cmd, readability_cmd, screenshot_cmd):
        assert not isinstance(cmd, str), 'a command is a sequence of arguments, not a string for a shell'
        assert url in cmd
    assert '--compress-content' in singlefile_cmd
    assert tuple(singlefile_cmd[-2:]) == (url, str(output))
    # The browser is named to the wrapper in the environment; the rest of the environment is kept.
    assert singlefile_kw['env']['WROLPI_BROWSER'] == str(archive_service.BROWSER_EXEC)
    assert 'PATH' in singlefile_kw['env']


@pytest.mark.parametrize('url', [
    # A leading dash would be read as an option by the browser or single-file.
    '--renderer-cmd-prefix=/bin/sh',
    '-o /etc/passwd',
    'file:///etc/passwd',
    'javascript:alert(1)',
    'ftp://example.com/file',
    'http://',
    '',
    None,
    123,
])
async def test_archive_service_rejects_urls_that_are_not_http(archive_service, monkeypatch, url):
    """Only an http(s) URL is archived.  No command is run for anything else."""
    check_output = mock.AsyncMock()
    monkeypatch.setattr(archive_service, 'check_output', check_output)

    singlefile = base64.b64encode(b'<html></html>').decode()
    for body in (dict(url=url), dict(url=url, singlefile=singlefile)):
        response = await archive_service.post_archive(SimpleNamespace(json=body))
        assert response.status == 400
        assert 'error' in json.loads(response.body)
    check_output.assert_not_called()


async def test_archive_service_screenshot_falls_back_to_http_url_only(archive_service, monkeypatch):
    """When the singlefile cannot be screenshot, the URL is screenshot instead; only if it is http(s)."""
    screenshot_urls = []

    async def take_screenshot(url):
        screenshot_urls.append(url)
        return b''

    monkeypatch.setattr(archive_service, 'take_screenshot', take_screenshot)
    singlefile = base64.b64encode(gzip.compress(b'<html></html>')).decode()

    await archive_service.post_screenshot(SimpleNamespace(json=dict(url='--no-sandbox', singlefile=singlefile)))
    assert len(screenshot_urls) == 1 and screenshot_urls[0].startswith('file://')

    screenshot_urls.clear()
    await archive_service.post_screenshot(SimpleNamespace(json=dict(url='https://example.com', singlefile=singlefile)))
    assert len(screenshot_urls) == 2 and screenshot_urls[1] == 'https://example.com'
