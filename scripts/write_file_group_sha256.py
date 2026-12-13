#! /usr/bin/env python3
"""Record the sha256 of each file of every FileGroup in the given paths, in the group's metadata JSON.

A FileGroup is the files in one directory sharing a stem (a video with its poster and subtitles, an archive with its
readability files).  Its metadata JSON is its .info.json (videos), otherwise its .readability.json (archives), the same
file a download records its sums in.  The sums go in the JSON's `wrolpi.sha256` section, keyed by suffix
({".mp4": "<hex>", ".jpg": "<hex>"}).  A group with no metadata JSON has nowhere to keep sums and is skipped.

A file that already has a sum keeps it; only files without one are hashed, so a file that changed since its sum was
recorded is not silently re-blessed (use --force for that).  A file that cannot be hashed keeps any sum it had.

Directories file refresh never indexes (config/, tags/, playlists/, repos/, and the ignored directories of
wrolpi.yaml) are skipped: they hold hardlinks to, or are not, FileGroups.  Writing a metadata JSON gives it a new
inode, so its hardlinks in the tags and playlists directories are re-linked to the new file.

Exits 1 when a path does not exist, a directory cannot be read, or a file cannot be hashed or recorded.

Check the sums with scripts/verify_file_group_sha256.py.

Usage:
    python3 scripts/write_file_group_sha256.py videos/Homesteading/maineprepper
    python3 scripts/write_file_group_sha256.py --dry-run /media/wrolpi/archive
    python3 scripts/write_file_group_sha256.py --force /media/wrolpi/videos/some_channel

A relative path that does not exist in the current directory is read from the media directory.
"""
import argparse
import json
import os
import pathlib
import sys
from collections import defaultdict
from typing import Dict, Generator, Iterable, List, Optional, Set, Tuple

sys.path.append(os.getcwd())

from modules.repos.lib import repos_destination_root
from wrolpi.collections.sync import get_playlists_directory
from wrolpi.common import get_media_directory, get_wrolpi_config, replace_file
from wrolpi.files.lib import METADATA_JSON_SUFFIXES, get_special_directories, sha256_by_suffix, sha256_files, \
    split_path_stem_and_suffix
from wrolpi.tags import get_tags_directory

PART_SUFFIX = '.part'


class FileGroupFiles:
    """The files in one directory sharing a stem."""

    def __init__(self, paths: List[pathlib.Path]):
        self.paths = sorted(paths)

    @property
    def metadata_json(self) -> Optional[pathlib.Path]:
        """The .info.json, otherwise the .readability.json (as FileGroup.metadata_json_path), or None."""
        for suffix in METADATA_JSON_SUFFIXES:
            if found := [i for i in self.paths if i.name.endswith(suffix)]:
                return found[0]
        return None

    @property
    def hashable_paths(self) -> List[pathlib.Path]:
        """Every file of the group but the metadata JSON, which holds the sums."""
        return [i for i in self.paths if not i.name.endswith(METADATA_JSON_SUFFIXES)]

    def read_metadata_json(self) -> dict:
        contents = json.loads(self.metadata_json.read_text())
        if not isinstance(contents, dict):
            raise ValueError(f'Not a JSON object: {self.metadata_json}')
        return contents

    def recorded_sums(self) -> Dict[str, str]:
        """The {suffix: sha256} recorded in the metadata JSON, empty if none."""
        if not self.metadata_json:
            return dict()
        wrolpi = self.read_metadata_json().get('wrolpi')
        sums = wrolpi.get('sha256') if isinstance(wrolpi, dict) else None
        return dict(sums) if isinstance(sums, dict) else dict()

    def __str__(self):
        return str(self.metadata_json or self.paths[0])


def resolve_path(path: str) -> pathlib.Path:
    """An absolute path, or a relative one from the current directory, falling back to the media directory."""
    path = pathlib.Path(path)
    if path.is_absolute() or path.exists():
        return path.absolute()
    return get_media_directory() / path


def get_stem(name: str) -> str:
    """The stem of a file name.  A .part name that is not a yt-dlp download (`notes.part`) is the stem of the name
    without .part."""
    try:
        return split_path_stem_and_suffix(name)[0]
    except AttributeError:
        # split_path_stem_and_suffix only parses yt-dlp .part names.
        return split_path_stem_and_suffix(name.removesuffix(PART_SUFFIX))[0]


def get_ignored_directories() -> Set[pathlib.Path]:
    """The directories file refresh never indexes: wrolpi.yaml's ignored directories (config/, tags/, ...), the
    playlists directory, and the repos root.  Read from wrolpi.yaml, writing nothing."""
    config = get_wrolpi_config().initialize()
    media_directory = get_media_directory()
    special = set(get_special_directories())
    names = [*config.ignored_directories, config.playlists_destination,
             repos_destination_root(config.repos_destination)]
    return {i for i in ((media_directory / name).resolve() for name in names if name) if i not in special}


def is_ignored(path: pathlib.Path, ignored: Set[pathlib.Path]) -> bool:
    path = path.resolve()
    return any(path == i or i in path.parents for i in ignored)


def directory_file_groups(directory: pathlib.Path, files: Iterable[str]) -> List[FileGroupFiles]:
    """The FileGroups among `files` of `directory`.  A group still downloading (any .part file) is skipped."""
    by_stem = defaultdict(list)
    for name in files:
        if name.startswith('.'):
            continue
        by_stem[get_stem(name)].append(directory / name)

    groups = list()
    for stem, paths in sorted(by_stem.items()):
        group = FileGroupFiles(paths)
        if any(i.name.endswith(PART_SUFFIX) for i in paths):
            print(f'SKIP (still downloading): {group}', file=sys.stderr)
            continue
        groups.append(group)
    return groups


def find_file_groups(paths: Iterable[pathlib.Path], errors: List[str]) -> Generator[FileGroupFiles, None, None]:
    """Every FileGroup in `paths`; a directory is searched recursively, a file finds its own group.  A path that does
    not exist, is in an ignored directory, or cannot be read is appended to `errors`."""
    ignored = get_ignored_directories()

    def error(message: str):
        errors.append(message)
        print(f'ERROR {message}', file=sys.stderr, flush=True)

    for path in paths:
        if not path.exists():
            error(f'Does not exist: {path}')
        elif is_ignored(path, ignored):
            error(f'In an ignored directory (tags, playlists, ...): {path}')
        elif path.is_dir():
            for directory, directories, files in os.walk(path, onerror=lambda e: error(f'Cannot read: {e}')):
                directory = pathlib.Path(directory)
                directories.sort()
                directories[:] = [i for i in directories
                                  if not i.startswith('.') and not is_ignored(directory / i, ignored)]
                yield from directory_file_groups(directory, files)
        else:
            stem = get_stem(path.name)
            files = [i.name for i in path.parent.iterdir() if i.is_file() and get_stem(i.name) == stem]
            yield from directory_file_groups(path.parent, files)


class LinkIndex:
    """The hardlinks in the tags and playlists directories, by inode.  The directories are read once, when a file
    with more than one link is first looked up."""

    def __init__(self):
        self._index: Optional[Dict[Tuple[int, int], List[pathlib.Path]]] = None

    def _build(self) -> Dict[Tuple[int, int], List[pathlib.Path]]:
        index = defaultdict(list)
        for directory in (get_tags_directory(), get_playlists_directory()):
            for parent, _, files in os.walk(directory):
                for name in files:
                    path = pathlib.Path(parent) / name
                    stat = path.lstat()
                    if stat.st_nlink > 1:
                        index[(stat.st_dev, stat.st_ino)].append(path)
        return index

    def links(self, path: pathlib.Path) -> List[pathlib.Path]:
        """The tags and playlists directory hardlinks of `path`."""
        stat = path.stat()
        if stat.st_nlink < 2:
            return list()
        if self._index is None:
            self._index = self._build()
        return list(self._index.get((stat.st_dev, stat.st_ino), list()))


def relink(source: pathlib.Path, links: List[pathlib.Path]):
    """Replace each of `links` with a hardlink to `source`."""
    for link in links:
        link.unlink()
        link.hardlink_to(source)


def write_group_sums(group: FileGroupFiles, force: bool = False, dry_run: bool = False,
                     link_index: LinkIndex = None) -> Tuple[int, int, List[pathlib.Path]]:
    """Hash the group's files that have no recorded sum (all of them when `force`), and record the sums in its
    metadata JSON.  Returns (files hashed, files already recorded, files that could not be hashed).  A file that
    could not be hashed keeps the sum it had, even when `force`."""
    contents = group.read_metadata_json()
    previous = group.recorded_sums()
    recorded = dict() if force else previous

    paths = group.hashable_paths
    missing = [i for i in paths if split_path_stem_and_suffix(i)[1] not in recorded]
    if not missing:
        return 0, len(paths), list()
    if dry_run:
        return len(missing), len(paths) - len(missing), list()

    # sha256_files skips a file that is no longer a regular file (deleted, a broken link).
    sums = sha256_files(missing)
    failed = [i for i in missing if i not in sums]
    computed = sha256_by_suffix(sums)
    if computed:
        kept = {k: v for k, v in previous.items() if k not in computed}
        wrolpi = contents.get('wrolpi') if isinstance(contents.get('wrolpi'), dict) else dict()
        wrolpi['sha256'] = kept | computed
        contents['wrolpi'] = wrolpi
        # replace_file writes a new inode; re-link the old file's hardlinks so they are not left as stale copies.
        links = (link_index or LinkIndex()).links(group.metadata_json)
        # Same format as FileGroup.replace_info_json and replace_readability_json.
        replace_file(group.metadata_json, json.dumps(contents, indent=2, sort_keys=True))
        relink(group.metadata_json, links)
    return len(computed), len(paths) - len(missing), failed


def main(args: List[str] = None) -> int:
    parser = argparse.ArgumentParser(description='Record the sha256 of FileGroup files in their metadata JSON.')
    parser.add_argument('paths', nargs='+', help='Directories (searched recursively) or files')
    parser.add_argument('--force', action='store_true', help='Re-hash every file, replacing any recorded sums')
    parser.add_argument('--dry-run', action='store_true', help='Report what would be hashed, write nothing')
    args = parser.parse_args(args)

    groups = written = hashed = no_json = 0
    errors = list()
    link_index = LinkIndex()
    for group in find_file_groups((resolve_path(i) for i in args.paths), errors):
        groups += 1
        if not group.metadata_json:
            no_json += 1
            continue
        try:
            new, existing, failed = write_group_sums(group, force=args.force, dry_run=args.dry_run,
                                                    link_index=link_index)
        except Exception as e:
            errors.append(str(group))
            print(f'ERROR {group}: {e}', file=sys.stderr)
            continue
        for path in failed:
            errors.append(str(path))
            print(f'ERROR cannot hash (not a regular file): {path}', file=sys.stderr)
        if new:
            written += 1
            hashed += new
            verb = 'would hash' if args.dry_run else 'hashed'
            print(f'{verb} {new} file(s), {existing} already recorded: {group}', flush=True)

    verb = 'Would update' if args.dry_run else 'Updated'
    print(f'{verb} {written} of {groups} file group(s), {hashed} file(s) hashed, '
          f'{no_json} without metadata JSON skipped, {len(errors)} error(s)')
    return 1 if errors else 0


if __name__ == '__main__':
    sys.exit(main())
