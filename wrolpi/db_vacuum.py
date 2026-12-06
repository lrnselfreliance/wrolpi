"""Rewrite (VACUUM) the database after a global refresh when its indexes have scattered across the file.

Rows are inserted and deleted for months (refreshes, downloads, moves), and each B-tree takes whatever page is free,
anywhere in the file.  An index that was written as one contiguous run ends up as hundreds of runs, and a cold read
of it costs one disk seek per run: cheap on an SSD, but seconds on a spinning disk.  VACUUM writes every table and
index again as contiguous runs.  It also rewrites the whole file, which wears an SD card or SSD for nothing when the
pages are still in order, so it runs only when a sample of the indexes the busiest pages read has scattered.
"""
import asyncio
import os
import pathlib
import shutil
import sqlite3
import time
from typing import Iterable, Optional

from wrolpi import flags
from wrolpi.common import logger, wrol_mode_enabled
from wrolpi.db import get_db_file

logger = logger.getChild(__name__)

# Small indexes that the busiest pages (search, statistics, the Videos page) read whole.  Small, so measuring them
# is cheap even when they have scattered.
SAMPLED_INDEXES = (
    'file_group_mimetype_idx',
    'file_group_effective_datetime_idx',
    'video_statistics_idx',
)
# Runs of consecutive pages per page, over all sampled indexes.  Near 0 when freshly written, near 1 when every page
# is its own disk seek.
SCATTER_THRESHOLD = 0.5
# A library this small is read from the cache; rewriting it is not worth the writes.
MIN_SAMPLED_PAGES = 100
# VACUUM writes a full copy of the database to a temporary file, then writes every page again through the WAL (or
# the rollback journal), so it may briefly need twice the database's size.  Leave this much free besides.
MIN_FREE_BYTES = 1024 ** 3
# VACUUM's temporary copy goes beside the database, on the media drive, never to a RAM-backed /tmp or the SD card.
TEMP_DIRECTORY_NAME = '.vacuum'
# The indexes are also measured once a day, so the maintainer can be told a global refresh would vacuum the database.
# The first check waits a while after startup, when the disk is busiest.
SUGGEST_CHECK_INTERVAL = 24 * 60 * 60
SUGGEST_FIRST_CHECK_DELAY = 60 * 60
_next_suggest_check = time.monotonic() + SUGGEST_FIRST_CHECK_DELAY


def index_scatter(conn: sqlite3.Connection, names: Iterable[str]) -> tuple[int, int]:
    """Count the pages of the named indexes, and the runs of consecutive page numbers they are stored in.

    Returns (pages, runs).  An index that does not exist counts nothing."""
    pages = runs = 0
    for name in names:
        previous = None
        for (page,) in conn.execute('SELECT pageno FROM dbstat WHERE name = ? ORDER BY pageno', (name,)):
            pages += 1
            if previous is None or page != previous + 1:
                runs += 1
            previous = page
    return pages, runs


def _connect(db_file: pathlib.Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_file, timeout=30, isolation_level=None)
    conn.execute('PRAGMA busy_timeout=30000')
    return conn


def vacuum_skip_reason(db_file: pathlib.Path = None) -> Optional[str]:
    """Why the database should not be vacuumed now, or None."""
    db_file = db_file or get_db_file()
    conn = _connect(db_file)
    try:
        pages, runs = index_scatter(conn, SAMPLED_INDEXES)
    except sqlite3.OperationalError as e:
        # SQLite built without the dbstat table.
        return f'Cannot measure index scatter: {e}'
    finally:
        conn.close()
    if pages < MIN_SAMPLED_PAGES:
        return f'The sampled indexes are small ({pages} pages)'
    if runs / pages < SCATTER_THRESHOLD:
        return f'The sampled indexes are in order ({runs} runs in {pages} pages)'

    size = db_file.stat().st_size
    free = shutil.disk_usage(db_file.parent).free
    if free < size * 2 + MIN_FREE_BYTES:
        return f'Not enough free space to rewrite the database ({runs} runs in {pages} pages)'
    return None


def vacuum_database(db_file: pathlib.Path = None):
    """VACUUM the database.  Blocks for minutes on a large library, and every writer waits for it
    (`busy_timeout`), so stop downloads first.  Check `vacuum_skip_reason` before calling this."""
    db_file = db_file or get_db_file()
    temp_directory = db_file.parent / TEMP_DIRECTORY_NAME
    temp_directory.mkdir(exist_ok=True)
    previous_temp = os.environ.get('SQLITE_TMPDIR')
    # SQLite reads SQLITE_TMPDIR each time it creates a temporary file.
    os.environ['SQLITE_TMPDIR'] = str(temp_directory)
    conn = _connect(db_file)
    try:
        # A temp_store of MEMORY would build the copy in RAM, which a Pi does not have.
        conn.execute('PRAGMA temp_store=FILE')
        logger.warning(f'Vacuuming the database {db_file}; writes wait until it finishes')
        conn.execute('VACUUM')
        # VACUUM wrote every page to the WAL; move them into the database and shrink the WAL.  Best effort: a
        # reader may still hold an older snapshot, and SQLite checkpoints again on its own.
        conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        logger.warning('Vacuumed the database')
    finally:
        conn.close()
        if previous_temp is None:
            os.environ.pop('SQLITE_TMPDIR', None)
        else:
            os.environ['SQLITE_TMPDIR'] = previous_temp
        shutil.rmtree(temp_directory, ignore_errors=True)


async def suggest_vacuum_daily():
    """Once a day, set `db_vacuum_suggested` when a global refresh would vacuum the database, and clear it when it
    would not.  Waits for a later call while the files are refreshing or the database is being vacuumed."""
    global _next_suggest_check
    if time.monotonic() < _next_suggest_check:
        return
    if wrol_mode_enabled() or not flags.refresh_complete.is_set() or flags.file_worker_busy.is_set() \
            or flags.db_vacuum_active.is_set():
        return
    _next_suggest_check = time.monotonic() + SUGGEST_CHECK_INTERVAL
    if reason := await asyncio.to_thread(vacuum_skip_reason):
        logger.debug(f'Not suggesting a vacuum: {reason}')
        flags.db_vacuum_suggested.clear()
    else:
        logger.warning('The database indexes have scattered; a global refresh will vacuum the database')
        flags.db_vacuum_suggested.set()
