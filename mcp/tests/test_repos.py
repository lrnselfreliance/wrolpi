"""The repo tools against mocked WROLPi endpoints: repos named by name, short pages, and a next step in each result."""
import json

import httpx
from httpx import Response

from wrolpi_mcp import repos, server
from wrolpi_mcp.config import API_BASE_URL

from .conftest import OTHER_REPO, REPO, json_route, text_route

TREE = {'path': '', 'readme_path': 'README.md', 'entries': [
    {'name': 'src', 'path': 'src', 'is_dir': True, 'size': None},
    {'name': 'README.md', 'path': 'README.md', 'is_dir': False, 'size': 120},
    {'name': 'logo.png', 'path': 'logo.png', 'is_dir': False, 'size': 2048},
]}
SRC_TREE = {'path': 'src', 'readme_path': None, 'entries': [
    {'name': 'rain.py', 'path': 'src/rain.py', 'is_dir': False, 'size': 900},
]}


def repos_route(api):
    return json_route(api, 'GET', '/api/repos/', {'repos': [REPO, OTHER_REPO]})


async def test_find_repo_by_name_owner_or_id(api):
    repos_route(api)
    for name in ('rain-tools', 'RAIN-TOOLS', 'example/rain-tools', 'example/rain-tools.git', '5', 5):
        assert (await repos.find_repo(name))['id'] == 5, name


async def test_unknown_repo_lists_the_names(api):
    repos_route(api)
    text = await server.browse_repo('nope')
    assert text == 'No repo named "nope". Repos: maps, rain-tools. Use list_repos to search them.'


async def test_list_repos(api):
    repos_route(api)
    text = await server.list_repos()
    assert f'- rain-tools (example/rain-tools) - Tools for collecting rain water - last commit 2024-05-01 - ' \
           f'LINK: {API_BASE_URL}/repos/5' in text
    assert f'- maps (other/maps) - LINK: {API_BASE_URL}/repos/6' in text
    assert 'Next: browse_repo(repo="<name>")' in text


async def test_list_repos_query(api):
    route = json_route(api, 'POST', '/api/repos/search', {'repos': [REPO], 'totals': {'repos': 1}})
    text = await server.list_repos('rain')
    assert json.loads(route.calls.last.request.content) == {'search_str': 'rain', 'limit': repos.MAX_REPOS}
    assert '- rain-tools' in text and 'maps' not in text

    json_route(api, 'POST', '/api/repos/search', {'repos': [], 'totals': {'repos': 0}})
    assert 'No repos match "zzz"' in await server.list_repos('zzz')


async def test_browse_repo(api):
    repos_route(api)
    tree = json_route(api, 'GET', '/api/repos/5/tree', TREE)
    readme = '\n'.join(f'line {i}' for i in range(1, 51))
    text_route(api, '/media/repos/rain-tools/README.md', readme)
    text = await server.browse_repo('rain-tools')
    assert tree.calls.last.request.url.params['path'] == ''
    assert '  src/\n  README.md  (120' in text
    assert 'logo.png' in text
    assert 'Start of README.md:\nline 1\n' in text
    assert 'line 40\n' in text and 'line 41' not in text
    assert '(read_repo_file(repo="rain-tools", path="README.md") for the rest)' in text
    assert 'Next: read_repo_file(repo="rain-tools", path="README.md")' in text


async def test_browse_repo_missing_folder(api):
    repos_route(api)
    api.get('/api/repos/5/tree').mock(return_value=Response(404, json={'error': 'no'}))
    text = await server.browse_repo('rain-tools', 'nope')
    assert text.startswith('No folder "nope" in rain-tools')


async def test_read_repo_file_pages(api):
    repos_route(api)
    json_route(api, 'GET', '/api/repos/5/tree', SRC_TREE)
    source = '\n'.join(f'code {i}' for i in range(1, 201))
    text_route(api, '/media/repos/rain-tools/src/rain.py', source)

    text = await server.read_repo_file('rain-tools', 'src/rain.py')
    assert text.startswith(f'rain-tools/src/rain.py  lines 1-150 of 200  '
                           f'LINK: {API_BASE_URL}/media/repos/rain-tools/src/rain.py\n')
    assert '  1| code 1\n' in text and '150| code 150' in text and 'code 151' not in text
    assert text.endswith('Next: read_repo_file(repo="rain-tools", path="src/rain.py", start_line=151)')

    text = await server.read_repo_file('rain-tools', 'src/rain.py', start_line=151)
    assert 'lines 151-200 of 200' in text and '151| code 151' in text
    assert text.endswith('(End of file.)')


async def test_read_repo_file_refusals(api):
    repos_route(api)
    json_route(api, 'GET', '/api/repos/5/tree', TREE)
    text_route(api, '/media/repos/rain-tools/logo.png', 'PNG\x00\x01')
    assert '"logo.png" is not a text file' in await server.read_repo_file('rain-tools', 'logo.png')
    assert '"src" is a folder' in await server.read_repo_file('rain-tools', 'src')
    assert 'No file "missing.txt"' in await server.read_repo_file('rain-tools', 'missing.txt')
    assert 'cannot contain ".."' in await server.read_repo_file('rain-tools', '../../etc/passwd')
    # Nothing outside the repo was requested.
    assert not [c for c in api.calls if '/etc/' in str(c.request.url)]


async def test_search_repo(api):
    repos_route(api)
    route = json_route(api, 'POST', '/api/repos/grep', {'matches': [
        {'repo_id': 5, 'repo_name': 'rain-tools', 'path': 'src/rain.py', 'line': 42, 'text': 'def collect():'},
    ], 'truncated': True, 'searched': 1})
    text = await server.search_repo('def collect', repo='rain-tools')
    assert json.loads(route.calls.last.request.content) == \
           {'search_str': 'def collect', 'repo_ids': [5], 'limit': repos.MAX_MATCHES}
    assert 'rain-tools  src/rain.py:42: def collect():' in text
    assert 'More matches not shown' in text
    assert 'read_repo_file(repo="rain-tools", path="src/rain.py", start_line=32)' in text


async def test_search_repo_no_match_and_old_wrolpi(api):
    json_route(api, 'POST', '/api/repos/grep', {'matches': [], 'truncated': False, 'searched': 2})
    assert await server.search_repo('zzz') == \
           'No "zzz" in 2 repo(s). Try fewer or different words; the search is plain text.'
    api.post('/api/repos/grep').mock(return_value=Response(404, json={}))
    assert 'cannot search inside repos; upgrade it' in await server.search_repo('zzz')


async def test_repo_tool_failures_are_described(api):
    """WROLPi failures come back as text the model can act on, as with every other tool."""
    api.get('/api/repos/').mock(side_effect=httpx.ConnectError('refused'))
    assert 'Could not reach the WROLPi' in await server.list_repos()


async def test_browse_repo_suggests_a_useful_file(api):
    """Without a README, the next step names the first file that is not hidden."""
    repos_route(api)
    json_route(api, 'GET', '/api/repos/5/tree', {'path': '', 'readme_path': None, 'entries': [
        {'name': '.coveragerc', 'path': '.coveragerc', 'is_dir': False, 'size': 90},
        {'name': 'setup.py', 'path': 'setup.py', 'is_dir': False, 'size': 300},
    ]})
    text = await server.browse_repo('rain-tools')
    assert text.endswith('Next: read_repo_file(repo="rain-tools", path="setup.py") to read a file, or browse_repo '
                         'with a folder\'s path to open it.')


async def test_search_repo_reports_repos_not_searched(api):
    """A WROLPi stops searching many repos before its request times out; the model is told to name a repo."""
    json_route(api, 'POST', '/api/repos/grep', {'matches': [], 'truncated': True, 'searched': 26, 'total': 94})
    text = await server.search_repo('zzz')
    assert text == ('No "zzz" in the first 26 of 94 repos; the search stopped before the rest. Name a repo to search '
                    'all of it: search_repo(query="zzz", repo="<name>"). Use list_repos to find the repo.')

    json_route(api, 'POST', '/api/repos/grep', {'matches': [
        {'repo_id': 5, 'repo_name': 'rain-tools', 'path': 'a.py', 'line': 3, 'text': 'zzz'},
    ], 'truncated': True, 'searched': 1, 'total': 94})
    text = await server.search_repo('zzz')
    assert text.startswith('1 match(es) for "zzz" in 1 of 94 repos:')
    assert '(More matches may exist: 93 repos were not searched. Use more specific words, or name a repo.)' in text

    json_route(api, 'POST', '/api/repos/grep', {'matches': [], 'truncated': False, 'searched': 94, 'total': 94})
    assert await server.search_repo('zzz') == \
           'No "zzz" in 94 repo(s). Try fewer or different words; the search is plain text.'
