"""The files API only reads, writes and deletes inside the media directory."""
import json
import os
import pathlib
import zipfile
from http import HTTPStatus
from unittest import mock

import pytest

from wrolpi.common import get_checked_media_path, get_media_directory
from wrolpi.errors import InvalidFile
from wrolpi.files import lib


@pytest.fixture
def outside(test_directory, tmp_path) -> pathlib.Path:
    """A directory next to the media directory, holding a file, a directory and a zip."""
    outside = tmp_path.resolve() / 'outside'
    (outside / 'dir').mkdir(parents=True)
    (outside / 'file.txt').write_text('keep me')
    (outside / 'dir/nested.txt').write_text('keep me too')
    with zipfile.ZipFile(outside / 'archive.zip', 'w') as zf:
        zf.writestr('member.txt', 'secret')
    assert test_directory not in outside.parents
    return outside


def spellings(test_directory: pathlib.Path, path: pathlib.Path) -> list[str]:
    """The ways a request can name a path that is outside the media directory."""
    relative = os.path.relpath(path, test_directory)
    assert relative.startswith('..')
    return [str(path), relative, f'inside/{os.path.relpath(path, test_directory / "inside")}',
            f'{test_directory}/{relative}']


def test_get_checked_media_path(test_directory, outside):
    assert get_checked_media_path('') == test_directory
    assert get_checked_media_path('.') == test_directory
    assert get_checked_media_path('videos/foo.mp4') == test_directory / 'videos/foo.mp4'
    assert get_checked_media_path('videos/../foo.mp4') == test_directory / 'foo.mp4'
    assert get_checked_media_path(test_directory / 'videos') == test_directory / 'videos'
    assert get_checked_media_path(str(test_directory / 'videos/')) == test_directory / 'videos'

    for bad in spellings(test_directory, outside / 'file.txt') + ['..', '/', '//etc', 'a/../..', 'foo\0bar',
                                                                  f'{test_directory}-other/file']:
        with pytest.raises(InvalidFile):
            get_checked_media_path(bad)
    for bad in ('', '.', 'a/..', str(test_directory)):
        with pytest.raises(InvalidFile):
            get_checked_media_path(bad, allow_media_directory=False)


@pytest.mark.asyncio
async def test_delete_outside(async_client, test_directory, make_files_structure, outside):
    make_files_structure(['inside/foo.txt'])
    for target in (outside / 'file.txt', outside / 'dir'):
        for path in spellings(test_directory, target):
            body = dict(paths=['inside/foo.txt', path])
            request, response = await async_client.post('/api/files/delete', content=json.dumps(body))
            assert response.status_code == HTTPStatus.BAD_REQUEST, path
            with pytest.raises(InvalidFile):
                await lib.delete(path)
    assert (outside / 'file.txt').read_text() == 'keep me'
    assert (outside / 'dir/nested.txt').read_text() == 'keep me too'
    # Nothing is deleted when any path is refused.
    assert (test_directory / 'inside/foo.txt').is_file()


@pytest.mark.asyncio
async def test_refresh_outside(async_client, test_directory, outside):
    for path in spellings(test_directory, outside / 'dir'):
        with mock.patch('wrolpi.files.worker.file_worker.queue_refresh') as mock_queue_refresh:
            request, response = await async_client.post('/api/files/refresh', content=json.dumps(dict(paths=[path])))
            assert response.status_code == HTTPStatus.BAD_REQUEST, path
            mock_queue_refresh.assert_not_called()


@pytest.mark.asyncio
async def test_create_directory_outside(async_client, test_directory, outside):
    for path in spellings(test_directory, outside / 'new'):
        request, response = await async_client.post('/api/files/directory', content=json.dumps(dict(path=path)))
        assert response.status_code == HTTPStatus.BAD_REQUEST, path
    assert not (outside / 'new').exists()


@pytest.mark.asyncio
async def test_move_outside(async_client, test_directory, make_files_structure, outside):
    make_files_structure(['inside/foo.txt', 'dest/'])
    with mock.patch('wrolpi.files.api.file_worker.queue_move') as mock_queue_move:
        for path in spellings(test_directory, outside / 'file.txt'):
            body = dict(paths=[path], destination='dest')
            request, response = await async_client.post('/api/files/move', content=json.dumps(body))
            assert response.status_code == HTTPStatus.BAD_REQUEST, path
        for path in spellings(test_directory, outside / 'dir'):
            body = dict(paths=['inside/foo.txt'], destination=path)
            request, response = await async_client.post('/api/files/move', content=json.dumps(body))
            assert response.status_code == HTTPStatus.BAD_REQUEST, path
        mock_queue_move.assert_not_called()


@pytest.mark.asyncio
async def test_rename_outside(async_client, test_directory, outside):
    for path in spellings(test_directory, outside / 'file.txt'):
        body = dict(path=path, new_name='renamed.txt')
        request, response = await async_client.post('/api/files/rename', content=json.dumps(body))
        assert response.status_code == HTTPStatus.BAD_REQUEST, path
    assert (outside / 'file.txt').is_file()
    assert not (outside / 'renamed.txt').exists()


@pytest.mark.asyncio
async def test_upload_outside(async_client, test_directory, make_files_structure, make_multipart_form, outside):
    make_files_structure(['inside/'])
    headers = {'Content-Type': 'multipart/form-data; boundary=-----------------------------sanic'}

    async def upload(destination: str, filename: str, mkdir: str = 'false'):
        forms = [
            dict(name='chunkNumber', value='0'),
            dict(name='filename', value=filename),
            dict(name='totalChunks', value='0'),
            dict(name='destination', value=destination),
            dict(name='mkdir', value=mkdir),
            dict(name='overwrite', value='true'),
            dict(name='chunkSize', value='3'),
            dict(name='chunk', value='foo', filename='chunk')
        ]
        request, response = await async_client.post('/api/files/upload', content=make_multipart_form(forms),
                                                    headers=headers)
        return response

    # The destination is outside.
    for destination in spellings(test_directory, outside / 'dir'):
        response = await upload(destination, 'new.txt')
        assert response.status_code in (HTTPStatus.BAD_REQUEST, HTTPStatus.NOT_FOUND), destination
    # A new destination is not created outside.
    for destination in spellings(test_directory, outside / 'made'):
        response = await upload(destination, 'new.txt', mkdir='true')
        assert response.status_code in (HTTPStatus.BAD_REQUEST, HTTPStatus.NOT_FOUND), destination
    # The file name leads outside.
    for filename in (os.path.relpath(outside / 'dir/new.txt', test_directory / 'inside'),
                     os.path.relpath(outside / 'file.txt', test_directory / 'inside'),
                     f'/{os.path.relpath(outside / "new/new.txt", test_directory / "inside")}'):
        response = await upload('inside', filename)
        assert response.status_code == HTTPStatus.BAD_REQUEST, filename

    assert not (outside / 'made').exists()
    assert not (outside / 'new').exists()
    assert not (outside / 'dir/new.txt').exists()
    assert (outside / 'file.txt').read_text() == 'keep me'

    # A file name may still name directories inside the media directory.
    response = await upload('inside', 'a/../b/new.txt')
    assert response.status_code == HTTPStatus.CREATED
    assert (test_directory / 'inside/b/new.txt').read_text() == 'foo'


@pytest.mark.asyncio
async def test_read_outside(async_client, test_directory, make_files_structure, outside):
    make_files_structure(['inside/foo.txt'])
    for path in spellings(test_directory, outside / 'file.txt'):
        body = dict(file=path, skip_tracking=True)
        request, response = await async_client.post('/api/files/file', content=json.dumps(body))
        assert response.status_code == HTTPStatus.BAD_REQUEST, path

    for path in spellings(test_directory, outside):
        request, response = await async_client.post('/api/files/', content=json.dumps(dict(directories=[path])))
        assert response.status_code == HTTPStatus.BAD_REQUEST, path
        assert 'nested.txt' not in response.text and 'file.txt' not in response.text

        for search in (path, f'{path}/', f'{path}/di'):
            body = dict(path=search)
            request, response = await async_client.post('/api/files/search_directories', content=json.dumps(body))
            assert response.status_code == HTTPStatus.OK
            assert response.json['directories'] == [], search
            assert response.json['is_dir'] is False, search

        request, response = await async_client.post('/api/files/bulk_tag/preview',
                                                    content=json.dumps(dict(paths=[path])))
        assert response.status_code == HTTPStatus.BAD_REQUEST, path
        with mock.patch('wrolpi.api_utils.api_app.shared_ctx.bulk_tag_queue') as mock_queue:
            body = dict(paths=[path], add_tag_names=['one'], remove_tag_names=[])
            request, response = await async_client.post('/api/files/bulk_tag/apply', content=json.dumps(body))
            assert response.status_code == HTTPStatus.BAD_REQUEST, path
            mock_queue.put.assert_not_called()


@pytest.mark.asyncio
async def test_archive_outside(async_client, test_directory, outside):
    for path in spellings(test_directory, outside / 'archive.zip'):
        request, response = await async_client.post('/api/files/zip/contents', content=json.dumps(dict(path=path)))
        assert response.status_code == HTTPStatus.BAD_REQUEST, path
        assert 'member.txt' not in response.text
        request, response = await async_client.get('/api/files/zip/download',
                                                   params=dict(path=path, member='member.txt'))
        assert response.status_code == HTTPStatus.BAD_REQUEST, path
        assert b'secret' not in response.content
