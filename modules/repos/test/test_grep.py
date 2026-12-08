"""Searching the text of downloaded Repos' files (`git grep`), for AI assistants and the MCP."""
from http import HTTPStatus

import pytest
from mock import mock

from modules.repos import lib


async def grep(async_client, **body):
    request, response = await async_client.post('/api/repos/grep', json=body)
    return response


@pytest.mark.asyncio
async def test_grep(test_session, async_client, git_remote_factory, repos_download_manager):
    """Each match names its Repo, file, and line; case is ignored unless asked not to."""
    remote = git_remote_factory(name='tools', files={
        'README.md': '# Tools\n',
        'src/rain.py': 'def collect():\n    return "Rain Barrel"\n',
        'docs/notes.txt': 'a rain barrel holds 50 gallons\n',
    })
    repo = lib.create_repository(test_session, remote.url)
    await repos_download_manager.wait_for_all_downloads()

    response = await grep(async_client, search_str='rain barrel')
    assert response.status_code == HTTPStatus.OK
    matches = sorted((i['path'], i['line'], i['text']) for i in response.json['matches'])
    assert matches == [('docs/notes.txt', 1, 'a rain barrel holds 50 gallons'),
                       ('src/rain.py', 2, 'return "Rain Barrel"')]
    assert {(i['repo_id'], i['repo_name']) for i in response.json['matches']} == {(repo.id, repo.name)}
    assert response.json['truncated'] is False
    assert response.json['searched'] == 1
    assert response.json['total'] == 1

    response = await grep(async_client, search_str='rain barrel', ignore_case=False)
    assert [i['path'] for i in response.json['matches']] == ['docs/notes.txt']


@pytest.mark.asyncio
async def test_grep_query_is_literal(test_session, async_client, git_remote_factory, repos_download_manager):
    """A query is plain text: never a regular expression, and never a git option."""
    remote = git_remote_factory(files={'a.txt': 'axb\na.b\n', 'b.txt': 'usage: --help prints this\n'})
    lib.create_repository(test_session, remote.url)
    await repos_download_manager.wait_for_all_downloads()

    response = await grep(async_client, search_str='a.b')
    assert [(i['path'], i['line']) for i in response.json['matches']] == [('a.txt', 2)]

    response = await grep(async_client, search_str='--help')
    assert response.status_code == HTTPStatus.OK
    assert [(i['path'], i['text']) for i in response.json['matches']] == [('b.txt', 'usage: --help prints this')]


@pytest.mark.asyncio
async def test_grep_skips_binary_and_cuts_long_lines(test_session, async_client, git_remote_factory,
                                                     repos_download_manager):
    remote = git_remote_factory(files={'min.js': 'var x=1;' + 'needle' + 'y' * 2000 + '\n'})
    (remote.path / 'image.bin').write_bytes(b'\x00\x01needle\x00\x02')
    remote.commit({}, 'Binary')
    lib.create_repository(test_session, remote.url)
    await repos_download_manager.wait_for_all_downloads()

    response = await grep(async_client, search_str='needle')
    assert [i['path'] for i in response.json['matches']] == ['min.js']
    assert len(response.json['matches'][0]['text']) == lib.GREP_TEXT_LENGTH


@pytest.mark.asyncio
async def test_grep_limit_and_repos(test_session, async_client, git_remote_factory, repos_download_manager):
    """`limit` caps the matches (and says so); `repo_ids` narrows the Repos; Repos not downloaded are skipped."""
    first = git_remote_factory(name='first', files={'a.txt': 'needle\n' * 5, 'b.txt': 'needle\n'})
    second = git_remote_factory(name='second', files={'c.txt': 'needle\n'})
    first_repo = lib.create_repository(test_session, first.url)
    second_repo = lib.create_repository(test_session, second.url)
    await repos_download_manager.wait_for_all_downloads()
    # Never downloaded.
    lib.create_repository(test_session, 'https://github.com/a/never')
    test_session.commit()

    response = await grep(async_client, search_str='needle')
    assert len(response.json['matches']) == 7
    assert response.json['searched'] == 2
    assert response.json['truncated'] is False

    response = await grep(async_client, search_str='needle', limit=3)
    assert len(response.json['matches']) == 3
    assert response.json['truncated'] is True

    response = await grep(async_client, search_str='needle', repo_ids=[second_repo.id])
    assert [(i['repo_id'], i['path']) for i in response.json['matches']] == [(second_repo.id, 'c.txt')]
    assert response.json['searched'] == 1
    assert first_repo.id not in {i['repo_id'] for i in response.json['matches']}


@pytest.mark.asyncio
async def test_grep_needs_text(test_session, async_client):
    for search_str in ('', '   '):
        response = await grep(async_client, search_str=search_str)
        assert response.status_code == HTTPStatus.BAD_REQUEST, search_str


@pytest.mark.asyncio
async def test_grep_stops_in_time(test_session, async_client, git_remote_factory, repos_download_manager):
    """Searching many Repos stops before the request would time out, and says how many it searched of how many."""
    for name in ('first', 'second'):
        lib.create_repository(test_session, git_remote_factory(name=name, files={'a.txt': 'needle\n'}).url)
    await repos_download_manager.wait_for_all_downloads()

    with mock.patch('modules.repos.lib.GREP_TOTAL_TIMEOUT', 0):
        response = await grep(async_client, search_str='needle')
    assert response.status_code == HTTPStatus.OK
    assert response.json['matches'] == []
    assert response.json['truncated'] is True
    assert (response.json['searched'], response.json['total']) == (0, 2)

    response = await grep(async_client, search_str='needle')
    assert (response.json['searched'], response.json['total'], response.json['truncated']) == (2, 2, False)
