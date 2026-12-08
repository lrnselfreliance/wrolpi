import asyncio
import logging
import pathlib
import sqlite3
from unittest import mock

import pytest
import sqlalchemy

from wrolpi.conftest import production_like_sessions, probe_write_lock_is_held, count_connections
from wrolpi.db import get_db_session, _configure_sqlite_connection, RequestDB, RequestSession, no_db_access, \
    UnexpectedQuery, serializer, create_wrolpi_engine
from wrolpi.tags import Tag


class _FakeCursor:
    """A minimal DBAPI cursor that records executed statements and simulates WAL rejection.

    A FAT/exFAT/NTFS drive rejects WAL either by raising `disk I/O error` (`fail_wal`) or by
    silently keeping the current rollback journal — `PRAGMA journal_mode` returns the mode SQLite
    actually selected, so a WAL request can return e.g. 'delete' without raising (`wal_returns`)."""

    def __init__(self, fail_wal: bool, wal_returns: str = 'wal'):
        self.fail_wal = fail_wal
        self.wal_returns = wal_returns
        self.executed = []
        self._last_row = None

    def execute(self, statement):
        if statement == 'PRAGMA journal_mode=WAL':
            if self.fail_wal:
                raise sqlite3.OperationalError('disk I/O error')
            self._last_row = (self.wal_returns,)
        elif statement.startswith('PRAGMA journal_mode='):
            self._last_row = (statement.split('=', 1)[1].lower(),)
        else:
            self._last_row = None
        self.executed.append(statement)

    def fetchone(self):
        return self._last_row

    def close(self):
        pass


class _FakeConnection:
    def __init__(self, fail_wal: bool, wal_returns: str = 'wal'):
        self._cursor = _FakeCursor(fail_wal, wal_returns)
        self.isolation_level = 'DEFERRED'

    def cursor(self):
        return self._cursor


def test_configure_connection_uses_wal_when_supported():
    """On a normal filesystem the connection is configured for WAL + synchronous=NORMAL."""
    conn = _FakeConnection(fail_wal=False)
    mode = _configure_sqlite_connection(conn)
    assert mode == 'WAL'
    assert conn.isolation_level is None
    assert 'PRAGMA journal_mode=WAL' in conn._cursor.executed
    assert 'PRAGMA synchronous=NORMAL' in conn._cursor.executed
    assert 'PRAGMA busy_timeout=30000' in conn._cursor.executed
    assert 'PRAGMA foreign_keys=ON' in conn._cursor.executed


def test_configure_connection_falls_back_to_rollback_journal_on_wal_failure():
    """When WAL raises `disk I/O error` (exFAT/FAT/NTFS), fall back to a crash-safe rollback journal.

    Regression test for the whole-API outage on 10.0.0.8: an exFAT media drive made
    `PRAGMA journal_mode=WAL` raise on every connection.  The connection must still come up, using
    a TRUNCATE rollback journal with synchronous=FULL (WROLPi is off-grid; power loss is expected)."""
    conn = _FakeConnection(fail_wal=True)
    mode = _configure_sqlite_connection(conn)
    assert mode == 'TRUNCATE'
    assert 'PRAGMA journal_mode=TRUNCATE' in conn._cursor.executed
    assert 'PRAGMA synchronous=FULL' in conn._cursor.executed
    # WAL's less-durable synchronous setting must NOT be applied on a rollback journal.
    assert 'PRAGMA synchronous=NORMAL' not in conn._cursor.executed
    # The connection is still fully configured.
    assert 'PRAGMA busy_timeout=30000' in conn._cursor.executed
    assert 'PRAGMA foreign_keys=ON' in conn._cursor.executed


def test_configure_connection_falls_back_when_wal_silently_refused():
    """SQLite can refuse WAL WITHOUT raising, returning the still-active rollback mode instead.

    The requested mode is not always the applied mode, so we must confirm `PRAGMA journal_mode`'s
    return value.  Here WAL 'succeeds' but reports 'delete'; that must trigger the durable fallback
    (TRUNCATE + synchronous=FULL), not cache WAL with the weaker synchronous=NORMAL."""
    conn = _FakeConnection(fail_wal=False, wal_returns='delete')
    mode = _configure_sqlite_connection(conn)
    assert mode == 'TRUNCATE'
    assert 'PRAGMA journal_mode=TRUNCATE' in conn._cursor.executed
    assert 'PRAGMA synchronous=FULL' in conn._cursor.executed
    assert 'PRAGMA synchronous=NORMAL' not in conn._cursor.executed


def test_configure_connection_does_not_reattempt_wal_once_ruled_out():
    """Once WAL is known-unavailable for an engine, later connections skip (and don't re-log) it."""
    conn = _FakeConnection(fail_wal=True)
    # `journal_mode='TRUNCATE'` is the remembered decision from a previous connection.
    mode = _configure_sqlite_connection(conn, journal_mode='TRUNCATE')
    assert mode == 'TRUNCATE'
    assert 'PRAGMA journal_mode=WAL' not in conn._cursor.executed
    assert 'PRAGMA journal_mode=TRUNCATE' in conn._cursor.executed


def test_write_session_takes_write_lock_up_front(test_session):
    """`get_db_session(commit=True)` must acquire the SQLite write lock at BEGIN.

    Regression test for `database is locked` on `UPDATE download SET last_download_attempt`:
    a deferred (read-then-write) transaction that tries to upgrade its lock while another
    connection holds the write lock gets SQLITE_BUSY *immediately* — busy_timeout is ignored
    for lock upgrades to avoid deadlock.  Taking the write lock up front (BEGIN IMMEDIATE)
    lets busy_timeout absorb the contention instead of erroring instantly.  `commit=True` is
    the declaration of write intent, so it is what arms this — no opt-in helper to forget.
    """
    db_file = test_session.get_bind().url.database

    with production_like_sessions(test_session):
        with get_db_session(commit=True) as session:
            # Trigger the transaction's BEGIN with a trivial read (as the download dispatcher
            # does before writing).  This session already holds the write lock.
            session.execute(sqlalchemy.text('SELECT 1'))
            assert probe_write_lock_is_held(db_file), \
                'immediate session did not hold the write lock after BEGIN'


def test_read_session_does_not_take_write_lock(test_session):
    """A read-only `get_db_session()` must stay deferred so WAL read-concurrency is preserved."""
    db_file = test_session.get_bind().url.database

    with production_like_sessions(test_session):
        with get_db_session() as session:
            session.execute(sqlalchemy.text('SELECT 1'))
            assert not probe_write_lock_is_held(db_file), \
                'read-only session unexpectedly holds the write lock'


@pytest.mark.asyncio
async def test_background_task_does_not_inherit_write_intent(test_session):
    """A task spawned while a write session is open must not inherit its write intent.

    `asyncio.create_task` copies the current Context, so a ContextVar set for the duration of a
    write session is inherited by every background task the session's code starts -- permanently,
    because the parent's `reset()` cannot reach the child's copy.  `create_downloads` spawns
    `dispatch_downloads` exactly that way, so every user-created download would leave that task
    issuing BEGIN IMMEDIATE for its *read* sessions, serializing reads behind the write lock.
    """
    db_file = test_session.get_bind().url.database
    held_during_child_read = dict()

    async def child():
        with get_db_session() as session:  # A read session: it must stay deferred.
            session.execute(sqlalchemy.text('SELECT 1'))
            held_during_child_read['held'] = probe_write_lock_is_held(db_file)

    with production_like_sessions(test_session):
        with get_db_session(commit=True) as session:
            session.execute(sqlalchemy.text('SELECT 1'))
            task = asyncio.create_task(child())
        # The write session has committed; only the child's own session can hold the lock now.
        await task

    assert held_during_child_read['held'] is False, \
        'a read session in a spawned task took the write lock, inheriting the parent write intent'


def test_request_db_does_no_io_until_used(test_session):
    """Creating the request handle opens no connection; most endpoints never touch the database."""
    test_session.commit()
    with production_like_sessions(test_session) as maker, count_connections(maker) as opened:
        db = RequestDB()
        db.finish(ok=True)
    assert len(opened) == 0


@pytest.mark.allow_deferred_request_writes
def test_request_db_cursor_shares_the_session_connection(test_session):
    """`curs()` runs on the Session's connection and inside its transaction: one connection per request,
    and raw SQL sees the request's own ORM changes."""
    test_session.commit()
    with production_like_sessions(test_session) as maker, count_connections(maker) as opened:
        db = RequestDB()
        db.session.add(Tag(name='shared', color='#000000'))
        with db.curs() as curs:
            curs.execute("SELECT name FROM tag WHERE name = 'shared'")
            assert [tuple(row) for row in curs.fetchall()] == [('shared',)]
        db.finish(ok=False)
    assert len(opened) == 1

    # finish(ok=False) rolled the uncommitted Tag back.
    assert test_session.query(Tag).filter_by(name='shared').count() == 0


def test_request_db_write_holds_the_write_lock_only_inside_the_block(test_session):
    """`write()` begins as a writer (BEGIN IMMEDIATE) and commits on exit, so the write lock is not held
    for the rest of the handler, or by any background work the handler starts afterwards."""
    db_file = test_session.get_bind().url.database
    test_session.commit()
    with production_like_sessions(test_session) as maker, count_connections(maker) as opened:
        db = RequestDB()
        # A read first, as most write handlers do (validation, conflict checks).
        db.session.query(Tag).count()
        assert not probe_write_lock_is_held(db_file), 'a read must not take the write lock'

        with db.write() as session:
            assert probe_write_lock_is_held(db_file), 'write() did not take the write lock at BEGIN'
            session.add(Tag(name='written', color='#000000'))

        assert not probe_write_lock_is_held(db_file), 'write() held the lock after its block'
        db.finish(ok=True)
    assert len(opened) == 1, 'the write reused the request connection'

    assert test_session.query(Tag).filter_by(name='written').count() == 1


def test_request_db_write_rolls_back_on_error(test_session):
    """An exception inside `write()` rolls its changes back and releases the write lock."""
    db_file = test_session.get_bind().url.database
    test_session.commit()
    with production_like_sessions(test_session):
        db = RequestDB()
        with pytest.raises(ValueError):
            with db.write() as session:
                session.add(Tag(name='discarded', color='#000000'))
                session.flush()
                raise ValueError('handler failed')
        assert not probe_write_lock_is_held(db_file)
        db.finish(ok=False)

    assert test_session.query(Tag).filter_by(name='discarded').count() == 0


@pytest.mark.allow_deferred_request_writes
def test_request_db_finish_commits_reads_and_writes(test_session):
    """`finish(ok=True)` commits whatever the request's session changed (the existing response-middleware
    contract for handlers that write through `request.ctx.session`)."""
    test_session.commit()
    with production_like_sessions(test_session):
        db = RequestDB()
        db.session.add(Tag(name='committed', color='#000000'))
        db.finish(ok=True)

    assert test_session.query(Tag).filter_by(name='committed').count() == 1


def test_request_session_keeps_one_connection_until_closed(test_session):
    """A RequestSession reuses its connection across commits and releases it on close (production's
    `RequestDB.finish`); a later statement reconnects."""
    test_session.commit()
    with production_like_sessions(test_session) as maker, count_connections(maker) as opened:
        session = RequestSession(maker.kw['bind'])
        session.query(Tag).count()
        session.commit()
        session.query(Tag).count()
        assert len(opened) == 1, 'the commit released the connection'

        session.close()
        assert session._request_connection is None
        session.query(Tag).count()
        assert len(opened) == 2, 'a closed RequestSession did not reconnect'
        session.close()


def test_only_request_sessions_keep_objects_after_commit(test_session):
    """A request serializes what it committed without a query (an async Session could not query at all).  Background
    Sessions reload objects after a commit, because they change data outside the Session (raw SQL, triggers)."""
    test_session.add(Tag(name='one', color='#000000'))
    test_session.commit()
    with production_like_sessions(test_session) as maker:
        request_session = RequestSession(maker.kw['bind'])
        tag = request_session.query(Tag).one()
        request_session.commit()
        with no_db_access('reading after a commit'):
            assert tag.name == 'one'
        request_session.close()

        with get_db_session() as session:
            tag = session.query(Tag).one()
            session.commit()
            assert sqlalchemy.inspect(tag).expired


@pytest.mark.allow_unexpected_queries
def test_no_db_access_refuses_queries_during_tests(test_session):
    """Serializing must not query: the data must already be loaded."""
    test_session.query(Tag).count()  # Allowed outside the block.
    with pytest.raises(UnexpectedQuery, match='a test serializer ran SQL'):
        with no_db_access('a test serializer'):
            test_session.query(Tag).count()
    test_session.rollback()
    assert test_session.query(Tag).count() == 0, 'queries work again after the block'


@pytest.mark.allow_unexpected_queries
def test_serializer_decorator_guards_the_method(test_session):
    class Thing:
        @serializer
        def __json__(self):
            return dict(count=test_session.query(Tag).count())

    with pytest.raises(UnexpectedQuery, match=r'Thing\.__json__'):
        Thing().__json__()


def test_no_db_access_logs_once_and_allows_in_production(test_session, caplog):
    """In production a missed eager load costs a query, not a failed request; it is logged once."""
    with mock.patch('wrolpi.db.PYTEST', False), mock.patch('wrolpi.db._warned_serializers', set()), \
            caplog.at_level(logging.WARNING, logger='wrolpi.db'):
        with no_db_access('a production serializer'):
            assert test_session.query(Tag).count() == 0
            assert test_session.query(Tag).count() == 0
    warnings = [r for r in caplog.records if 'a production serializer ran SQL' in r.getMessage()]
    assert len(warnings) == 1


@pytest.mark.allow_unexpected_queries
def test_no_db_access_reports_the_query_not_the_begin(test_session):
    """On a Session with no open transaction the engine emits BEGIN first; the guard names the real query."""
    from wrolpi import db
    test_session.commit()
    with production_like_sessions(test_session) as maker:
        session = maker()
        with pytest.raises(UnexpectedQuery, match='SELECT'):
            with no_db_access('a serializer on a fresh session'):
                session.query(Tag).count()
        session.close()
    assert [statement.split()[0] for _, statement in db.UNEXPECTED_QUERIES] == ['SELECT']
    db.UNEXPECTED_QUERIES.clear()


def test_no_db_access_logs_the_query_in_production(test_session, caplog):
    """The single production warning per serializer names the query that ran, not the transaction's BEGIN."""
    test_session.commit()
    with production_like_sessions(test_session) as maker, mock.patch('wrolpi.db.PYTEST', False), \
            mock.patch('wrolpi.db._warned_serializers', set()), caplog.at_level(logging.WARNING, logger='wrolpi.db'):
        session = maker()
        with no_db_access('a production serializer'):
            session.query(Tag).count()
        session.close()
    warnings = [r.getMessage() for r in caplog.records if 'a production serializer ran SQL' in r.getMessage()]
    assert len(warnings) == 1
    assert 'SELECT' in warnings[0] and 'BEGIN' not in warnings[0]


def test_deferred_request_writes_are_recorded(test_session):
    """During tests, a write a request makes outside `RequestDB.write()` is recorded (the
    `no_deferred_request_writes` fixture fails the test); a write inside it is not."""
    from wrolpi import db as db_module
    test_session.commit()
    with production_like_sessions(test_session):
        db = RequestDB()
        with db.write() as session:
            session.add(Tag(name='declared', color='#000000'))
        assert db_module.DEFERRED_REQUEST_WRITES == []

        db.session.add(Tag(name='undeclared', color='#000000'))
        db.session.flush()
        db.finish(ok=False)

    # A Tag is saved by tags.yaml, so its flush also counts the change (wrolpi.config_version).
    statements = [statement for statement, _ in db_module.DEFERRED_REQUEST_WRITES
                  if 'config_version' not in statement]
    db_module.DEFERRED_REQUEST_WRITES.clear()
    assert len(statements) == 1 and statements[0].startswith('INSERT INTO tag'), statements

    # Code outside a request is not checked.
    test_session.add(Tag(name='outside', color='#000000'))
    test_session.flush()
    assert db_module.DEFERRED_REQUEST_WRITES == []


@pytest.mark.asyncio
async def test_task_started_in_a_write_does_not_inherit_its_intent(test_session):
    """A task started inside `RequestDB.write()` copies the request's Context, but not its declared write: the
    task's own undeclared writes are recorded."""
    from wrolpi import db as db_module
    from wrolpi.common import background_task

    async def undeclared_write():
        with get_db_session() as session:
            session.add(Tag(name='from a task', color='#000000'))
            session.flush()

    test_session.commit()
    with production_like_sessions(test_session):
        db = RequestDB()
        with db.write():
            task = background_task(undeclared_write())
        await task
        db.finish(ok=True)

    # A Tag is saved by tags.yaml, so its flush also counts the change (wrolpi.config_version).
    statements = [statement for statement, _ in db_module.DEFERRED_REQUEST_WRITES
                  if 'config_version' not in statement]
    db_module.DEFERRED_REQUEST_WRITES.clear()
    assert len(statements) == 1 and statements[0].startswith('INSERT INTO tag'), statements


def test_wal_shrinks_after_a_checkpoint(tmp_path):
    """The WAL is not deleted while a connection is held open (`flags._hold_db_open`); SQLite reuses it without
    shrinking it, so a burst of writes would otherwise leave it at its largest for good."""
    db_file = tmp_path / 'wrolpi.db'
    engine = create_wrolpi_engine(db_file)
    with engine.begin() as conn:
        conn.exec_driver_sql('CREATE TABLE t (x BLOB)')
    held = sqlite3.connect(f'file:{db_file}?mode=ro', uri=True)
    held.isolation_level = None
    held.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchall()
    try:
        with mock.patch('wrolpi.db.WAL_SIZE_LIMIT', 1024 * 1024):
            with engine.begin() as conn:
                conn.exec_driver_sql('PRAGMA wal_autocheckpoint=0')
                for _ in range(64):
                    conn.exec_driver_sql('INSERT INTO t VALUES (randomblob(65536))')
            wal = pathlib.Path(f'{db_file}-wal')
            assert wal.stat().st_size > 2 * 1024 * 1024
            with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as conn:
                conn.exec_driver_sql('PRAGMA wal_checkpoint(PASSIVE)')
            # A writer restarts the WAL from the start, and truncates it to the limit.
            with engine.begin() as conn:
                conn.exec_driver_sql('INSERT INTO t VALUES (1)')
            assert wal.stat().st_size <= 1024 * 1024
    finally:
        held.close()
        engine.dispose()
