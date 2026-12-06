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
from wrolpi.api_utils import api_app
from wrolpi.common import logger, wrol_mode_enabled
from wrolpi.dates import now
from wrolpi.db import get_db_file, get_db_session
from wrolpi.flags import WROLPiFlag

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
# The first check waits a while after the app starts, when the disk is busiest.
SUGGEST_CHECK_INTERVAL = 24 * 60 * 60
SUGGEST_FIRST_CHECK_DELAY = 60 * 60

# What came of the last attempt to vacuum (WROLPiFlag.vacuum_outcome).
VACUUMED = 'vacuumed'
DOWNLOADS_DID_NOT_STOP = 'downloads did not stop'
VACUUM_FAILED = 'failed'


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


def _measure(db_file: pathlib.Path) -> tuple[int, int]:
    """(pages, runs) of the sampled indexes.  Raises sqlite3.OperationalError when SQLite has no dbstat table."""
    conn = _connect(db_file)
    try:
        return index_scatter(conn, SAMPLED_INDEXES)
    finally:
        conn.close()


def scatter_score(db_file: pathlib.Path = None) -> Optional[float]:
    """Runs per page of the sampled indexes (see SCATTER_THRESHOLD), or None when they cannot be measured."""
    try:
        pages, runs = _measure(db_file or get_db_file())
    except sqlite3.OperationalError:
        return None
    return runs / pages if pages else None


def vacuum_skip_reason(db_file: pathlib.Path = None) -> Optional[str]:
    """Why the database should not be vacuumed now, or None."""
    db_file = db_file or get_db_file()
    try:
        pages, runs = _measure(db_file)
    except sqlite3.OperationalError as e:
        # SQLite built without the dbstat table.
        return f'Cannot measure index scatter: {e}'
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


def record_vacuum_attempt(outcome: str, score_before: Optional[float], score_after: Optional[float]):
    """Remember what came of a global refresh's attempt to vacuum, and update the dashboard's flags from it."""
    with get_db_session(commit=True) as session:
        row = session.query(WROLPiFlag).filter_by(id=1).one_or_none()
        if not row:
            row = WROLPiFlag(id=1)
            session.add(row)
        row.vacuum_attempted_at = now()
        row.vacuum_outcome = outcome
        row.vacuum_score_before = score_before
        row.vacuum_score_after = score_after
    if outcome == VACUUMED and (score_after is None or score_after >= SCATTER_THRESHOLD):
        logger.error(f'VACUUM did not put the sampled indexes in order (score {score_after}); '
                     f'not suggesting another global refresh')
    _apply_last_attempt(outcome, score_after)


def _last_vacuum_attempt() -> tuple[Optional[str], Optional[float]]:
    """(outcome, score after) of the last attempt to vacuum, or (None, None) when there was none."""
    with get_db_session() as session:
        row = session.query(WROLPiFlag).filter_by(id=1).one_or_none()
        if not row:
            return None, None
        return row.vacuum_outcome, row.vacuum_score_after


def _apply_last_attempt(outcome: Optional[str], score_after: Optional[float]):
    """No global refresh is suggested after an attempt to vacuum: it put the indexes in order, or another refresh
    would not help until a later one does.  Tell the maintainer when the last attempt could not vacuum.  Logs
    nothing: the daily check re-applies the same attempt every day."""
    flags.db_vacuum_suggested.clear()
    if outcome in (DOWNLOADS_DID_NOT_STOP, VACUUM_FAILED):
        flags.db_vacuum_failed.set()
        return
    flags.db_vacuum_failed.clear()


async def suggest_vacuum_daily():
    """Once a day, set `db_vacuum_suggested` when a global refresh would vacuum the database, and clear it when it
    would not.  Waits for a later call while the files are refreshing or the database is being vacuumed."""
    next_check = api_app.shared_ctx.vacuum_suggest_next_check
    with next_check.get_lock():
        if not next_check.value:
            # The app just started.
            next_check.value = time.monotonic() + SUGGEST_FIRST_CHECK_DELAY
            return
        if time.monotonic() < next_check.value:
            return
        if wrol_mode_enabled() or not flags.refresh_complete.is_set() or flags.file_worker_busy.is_set() \
                or flags.db_vacuum_active.is_set():
            return
        next_check.value = time.monotonic() + SUGGEST_CHECK_INTERVAL
    if reason := await asyncio.to_thread(vacuum_skip_reason):
        logger.debug(f'Not suggesting a vacuum: {reason}')
        flags.db_vacuum_suggested.clear()
        flags.db_vacuum_failed.clear()
        return
    outcome, score_after = await asyncio.to_thread(_last_vacuum_attempt)
    if outcome is None or (outcome == VACUUMED and score_after is not None and score_after < SCATTER_THRESHOLD):
        # Never vacuumed, or scattered again since the last vacuum put the indexes in order.
        logger.warning('The database indexes have scattered; a global refresh will vacuum the database')
        flags.db_vacuum_suggested.set()
        flags.db_vacuum_failed.clear()
    else:
        _apply_last_attempt(outcome, score_after)
