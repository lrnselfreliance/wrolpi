"""Tests for scripts/write_file_group_sha256.py and scripts/verify_file_group_sha256.py."""
import hashlib
import importlib
import json
import sys

from wrolpi.vars import PROJECT_DIR

sys.path.insert(0, str(PROJECT_DIR / 'scripts'))
write_file_group_sha256 = importlib.import_module('write_file_group_sha256')
verify_file_group_sha256 = importlib.import_module('verify_file_group_sha256')


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_video(directory, stem: str, info: dict = None):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f'{stem}.mp4').write_bytes(b'video ' + stem.encode())
    (directory / f'{stem}.jpg').write_bytes(b'poster ' + stem.encode())
    (directory / f'{stem}.en.vtt').write_bytes(b'subtitles ' + stem.encode())
    (directory / f'{stem}.info.json').write_text(json.dumps(info or {'title': stem}))


def make_archive(directory, stem: str):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f'{stem}.html').write_bytes(b'singlefile ' + stem.encode())
    (directory / f'{stem}.readability.html').write_bytes(b'readability ' + stem.encode())
    (directory / f'{stem}.readability.txt').write_bytes(b'text ' + stem.encode())
    (directory / f'{stem}.readability.json').write_text(json.dumps({'url': 'https://example.com'}))


def read_json(path) -> dict:
    return json.loads(path.read_text())


def test_write_sums(test_directory, capsys):
    """Videos and archives without sums get a wrolpi.sha256 section; other keys of the JSON are kept."""
    channel = test_directory / 'videos/Homesteading/channel'
    make_video(channel, 'one')
    make_video(channel / 'nested', 'two', {'title': 'two', 'wrolpi': {'title': 'My title'}})
    make_archive(test_directory / 'archive/example.com', 'page')
    # No metadata JSON: nowhere to record sums.
    (test_directory / 'archive/notes.txt').write_text('notes')

    # Relative paths are read from the media directory.
    assert write_file_group_sha256.main(['videos/Homesteading/channel', 'archive']) == 0

    one = read_json(channel / 'one.info.json')
    assert one['title'] == 'one'
    assert one['wrolpi']['sha256'] == {
        '.mp4': sha256(b'video one'),
        '.jpg': sha256(b'poster one'),
        '.en.vtt': sha256(b'subtitles one'),
    }
    two = read_json(channel / 'nested/two.info.json')
    assert two['wrolpi']['title'] == 'My title'
    assert two['wrolpi']['sha256']['.mp4'] == sha256(b'video two')

    page = read_json(test_directory / 'archive/example.com/page.readability.json')
    assert page['url'] == 'https://example.com'
    assert page['wrolpi']['sha256'] == {
        '.html': sha256(b'singlefile page'),
        '.readability.html': sha256(b'readability page'),
        '.readability.txt': sha256(b'text page'),
    }
    assert 'Updated 3 of 4 file group(s), 9 file(s) hashed, 1 without metadata JSON skipped' \
           in capsys.readouterr().out

    # Nothing is hashed again.
    assert write_file_group_sha256.main([str(test_directory)]) == 0
    assert 'Updated 0 of 4 file group(s), 0 file(s) hashed' in capsys.readouterr().out


def test_write_prefers_info_json(test_directory):
    """Like FileGroup.metadata_json_path, the .info.json is used over the .readability.json."""
    make_archive(test_directory, 'page')
    (test_directory / 'page.info.json').write_text('{}')

    assert write_file_group_sha256.main([str(test_directory)]) == 0
    assert '.html' in read_json(test_directory / 'page.info.json')['wrolpi']['sha256']
    assert 'wrolpi' not in read_json(test_directory / 'page.readability.json')


def test_write_keeps_recorded_sums(test_directory):
    """A recorded sum is never replaced (unless forced), so a changed file is still caught; new files are added."""
    make_video(test_directory, 'one', {'wrolpi': {'sha256': {'.mp4': 'old'}}})

    assert write_file_group_sha256.main([str(test_directory)]) == 0
    sums = read_json(test_directory / 'one.info.json')['wrolpi']['sha256']
    assert sums['.mp4'] == 'old'
    assert sums['.jpg'] == sha256(b'poster one')

    assert write_file_group_sha256.main(['--force', str(test_directory)]) == 0
    assert read_json(test_directory / 'one.info.json')['wrolpi']['sha256']['.mp4'] == sha256(b'video one')


def test_write_dry_run_and_downloading(test_directory, capsys):
    make_video(test_directory, 'one')
    make_video(test_directory, 'two')
    (test_directory / 'two.mp4.part').write_bytes(b'partial')

    assert write_file_group_sha256.main(['--dry-run', str(test_directory)]) == 0
    assert 'wrolpi' not in read_json(test_directory / 'one.info.json')
    captured = capsys.readouterr()
    assert 'Would update 1 of 1 file group(s), 3 file(s) hashed' in captured.out
    assert 'still downloading' in captured.err

    assert write_file_group_sha256.main([str(test_directory)]) == 0
    assert 'wrolpi' in read_json(test_directory / 'one.info.json')
    assert 'wrolpi' not in read_json(test_directory / 'two.info.json')


def test_verify(test_directory, capsys):
    make_video(test_directory, 'good')
    make_archive(test_directory, 'page')
    make_video(test_directory, 'corrupt')
    make_video(test_directory, 'unsummed')
    (test_directory / 'notes.txt').write_text('notes')
    write_file_group_sha256.main([str(test_directory / i) for i in ('good.mp4', 'page.html', 'corrupt.mp4')])
    capsys.readouterr()

    assert verify_file_group_sha256.main([str(test_directory / 'good.mp4'), str(test_directory / 'page.html')]) == 0
    assert '2 OK' in capsys.readouterr().out

    (test_directory / 'corrupt.mp4').write_bytes(b'bit rot')
    (test_directory / 'corrupt.jpg').unlink()
    (test_directory / 'corrupt.png').write_bytes(b'new poster')
    (test_directory / 'page.readability.txt').write_bytes(b'changed')

    assert verify_file_group_sha256.main([str(test_directory)]) == 1
    out = capsys.readouterr().out
    assert f'MISMATCH: {test_directory}/corrupt.mp4' in out
    assert f'MISMATCH: {test_directory}/page.readability.txt' in out
    assert f'MISSING FILE: {test_directory}/corrupt.jpg' in out
    assert f'MISSING SUM: {test_directory}/corrupt.png' in out
    for suffix in ('.mp4', '.jpg', '.en.vtt'):
        assert f'MISSING SUM: {test_directory}/unsummed{suffix}' in out
    assert f'NO METADATA JSON: {test_directory}/notes.txt' in out
    assert 'good' not in out
    assert '1 OK; 2 mismatch, 4 missing sum, 1 no metadata json, 1 missing file, 0 error' in out
