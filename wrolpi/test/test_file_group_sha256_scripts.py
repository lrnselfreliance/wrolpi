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


def test_verify_broken_link(test_directory, capsys):
    """A recorded file that is no longer a regular file is reported, never counted OK."""
    make_video(test_directory, 'clip')
    write_file_group_sha256.main([str(test_directory)])
    (test_directory / 'clip.jpg').unlink()
    (test_directory / 'clip.jpg').symlink_to(test_directory / 'does-not-exist.jpg')
    capsys.readouterr()

    assert verify_file_group_sha256.main([str(test_directory)]) == 1
    out = capsys.readouterr().out
    assert f'MISSING FILE: {test_directory}/clip.jpg' in out
    assert '0 OK' in out


def test_write_force_keeps_unhashable_sum(test_directory, capsys):
    """--force does not drop the sum of a file it cannot hash, and the run fails."""
    make_video(test_directory, 'clip')
    write_file_group_sha256.main([str(test_directory)])
    (test_directory / 'clip.jpg').unlink()
    (test_directory / 'clip.jpg').symlink_to(test_directory / 'does-not-exist.jpg')
    capsys.readouterr()

    assert write_file_group_sha256.main(['--force', str(test_directory)]) == 1
    assert read_json(test_directory / 'clip.info.json')['wrolpi']['sha256']['.jpg'] == sha256(b'poster clip')
    assert f'cannot hash (not a regular file): {test_directory}/clip.jpg' in capsys.readouterr().err


def test_missing_path_fails(test_directory, capsys):
    missing = str(test_directory / 'typo')
    assert write_file_group_sha256.main([missing]) == 1
    assert verify_file_group_sha256.main([missing]) == 1
    assert '1 error' in capsys.readouterr().out


def test_part_names(test_directory):
    """A .part file that is not a yt-dlp download does not abort the walk."""
    make_video(test_directory, 'clip')
    for name in ('notes.part', 'file.tar.gz.part', 'clip.description.part'):
        (test_directory / name).write_text('partial')
    make_video(test_directory, 'other')

    assert write_file_group_sha256.main([str(test_directory)]) == 0
    assert write_file_group_sha256.main([str(test_directory / 'other.mp4')]) == 0
    assert 'wrolpi' in read_json(test_directory / 'other.info.json')
    # The .part file is part of clip's group, so it is still downloading.
    assert 'wrolpi' not in read_json(test_directory / 'clip.info.json')


def test_ignored_directories(test_directory, capsys):
    """tags/ and playlists/ hold hardlinks of FileGroups, not FileGroups of their own; they are never walked."""
    channel = test_directory / 'videos/channel'
    make_video(channel, 'clip')
    for directory in ('tags/Good', 'playlists/Mine'):
        (test_directory / directory).mkdir(parents=True)
        (test_directory / directory / 'clip.info.json').hardlink_to(channel / 'clip.info.json')
        (test_directory / directory / 'clip.mp4').hardlink_to(channel / 'clip.mp4')

    assert write_file_group_sha256.main([str(test_directory)]) == 0
    # The hardlinks are not groups of their own: one group is written, once.
    assert 'Updated 1 of 1 file group(s), 3 file(s) hashed' in capsys.readouterr().out
    assert 'wrolpi' in read_json(channel / 'clip.info.json')

    # Asking for an ignored directory is an error, not a silent success.
    assert write_file_group_sha256.main(['tags']) == 1
    assert verify_file_group_sha256.main(['playlists']) == 1


def test_write_relinks_tags_and_playlists(test_directory):
    """The rewritten metadata JSON's hardlinks in tags/ and playlists/ point at the new file, not a stale copy."""
    channel = test_directory / 'videos/channel'
    make_video(channel, 'clip')
    links = [test_directory / 'tags/Good/clip.info.json', test_directory / 'playlists/Mine/0001_clip.info.json']
    for link in links:
        link.parent.mkdir(parents=True)
        link.hardlink_to(channel / 'clip.info.json')

    assert write_file_group_sha256.main([str(channel)]) == 0
    info_json = channel / 'clip.info.json'
    assert info_json.stat().st_nlink == 3
    for link in links:
        assert link.stat().st_ino == info_json.stat().st_ino, f'{link} is a stale copy'
        assert 'sha256' in read_json(link)['wrolpi']
