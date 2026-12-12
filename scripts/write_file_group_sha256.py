#! /usr/bin/env python3
"""Record the sha256 of each file of every FileGroup in the given paths, in the group's metadata JSON.

A FileGroup is the files in one directory sharing a stem (a video with its poster and subtitles, an archive with its
readability files).  Its metadata JSON is its .info.json (videos), otherwise its .readability.json (archives), the same
file a download records its sums in.  The sums go in the JSON's `wrolpi.sha256` section, keyed by suffix
({".mp4": "<hex>", ".jpg": "<hex>"}).  A group with no metadata JSON has nowhere to keep sums and is skipped.

A file that already has a sum keeps it; only files without one are hashed, so a file that changed since its sum was
recorded is not silently re-blessed (use --force for that).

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
from typing import Dict, Generator, Iterable, List, Optional, Tuple

sys.path.append(os.getcwd())

from wrolpi.common import get_media_directory, replace_file
from wrolpi.files.lib import METADATA_JSON_SUFFIXES, sha256_by_suffix, sha256_files, split_path_stem_and_suffix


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


def directory_file_groups(directory: pathlib.Path, files: Iterable[str]) -> List[FileGroupFiles]:
    """The FileGroups among `files` of `directory`.  A group still downloading (any .part file) is skipped."""
    by_stem = defaultdict(list)
    for name in files:
        if name.startswith('.'):
            continue
        stem, _ = split_path_stem_and_suffix(name)
        by_stem[stem].append(directory / name)

    groups = list()
    for stem, paths in sorted(by_stem.items()):
        group = FileGroupFiles(paths)
        if any(i.name.endswith('.part') for i in paths):
            print(f'SKIP (still downloading): {group}', file=sys.stderr)
            continue
        groups.append(group)
    return groups


def find_file_groups(paths: Iterable[pathlib.Path]) -> Generator[FileGroupFiles, None, None]:
    """Every FileGroup in `paths`; a directory is searched recursively, a file finds its own group."""
    for path in paths:
        if path.is_dir():
            for directory, directories, files in os.walk(path):
                directories.sort()
                directories[:] = [i for i in directories if not i.startswith('.')]
                yield from directory_file_groups(pathlib.Path(directory), files)
        elif path.is_file():
            stem, _ = split_path_stem_and_suffix(path)
            files = [i.name for i in path.parent.iterdir()
                     if i.is_file() and split_path_stem_and_suffix(i)[0] == stem]
            yield from directory_file_groups(path.parent, files)
        else:
            print(f'Does not exist: {path}', file=sys.stderr)


def write_group_sums(group: FileGroupFiles, force: bool = False, dry_run: bool = False) -> Tuple[int, int]:
    """Hash the group's files that have no recorded sum (all of them when `force`), and record the sums in its
    metadata JSON.  Returns (files hashed, files already recorded)."""
    contents = group.read_metadata_json()
    recorded = dict() if force else group.recorded_sums()

    paths = group.hashable_paths
    missing = [i for i in paths if split_path_stem_and_suffix(i)[1] not in recorded]
    if not missing:
        return 0, len(paths)
    if dry_run:
        return len(missing), len(paths) - len(missing)

    computed = sha256_by_suffix(sha256_files(missing))
    wrolpi = contents.get('wrolpi') if isinstance(contents.get('wrolpi'), dict) else dict()
    wrolpi['sha256'] = recorded | computed
    contents['wrolpi'] = wrolpi
    # Same format as FileGroup.replace_info_json and replace_readability_json.
    replace_file(group.metadata_json, json.dumps(contents, indent=2, sort_keys=True))
    return len(computed), len(paths) - len(missing)


def main(args: List[str] = None) -> int:
    parser = argparse.ArgumentParser(description='Record the sha256 of FileGroup files in their metadata JSON.')
    parser.add_argument('paths', nargs='+', help='Directories (searched recursively) or files')
    parser.add_argument('--force', action='store_true', help='Re-hash every file, replacing any recorded sums')
    parser.add_argument('--dry-run', action='store_true', help='Report what would be hashed, write nothing')
    args = parser.parse_args(args)

    groups = written = hashed = no_json = errors = 0
    for group in find_file_groups(resolve_path(i) for i in args.paths):
        groups += 1
        if not group.metadata_json:
            no_json += 1
            continue
        try:
            new, existing = write_group_sums(group, force=args.force, dry_run=args.dry_run)
        except Exception as e:
            errors += 1
            print(f'ERROR {group}: {e}', file=sys.stderr)
            continue
        if new:
            written += 1
            hashed += new
            verb = 'would hash' if args.dry_run else 'hashed'
            print(f'{verb} {new} file(s), {existing} already recorded: {group}', flush=True)

    verb = 'Would update' if args.dry_run else 'Updated'
    print(f'{verb} {written} of {groups} file group(s), {hashed} file(s) hashed, '
          f'{no_json} without metadata JSON skipped, {errors} error(s)')
    return 1 if errors else 0


if __name__ == '__main__':
    sys.exit(main())
