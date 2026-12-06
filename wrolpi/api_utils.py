import asyncio
import json
import logging
import os
import signal
from datetime import datetime, timezone, date
from decimal import Decimal
from functools import wraps
from http import HTTPStatus
from pathlib import Path

from sanic import response, HTTPResponse, Request, Sanic, SanicException
from sanic.signals import SignalRouter
from sanic_ext.config import PRIORITY as SANIC_EXT_PRIORITY

from wrolpi.common import Base, get_media_directory, logger, LOGGING_CONFIG
from wrolpi.db import RequestDB, no_db_access
from wrolpi.errors import APIError
from wrolpi.perpetual import PERPETUAL_LOOPS, PER_WORKER_TASKS, PerpetualLoop, run_loop
from wrolpi.vars import PYTEST

logger = logger.getChild(__name__)

# Sanic 25.x wants to use 'spawn' as the multiprocessing start method, but our code
# uses 'fork' extensively (via multiprocessing.Manager, Event, Queue, etc.).
# Tell Sanic to use 'fork' and that the start method is already configured.
Sanic.start_method = "fork"
Sanic.START_METHOD_SET = True


def _reset_inherited_signal_handlers():
    """A forked worker carries the manager's SIGTERM/SIGINT handlers until Sanic installs the worker's own.  In
    that window (startup listeners, ~2s with many workers) a signal must do the default thing, exit, rather than
    run the manager's handler inside the child.  Otherwise a second auto-reload leaves the half-started
    generation alive, untracked, holding the listening socket."""
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, signal.SIG_DFL)


os.register_at_fork(after_in_child=_reset_inherited_signal_handlers)

# Sanic's internal signal, see `SignalRouterFinalizedOnce`.
SIGNAL_INIT_EVENT = 'sanic.__signal__.__init__'


class SignalRouterFinalizedOnce(SignalRouter):
    """Sanic's SignalRouter, which finalizing again leaves unchanged.

    `SignalRouter.finalize` appends a `sanic.__signal__.__init__` handler before it checks whether the router is
    already finalized; an app that is started again (every test, or `finalize_signals_after_auto_routes`) gained a
    route each time, until the compiled router was too deep to compile."""

    def add(self, handler, event, *args, **kwargs):
        if str(event) == SIGNAL_INIT_EVENT and (existing := self.name_index.get(SIGNAL_INIT_EVENT)):
            return existing
        return super().add(handler, event, *args, **kwargs)

    def finalize(self, *args, **kwargs):
        if self.finalized:
            return self
        return super().finalize(*args, **kwargs)


# The only Sanic App, this is imported all over.
api_app = Sanic(name='api_app', log_config=LOGGING_CONFIG, signal_router=SignalRouterFinalizedOnce())

# sanic-ext adds the automatic HEAD and OPTIONS routes one at a time in a `before_server_start` listener at
# SANIC_EXT_PRIORITY.  Each route re-finalizes the finalized signal router (`Sanic.amend`), so a worker rebuilt it once
# per route (~20s on a Pi 4).  Leave it unfinalized while those routes are added, then finalize it once.
@api_app.before_server_start(priority=SANIC_EXT_PRIORITY + 1)
async def unfinalize_signals_for_auto_routes(app: Sanic):
    app.signal_router.reset()


@api_app.before_server_start(priority=SANIC_EXT_PRIORITY - 1)
async def finalize_signals_after_auto_routes(app: Sanic):
    if not app.signal_router.finalized:
        app.signalize(app.config.TOUCHUP)


@wraps(response.json)
def json_response(*a, **kwargs) -> HTTPResponse:
    """
    Handles encoding date/datetime in JSON.
    """
    with no_db_access('json_response'):
        resp = response.json(*a, **kwargs, cls=CustomJSONEncoder, dumps=json.dumps)
    return resp


class CustomJSONEncoder(json.JSONEncoder):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # One encoder serializes one response; look up the media directory once, not once per path.
        self._media_prefix = None

    def _relative_path(self, path: Path) -> str:
        """The path relative to the media directory, or unchanged if it is outside of it."""
        if self._media_prefix is None:
            self._media_prefix = str(get_media_directory()).rstrip('/') + '/'
        path = str(path)
        if path.startswith(self._media_prefix):
            return path[len(self._media_prefix):]
        if path == '.' or path + '/' == self._media_prefix:
            return ''
        return path

    def default(self, obj):
        try:
            if hasattr(obj, '__json__'):
                # Get __json__ before others.
                return obj.__json__()
            elif isinstance(obj, datetime):
                # API always returns dates in UTC.
                if obj.tzinfo:
                    obj = obj.astimezone(timezone.utc)
                else:
                    # A datetime with no timezone is UTC.
                    obj = obj.replace(tzinfo=timezone.utc)
                obj = obj.isoformat()
                return obj
            elif isinstance(obj, date):
                # API always returns dates in UTC.
                obj = datetime(obj.year, obj.month, obj.day, tzinfo=timezone.utc)
                return obj.isoformat()
            elif isinstance(obj, Decimal):
                return str(obj)
            elif isinstance(obj, Base):
                if hasattr(obj, 'dict'):
                    return obj.dict()
            elif isinstance(obj, Path):
                return self._relative_path(obj)
            return super(CustomJSONEncoder, self).default(obj)
        except Exception as e:
            logger.fatal(f'Failed to JSON encode {obj}', exc_info=e)
            raise


def get_error_json(exception: BaseException):
    """Return a JSON representation of the Exception instance."""
    if isinstance(exception, APIError):
        # An exception from WROLPi.
        body = dict(error=str(exception), message=exception.summary, code=exception.code)
    elif isinstance(exception, SanicException):
        # An exception from Sanic.
        body = dict(error=str(exception), message=exception.message, code=type(exception).__name__)
    else:
        # Not a WROLPi APIError error.
        body = dict(
            error=str(exception),
            message=None,
            code=type(exception).__name__,
        )
    if exception.__cause__:
        # This exception was caused by another, follow the stack.
        body['cause'] = get_error_json(exception.__cause__)
    return body


def json_error_handler(request: Request, exception: Exception):
    """Converts all API APIError/SanicException to more informative json object."""
    try:
        body = get_error_json(exception)
    except Exception as e:
        logger.error('Failed to create error json', exc_info=e)
        raise

    error = repr(str(body["error"]))
    message = repr(str(body["message"]))
    code = body['code']
    if logger.isEnabledFor(logging.DEBUG):
        logger.error(f'API returning JSON error {type(exception).__name__} {error=} {message=} {code=}',
                     exc_info=exception)
    else:
        logger.error(f'API returning JSON error {type(exception).__name__} {error=} {message=} {code=}')
    if isinstance(exception, SanicException):
        return json_response(body, exception.status_code)

    logger.error('Unexpected error', exc_info=exception)

    # Some unknown error, use internal error code.
    return json_response(body, HTTPStatus.INTERNAL_SERVER_ERROR)


api_app.error_handler.add(Exception, json_error_handler)


@api_app.middleware('request')
async def inject_session(request: Request):
    """Give the request its database handle, `request.ctx.db` (see `wrolpi.db.RequestDB`).

    `request.ctx.session` is the handle's Session.  It begins *deferred*, even for a POST, because it
    is committed by the response middleware: a writer would hold the SQLite write lock for the whole
    handler -- including the slow parts (a chunk being written to disk, a subprocess) and any
    background task the handler fires before returning.  A handler that writes does so in
    `request.ctx.db.write()`, which begins as a writer and commits when its block exits.

    Nothing connects until the handler's first statement, so requests that never touch the database
    cost nothing here.
    """
    request.ctx.db = RequestDB()
    request.ctx.session = request.ctx.db.session


@api_app.middleware('response')
async def cleanup_session(request: Request, response_: HTTPResponse):
    """Commit (or, for an error response, roll back) the request's transaction and release its connection."""
    if hasattr(request.ctx, 'db'):
        request.ctx.db.finish(ok=response_.status < 400)
    return response_


def perpetual_signal(sleep: int | float = 1, run_while_testing: bool = False):
    """Register a singleton background loop.  The wrapped function is called forever, `sleep` seconds after each
    call returns, in the ONE perpetual process that Sanic's Worker Manager owns (see wrolpi/perpetual.py).  Errors
    are logged and the loop continues; a long call is not re-entered until it returns.

    The function is returned unchanged so tests can call it directly.  Under pytest nothing is registered unless
    `run_while_testing` is set."""

    def wrapper(func: callable):
        if PYTEST and not run_while_testing:
            return func
        PERPETUAL_LOOPS.append(PerpetualLoop(func.__name__, func, sleep))
        return func

    return wrapper


def per_worker_task(sleep: int | float = 1):
    """Register a loop that EVERY Sanic server worker runs for itself (e.g. syncing its own log level).  Anything
    that must happen exactly once belongs in `perpetual_signal` instead."""

    def wrapper(func: callable):
        if PYTEST:
            return func
        PER_WORKER_TASKS.append(PerpetualLoop(func.__name__, func, sleep))
        return func

    return wrapper


@api_app.after_server_start
async def start_per_worker_tasks(app: Sanic):
    stop = asyncio.Event()
    app.ctx.per_worker_stop = stop
    # Per-worker tasks take no write lock, and must not pause during a vacuum: the health check is what restarts a
    # perpetual process killed mid-vacuum, and that restart clears the orphaned `db_vacuum_active`.
    app.ctx.per_worker_tasks = [asyncio.create_task(run_loop(loop, stop, pause_while_vacuuming=False), name=loop.name)
                                for loop in PER_WORKER_TASKS]
    logger.info(f'start_per_worker_tasks pid={os.getpid()} tasks={[i.name for i in PER_WORKER_TASKS]}')


@api_app.listener('before_server_stop')
async def stop_per_worker_tasks(app: Sanic):
    stop = getattr(app.ctx, 'per_worker_stop', None)
    if stop is not None:
        stop.set()
    tasks = getattr(app.ctx, 'per_worker_tasks', None) or []
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
