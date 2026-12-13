#! /usr/bin/env python3
"""Check the sha256 sums recorded in the metadata JSON (.info.json or .readability.json) of every FileGroup in the
given paths.

Reads every file, and reports:
    MISMATCH          the file's sha256 is not the one recorded (corrupt, or changed since it was recorded)
    MISSING SUM       the file has no recorded sum (record it with scripts/write_file_group_sha256.py)
    NO METADATA JSON  the file has no recorded sum, and its group has no metadata JSON to record one in
    MISSING FILE      a sum is recorded for a file that is gone, or is no longer a regular file (a broken link)

Exits 1 when anything is reported (including a path that does not exist, or a directory that cannot be read), 0 when
every file matches its sum.  Directories file refresh never indexes (tags/, playlists/, ...) are skipped.

Usage:
    python3 scripts/verify_file_group_sha256.py videos/Homesteading/maineprepper
    python3 scripts/verify_file_group_sha256.py --verbose /media/wrolpi/archive

A relative path that does not exist in the current directory is read from the media directory.
"""
import argparse
import os
import sys
from typing import List

sys.path.append(os.getcwd())
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from wrolpi.files.lib import sha256_files, split_path_stem_and_suffix
from write_file_group_sha256 import FileGroupFiles, find_file_groups, resolve_path

MISMATCH = 'MISMATCH'
MISSING_SUM = 'MISSING SUM'
NO_METADATA_JSON = 'NO METADATA JSON'
MISSING_FILE = 'MISSING FILE'


def verify_group(group: FileGroupFiles) -> List[tuple]:
    """(problem, path) of each of the group's files that does not match a recorded sum."""
    paths = group.hashable_paths
    if not group.metadata_json:
        return [(NO_METADATA_JSON, i) for i in paths]

    recorded = group.recorded_sums()
    by_suffix = {split_path_stem_and_suffix(i)[1]: i for i in paths}

    problems = [(MISSING_SUM, i) for suffix, i in by_suffix.items() if suffix not in recorded]
    to_check = [i for suffix, i in by_suffix.items() if suffix in recorded]
    sums = sha256_files(to_check)
    for path in to_check:
        if path not in sums:
            # sha256_files skips a file that is no longer a regular file (deleted, a broken link).
            problems.append((MISSING_FILE, path))
        elif sums[path][1] != recorded[split_path_stem_and_suffix(path)[1]]:
            problems.append((MISMATCH, path))
    stem = split_path_stem_and_suffix(group.metadata_json, full=True)[0]
    problems.extend((MISSING_FILE, f'{stem}{i}') for i in recorded if i not in by_suffix)
    return sorted(problems, key=lambda i: (i[0], str(i[1])))


def main(args: List[str] = None) -> int:
    parser = argparse.ArgumentParser(description='Check the sha256 sums recorded in FileGroup metadata JSON.')
    parser.add_argument('paths', nargs='+', help='Directories (searched recursively) or files')
    parser.add_argument('--verbose', action='store_true', help='Also print each file group that matches')
    args = parser.parse_args(args)

    groups = ok = files = 0
    counts = {MISMATCH: 0, MISSING_SUM: 0, NO_METADATA_JSON: 0, MISSING_FILE: 0, 'ERROR': 0}
    errors = list()
    for group in find_file_groups((resolve_path(i) for i in args.paths), errors):
        groups += 1
        try:
            problems = verify_group(group)
        except Exception as e:
            counts['ERROR'] += 1
            print(f'ERROR {group}: {e}', flush=True)
            continue
        files += len(group.hashable_paths)
        for problem, path in problems:
            counts[problem] += 1
            print(f'{problem}: {path}', flush=True)
        if not problems:
            ok += 1
            if args.verbose:
                print(f'OK: {group}', flush=True)

    counts['ERROR'] += len(errors)
    summary = ', '.join(f'{count} {name.lower()}' for name, count in counts.items())
    print(f'Checked {files} file(s) of {groups} file group(s): {ok} OK; {summary}')
    return 1 if any(counts.values()) else 0


if __name__ == '__main__':
    sys.exit(main())
