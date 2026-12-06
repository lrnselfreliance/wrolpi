import os
import pathlib
import random
import sqlite3
from collections import namedtuple
from unittest import mock

import pytest

from wrolpi import db_vacuum
from wrolpi.db_vacuum import index_scatter, vacuum_database, vacuum_skip_reason

DiskUsage = namedtuple('DiskUsage', ['total', 'used', 'free'])


@pytest.fixture
def scattered_db(tmp_path) -> pathlib.Path:
    """A WAL database whose two indexes were grown together, so their pages alternate through the file."""
    db_file = tmp_path / 'scattered.db'
    conn = sqlite3.connect(db_file, isolation_level=None)
    conn.execute('PRAGMA journal_mode=WAL')
    conn.execute('CREATE TABLE a (value TEXT)')
    conn.execute('CREATE TABLE b (value TEXT)')
    conn.execute('CREATE INDEX a_idx ON a (value)')
    conn.execute('CREATE INDEX b_idx ON b (value)')
    rand = random.Random(0)
    conn.execute('BEGIN')
    for _ in range(20_000):
        conn.execute('INSERT INTO a VALUES (?)', (f'{rand.random():.12f}',))
        conn.execute('INSERT INTO b VALUES (?)', (f'{rand.random():.12f}',))
    conn.execute('COMMIT')
    conn.close()
    return db_file


@pytest.fixture
def sample_test_indexes():
    with mock.patch.object(db_vacuum, 'SAMPLED_INDEXES', ('a_idx', 'b_idx', 'no_such_idx')):
        yield


def scatter(db_file: pathlib.Path) -> tuple[int, int]:
    conn = sqlite3.connect(db_file)
    try:
        return index_scatter(conn, ('a_idx', 'b_idx'))
    finally:
        conn.close()


def test_index_scatter(scattered_db):
    """Indexes grown together are stored in about as many runs as pages; VACUUM stores each in a few runs."""
    pages, runs = scatter(scattered_db)
    assert pages > 200
    assert runs / pages > 0.5

    conn = sqlite3.connect(scattered_db, isolation_level=None)
    conn.execute('VACUUM')
    conn.close()

    vacuumed_pages, vacuumed_runs = scatter(scattered_db)
    assert vacuumed_pages <= pages
    assert vacuumed_runs / vacuumed_pages < 0.1


def test_vacuum_skip_reason(scattered_db, sample_test_indexes):
    plenty = DiskUsage(0, 0, 100 * 1024 ** 3)
    with mock.patch('wrolpi.db_vacuum.shutil.disk_usage', return_value=plenty):
        assert vacuum_skip_reason(scattered_db) is None

    # The copy and the WAL need twice the database's size, plus a margin.
    size = scattered_db.stat().st_size
    short = DiskUsage(0, 0, size * 2 + db_vacuum.MIN_FREE_BYTES - 1)
    with mock.patch('wrolpi.db_vacuum.shutil.disk_usage', return_value=short):
        assert vacuum_skip_reason(scattered_db).startswith('Not enough free space')

    with mock.patch.object(db_vacuum, 'MIN_SAMPLED_PAGES', 1_000_000):
        assert vacuum_skip_reason(scattered_db).startswith('The sampled indexes are small')

    with mock.patch('wrolpi.db_vacuum.index_scatter', side_effect=sqlite3.OperationalError('no such table: dbstat')):
        assert vacuum_skip_reason(scattered_db).startswith('Cannot measure index scatter')

    with mock.patch('wrolpi.db_vacuum.shutil.disk_usage', return_value=plenty):
        vacuum_database(scattered_db)
        assert vacuum_skip_reason(scattered_db).startswith('The sampled indexes are in order')


def test_vacuum_database(scattered_db):
    """VACUUM stores the indexes in order, keeps the rows, empties the WAL and leaves no temporary directory."""
    os.environ.pop('SQLITE_TMPDIR', None)
    temp_directory = scattered_db.parent / db_vacuum.TEMP_DIRECTORY_NAME
    seen = dict()
    real_connect = db_vacuum._connect

    def connect(db_file):
        # The temporary copy goes beside the database while the VACUUM runs.
        seen['SQLITE_TMPDIR'] = os.environ.get('SQLITE_TMPDIR')
        seen['exists'] = temp_directory.is_dir()
        return real_connect(db_file)

    with mock.patch('wrolpi.db_vacuum._connect', connect):
        vacuum_database(scattered_db)

    assert seen == {'SQLITE_TMPDIR': str(temp_directory), 'exists': True}
    assert 'SQLITE_TMPDIR' not in os.environ
    assert not temp_directory.exists()

    pages, runs = scatter(scattered_db)
    assert runs / pages < 0.1
    conn = sqlite3.connect(scattered_db)
    assert conn.execute('SELECT COUNT(*) FROM a').fetchone()[0] == 20_000
    assert conn.execute('SELECT COUNT(*) FROM b').fetchone()[0] == 20_000
    assert conn.execute('PRAGMA journal_mode').fetchone()[0] == 'wal'
    conn.close()
    wal = scattered_db.with_name(scattered_db.name + '-wal')
    assert not wal.exists() or wal.stat().st_size == 0


@pytest.mark.asyncio
async def test_suggest_vacuum_daily(async_client, flags_lock, monkeypatch):
    """The check runs once a day, not while the files are refreshing, and sets or clears the suggestion."""
    from wrolpi import flags
    flags.refresh_complete.set()
    flags.db_vacuum_suggested.clear()
    with mock.patch.object(db_vacuum, 'vacuum_skip_reason', return_value=None) as skip_reason:
        # Not due yet (the first check waits after startup).
        with mock.patch.object(db_vacuum, '_next_suggest_check', db_vacuum.time.monotonic() + 60):
            await db_vacuum.suggest_vacuum_daily()
        skip_reason.assert_not_called()

        monkeypatch.setattr(db_vacuum, '_next_suggest_check', 0)
        # Due, but the files are refreshing: check later.
        flags.file_worker_busy.set()
        try:
            await db_vacuum.suggest_vacuum_daily()
        finally:
            flags.file_worker_busy.clear()
        skip_reason.assert_not_called()

        await db_vacuum.suggest_vacuum_daily()
        skip_reason.assert_called_once()
        assert flags.db_vacuum_suggested.is_set() is True
        assert db_vacuum._next_suggest_check >= db_vacuum.time.monotonic() + db_vacuum.SUGGEST_CHECK_INTERVAL - 60

        # Checked once a day.
        await db_vacuum.suggest_vacuum_daily()
        skip_reason.assert_called_once()

    monkeypatch.setattr(db_vacuum, '_next_suggest_check', 0)
    with mock.patch.object(db_vacuum, 'vacuum_skip_reason', return_value='The sampled indexes are in order'):
        await db_vacuum.suggest_vacuum_daily()
    assert flags.db_vacuum_suggested.is_set() is False
