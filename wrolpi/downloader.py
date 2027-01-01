import asyncio
import contextlib
import json
import logging
import multiprocessing
import os
import pathlib
import random
import re
import tempfile
import time
import traceback
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import timedelta, datetime
from enum import Enum
from http import HTTPStatus
from itertools import filterfalse
from typing import List, Dict, Generator, Iterable, Coroutine, Any
from typing import Tuple, Optional, Callable, Awaitable, Set
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import feedparser
import pytz
from feedparser import FeedParserDict
from sqlalchemy import Column, Integer, String, Text, ForeignKey, Index, JSON, event, insert, or_, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Mapped, Session, column_property, defer, relationship

from wrolpi import flags
from wrolpi.api_utils import api_app, perpetual_signal
from wrolpi.cmd import which, run_command, CommandResult
from wrolpi.common import loaded, Base, ModelHelper, logger, wrol_mode_check, zig_zag, ConfigFile, \
    wrol_mode_enabled, background_task, get_absolute_media_path, timer, aiohttp_get, \
    get_download_info, trim_file_name, get_wrolpi_config, TRACE_LEVEL, normalize_domain, is_secondary
from wrolpi.config_import import ConfigSection, Unreadable, chunks
from wrolpi.config_version import collection_kinds, count_config_change, register_ownership
from wrolpi.dates import TZDateTime, now, Seconds, is_within_daily_window
from wrolpi.db import get_db_session, session_curs, serializer
from wrolpi.errors import InvalidDownload, UnrecoverableDownloadError, BotBlockedDownloadError, UnknownDownload, \
    ValidationError, DownloadError
from wrolpi.events import Events
from wrolpi.media_path import MediaPathType
from wrolpi.switches import register_switch_handler, ActivateSwitchMethod, await_switches
from wrolpi.vars import PYTEST, SIMULTANEOUS_DOWNLOAD_DOMAINS

logger = logger.getChild(__name__)

ARIA2C_PATH = which('aria2c', '/usr/bin/aria2c')

# A deferred Download's retry is pushed back by up to this fraction of its backoff, so a batch that failed
# together does not retry together.
DEFERRED_RETRY_JITTER = 0.5

ARIA2C_PROGRESS_RE = re.compile(
    r'\[#\w+\s+'
    r'([\d.]+\w+)/([\d.]+\w+)'  # downloaded/total
    r'\((\d+)%\)'  # percent
    r'.*?DL:([\d.]+\w+)'  # speed
    r'(?:.*?ETA:([^\s\]]+))?'  # optional ETA
)

_SIZE_UNITS = [('TiB', 1024 ** 4), ('GiB', 1024 ** 3), ('MiB', 1024 ** 2), ('KiB', 1024), ('B', 1)]


def _parse_size(s: str) -> int:
    """Convert a size string like '4.5MiB' to bytes (int)."""
    for suffix, multiplier in _SIZE_UNITS:
        if s.endswith(suffix):
            return int(float(s[:-len(suffix)]) * multiplier)
    # Fallback: try parsing as pure number.
    return int(float(s))


def parse_aria2c_progress(line: str) -> dict | None:
    """Parse an aria2c progress line and return a dict, or None if not a progress line."""
    m = ARIA2C_PROGRESS_RE.search(line)
    if not m:
        return None
    return dict(
        bytes_downloaded=_parse_size(m.group(1)),
        total_bytes=_parse_size(m.group(2)),
        percent=int(m.group(3)),
        speed=_parse_size(m.group(4)),
        eta=m.group(5),
    )


def set_download_progress(download_id: int, progress: dict):
    """Store download progress in shared_ctx."""
    data = dict(api_app.shared_ctx.download_manager_data)
    dp = dict(data.get('download_progress', {}))
    dp[download_id] = progress
    data['download_progress'] = dp
    api_app.shared_ctx.download_manager_data.update(data)


def clear_download_progress(download_id: int):
    """Remove download progress from shared_ctx."""
    data = dict(api_app.shared_ctx.download_manager_data)
    dp = dict(data.get('download_progress', {}))
    dp.pop(download_id, None)
    data['download_progress'] = dp
    api_app.shared_ctx.download_manager_data.update(data)


def make_progress_callback(report: Callable[[dict], None], parse_fn: callable) -> callable:
    """Create a stdout callback that parses progress lines and forwards them to `report`.

    The callback throttles updates to at most once per second.

    :param report: A function that takes a progress dict and persists it (production
        wires this to set_download_progress; tests can pass a no-op or recorder).
    :param parse_fn: A function that takes a line string and returns a progress dict or None.
    """
    last_update = [0.0]

    def on_stdout(line: str):
        now_ = time.monotonic()
        if now_ - last_update[0] < 1.0:
            return
        # Some tools (e.g., pmtiles) use \r for progress updates within a single line.
        # Parse the last non-empty segment.
        segments = [s.strip() for s in line.split('\r') if s.strip()]
        for segment in reversed(segments):
            progress = parse_fn(segment)
            if progress:
                last_update[0] = now_
                report(progress)
                return

    return on_stdout


@perpetual_signal(sleep=1 if PYTEST else 5)
async def perpetual_download_worker():
    async with flags.db_up.wait_for():
        pass

    if not get_download_manager_config().successful_import:
        logger.trace(f'Not starting perpetual download worker because config was not imported')
        return

    if download_manager.is_stopped:
        logger.trace(f'Not starting perpetual download worker because download manager is stopped')
        return

    try:
        async with flags.have_internet.wait_for(timeout=5):
            pass
    except TimeoutError:
        # Internet is not up.
        return

    await download_manager.do_downloads()


class DownloadFrequency(int, Enum):
    hourly = 3600
    hours3 = hourly * 3
    hours12 = hourly * 12
    daily = hourly * 24
    weekly = daily * 7
    biweekly = weekly * 2
    days30 = daily * 30
    days90 = daily * 90
    days180 = daily * 180


@dataclass
class DownloadResult:
    downloads: List[str] = field(default_factory=list)
    error: str = None
    info_json: dict = field(default_factory=dict)
    location: str = None
    retry_seconds: int = None
    success: bool = False
    settings: dict = field(default_factory=dict)


@dataclass
class DownloadContext:
    """Per-download seam between DownloadManager and a Downloader.

    Carries cancellation queries, the subprocess runner, progress reporting, the effective
    timeout, and the yt-dlp metadata fetcher.  Production builds these as closures over
    api_app.shared_ctx and the singleton DownloadManager (see DownloadContext.production);
    tests construct them directly so a Downloader can run without Sanic's mp stack.
    """
    is_cancelled: Callable[[], bool]
    can_download: Callable[[], bool]
    outside_download_window: Callable[[], bool]
    run_command: Callable[..., Awaitable[CommandResult]]
    download_timeout: Optional[int]
    # Progress reporting: report writes a progress dict (parsed from subprocess stdout
    # by make_progress_callback); clear removes it on completion or cancel.  Production
    # wires these to api_app.shared_ctx.download_manager_data['download_progress'] so
    # the API server (potentially a different Sanic worker) can read it.  Tests pass
    # no-ops or recorders.
    report_progress: Callable[[dict], None]
    clear_progress: Callable[[], None]
    # Optional: yt-dlp metadata fetcher.  Only the videos module wires this; other
    # downloaders ignore it.  Tests can substitute a fake to bypass network I/O without
    # patching the module-level extract_info function.  None outside the videos path so
    # the import isn't forced on every consumer.
    extract_info: Optional[Callable[..., dict]] = None

    @classmethod
    def production(cls, manager: 'DownloadManager', download_id: int) -> 'DownloadContext':
        """Build a context whose closures read shared_ctx + the manager.

        This is the only place that knows about Sanic's multiprocessing model.
        Cross-worker cancellation still flows through
        api_app.shared_ctx.download_manager_data['killed_downloads']; this just
        names the seam."""
        # Lazy import: extract_info lives in modules.videos and doesn't exist when the
        # videos module is unavailable (e.g. trimmed deployments).  We resolve it at
        # context-construction time so the import is cheap and only happens once per
        # download.
        try:
            from modules.videos.downloader import extract_info as _extract_info
        except Exception:
            _extract_info = None
        return cls(
            is_cancelled=lambda: download_id in api_app.shared_ctx.download_manager_data['killed_downloads'],
            can_download=lambda: manager.can_download,
            outside_download_window=lambda: manager.outside_download_window,
            run_command=run_command,
            download_timeout=get_wrolpi_config().download_timeout or None,
            report_progress=lambda p: set_download_progress(download_id, p),
            clear_progress=lambda: clear_download_progress(download_id),
            extract_info=_extract_info,
        )


class DownloadStatus(str, Enum):
    new = 'new'
    pending = 'pending'
    complete = 'complete'
    failed = 'failed'
    deferred = 'deferred'


class Download(ModelHelper, Base):  # noqa
    """Model that is used to schedule downloads."""
    __tablename__ = 'download'  # noqa
    __table_args__ = (
        # Covers the Collection listing's min-frequency query; download rows are wide (info_json).
        Index('download_collection_frequency_idx', 'collection_id', 'frequency'),
        Index('idx_download_last_download_attempt', 'last_download_attempt'),
    )
    id = Column(Integer, primary_key=True)
    url = Column(String, nullable=False, unique=True)

    attempts = Column(Integer, default=0)
    destination: Mapped[pathlib.Path] = Column(MediaPathType)  # '/media/wrolpi/videos/WROLPi'
    downloader = Column(Text)  # 'videos', 'archive', 'kiwix_zim', etc.
    sub_downloader = Column(Text)  # The downloader any returned downloads should be sent.
    error = Column(Text)  # traceback from an error during downloading.
    frequency = Column(Integer)  # seconds between re-downloading.
    info_json = Column(JSON)  # information retrieved WHILE downloading (from yt-dlp)
    last_download_attempt = Column(TZDateTime)  # last time this Download was dispatched (success or failure)
    last_successful_download = Column(TZDateTime)
    location = Column(Text)  # Relative App URL where the downloaded item can be viewed.
    next_download = Column(TZDateTime)
    settings = Column(JSON)  # information about how the download should happen (video_resolution, etc.)
    status = Column(String, default=DownloadStatus.new)  # `DownloadStatus` enum.
    tag_names = Column(JSON)  # a list of Tag names.

    # A Download may be associated with a Collection (downloads for channels, domains, etc.).
    # The previous value is loaded on change: leaving a Collection changes that Collection's config too.
    collection_id = column_property(Column(Integer, ForeignKey('collection.id', ondelete='SET NULL')),
                                    active_history=True)
    collection = relationship('Collection', primaryjoin='Download.collection_id==Collection.id',
                              back_populates='downloads')

    def __repr__(self):
        id_, status, url, attempts = (loaded(self, i) for i in ('id', 'status', 'url', 'attempts'))
        next_download, frequency, error = (loaded(self, i) for i in ('next_download', 'frequency', 'error'))
        if next_download or frequency:
            return f'<Download id={id_} status={status} url={repr(url)} ' \
                   f'next_download={repr(next_download)} frequency={frequency} attempts={attempts} ' \
                   f'error={bool(error)}>'
        return f'<Download id={id_} status={status} url={repr(url)} attempts={attempts} error={bool(error)}>'

    @serializer
    def __json__(self) -> dict:
        d = dict(
            attempts=self.attempts,
            collection_id=self.collection_id,
            downloader=self.downloader,
            frequency=self.frequency,
            destination=self.destination,
            id=self.id,
            last_download_attempt=self.last_download_attempt,
            last_successful_download=self.last_successful_download,
            location=self.location,
            next_download=self.next_download,
            settings=self.settings,
            status=self.status,
            sub_downloader=self.sub_downloader,
            tag_names=self.tag_names,
            url=self.url,
        )
        return d

    def renew(self, reset_attempts: bool = False):
        """Mark this Download as "new" so it will be retried."""
        self.status = DownloadStatus.new
        if reset_attempts:
            self.attempts = 0

    @property
    def is_new(self) -> bool:
        return self.status == DownloadStatus.new

    def defer(self):
        """Download should be tried again after a time."""
        self.status = DownloadStatus.deferred

    @property
    def is_deferred(self) -> bool:
        return self.status == DownloadStatus.deferred

    def fail(self):
        """Download should not be attempted again.  A recurring Download will raise an error."""
        if self.frequency:
            raise ValueError('Recurring download should not be failed.')
        self.status = DownloadStatus.failed

    @property
    def is_failed(self) -> bool:
        return self.status == DownloadStatus.failed

    def started(self):
        """Mark this Download as in progress."""
        self.attempts = (self.attempts or 0) + 1
        self.status = DownloadStatus.pending
        # A running Download shows no error of an earlier attempt.  (A Download which waits keeps its error.)
        self.error = None

    def complete(self):
        """Mark this Download as successfully downloaded."""
        self.status = DownloadStatus.complete
        self.error = None  # clear any old errors
        self.last_successful_download = now()

    @property
    def is_complete(self) -> bool:
        return self.status == DownloadStatus.complete

    def get_downloader(self):
        if self.downloader:
            return download_manager.find_downloader_by_name(self.downloader)

        raise UnrecoverableDownloadError(f'Cannot find downloader for {repr(str(self.url))}')

    @property
    def domain(self):
        return urlparse(self.url).netloc

    def filter_excluded(self, urls: List[str]) -> List[str]:
        """Return any URLs that do not match my excluded_urls."""
        if self.settings and (excluded_urls := self.settings.get('excluded_urls')):
            excluded_urls = excluded_urls.split(',')

            def excluded(url: str):
                return any(i in url for i in excluded_urls)

            return list(filterfalse(excluded, urls))
        return urls

    def add_to_skip_list(self):
        download_manager.add_to_skip_list(self.url)

    def delete(self, add_to_skip_list: bool = True, commit: bool = True):
        """`commit`: False only flushes; the caller's write commits, and saves the configs afterward (a save now
        would read the database before that commit), and does not change the skip list."""
        # Do not download this automatically again.  This saves the config.
        if add_to_skip_list and commit:
            self.add_to_skip_list()

        session = Session.object_session(self)

        # Get collection info before deleting
        collection = self.collection
        collection_kind = collection.kind if collection else None

        session.delete(self)
        if not commit:
            session.flush([self])
            return
        session.commit()

        # Save appropriate config based on collection kind.  Channels/domains own their configs;
        # other kinds have no generic collections config to save.
        if collection_kind == 'channel':
            from modules.videos.lib import save_channels_config
            save_channels_config.activate_switch()
        elif collection_kind == 'domain':
            from modules.archive.lib import save_domains_config
            save_domains_config.activate_switch()

        # Save download config again because this download is now removed from the download lists.
        save_downloads_config.activate_switch()

    @staticmethod
    def get_by_id(session: Session, id_: int) -> Optional['Download']:
        download = session.query(Download).filter(Download.id == id_).one_or_none()
        return download

    @classmethod
    def find_by_id(cls, session: Session, id_) -> 'Download':
        if download := cls.get_by_id(session, id_):
            return download
        raise UnknownDownload(f'Cannot find Download with id: {id_}')

    @staticmethod
    def saved_by_config_filter() -> tuple:
        """Filters the Downloads download_manager.yaml saves.  A completed once-download is not saved (its
        `last_download_attempt` counts toward the daily download limits), so it is never removed by an import."""
        return or_(Download.last_successful_download.is_(None),
                   Download.frequency.isnot(None) & (Download.frequency != 0)),

    @staticmethod
    def get_by_url(session: Session, url: str) -> Optional['Download']:
        download = session.query(Download).filter(Download.url == url).one_or_none()
        return download

    @classmethod
    def find_by_url(cls, session: Session, url: str) -> 'Download':
        if download := cls.get_by_url(session, url):
            return download
        raise UnknownDownload(f'Cannot find Download with URL: {url}')

    @classmethod
    def get_all_by_destination(cls, session: Session, destination: str | pathlib.Path) -> List['Download']:
        destination = str(destination)
        downloads = session.query(Download).filter_by(destination=destination).all()
        return downloads


class Downloader:
    name: str = None
    pretty_name: str = None
    listable: bool = True
    timeout: int = None

    def __init__(self, name: str = None, timeout: int = None):
        if not name and not self.name:
            raise NotImplementedError('Downloader must have a name!')

        self.name: str = self.name or name
        self.timeout: int = timeout or self.timeout

        self._manager: DownloadManager = None  # noqa

        download_manager.register_downloader(self)

    def __json__(self) -> dict:
        return dict(name=self.name, pretty_name=self.pretty_name)

    def __repr__(self):
        return f'<Downloader name={self.name}>'

    def normalize_domain(self, url: str) -> str:
        """Return the canonical domain used to group this Download for daily download limits.

        The base implementation strips common subdomains (www, m, mobile) and the port.  Subclasses
        may override to apply download-type-specific URL normalization before extracting the domain
        (e.g. VideoDownloader collapses youtu.be and /shorts/ links to youtube.com)."""
        return normalize_domain(url)

    def prepare_download(self, session: Session, download: Download) -> Any:
        """DB-bound prep. Caller (DownloadManager) opens and commits the session.

        Sync by default; subclasses may override with `async def prepare_download` when
        they need network or subprocess work during prep (e.g. yt-dlp extract_info).
        The dispatch awaits the coroutine.  Holding the session across an await means
        the connection is in use — keep async prep work brief.

        Subclasses must override and return a value (typically a dataclass) that is
        passed unchanged to execute_download.
        """
        raise NotImplementedError()

    async def execute_download(self, prepared: Any, ctx: 'DownloadContext',
                               download: Download = None) -> Any:
        """Async I/O-bound work.  No DB session — does network and subprocess work,
        returns plain data for finalize_download to persist.

        download is passed through by the manager so subclasses that drive parent
        helpers (download_file, process_runner) can attribute logs/progress to the
        right download.  It is optional so unit tests can construct a stub or omit it.
        """
        raise NotImplementedError()

    def finalize_download(self, session: Session, download: Download, executed: Any) -> DownloadResult:
        """DB-bound persistence. Caller opens and commits the session.

        Sync by default; subclasses may override with `async def finalize_download` when
        post-download persistence requires async work (e.g. ffprobe metadata, dedupe
        queries).  The dispatch awaits the coroutine.
        """
        raise NotImplementedError()

    def already_downloaded(self, session: Session, *urls: List[str]):
        # Subclasses that can detect prior downloads via a stored URL (e.g. FileGroup.url)
        # should override.  Default returns nothing so callers can opt into the dedup check.
        return []

    async def process_runner(self, download: Download, cmd: Tuple[str | pathlib.Path, ...], cwd: pathlib.Path,
                             timeout: int = None, debug: bool = True,
                             stdout_callback: callable = None, env: dict = None,
                             start_new_session: bool = False, merge_stderr: bool = False,
                             ctx: 'DownloadContext' = None) -> CommandResult:
        """
        Run a subprocess using the provided arguments.  This process can be killed by the Download Manager.

        Global timeout takes precedence over the timeout argument, unless it is 0.  (Smaller global timeout wins)

        ctx is required from the dispatch path; the kwarg default of None is a convenience
        for unit tests that drive process_runner directly with a stub ctx.
        """
        if cwd and not cwd.is_dir():
            raise RuntimeError('cwd directory does not exist')
        if ctx is None:
            raise RuntimeError('process_runner requires a DownloadContext')

        config_timeout = ctx.download_timeout
        # 0 means no timeout. Prefer config timeout, then argument, then class default.
        if config_timeout:
            timeout = config_timeout
        elif timeout is None:
            timeout = self.timeout
        coro = ctx.run_command(cmd, cwd=cwd, timeout=timeout, log_command=debug,
                               stdout_callback=stdout_callback, env=env,
                               start_new_session=start_new_session, merge_stderr=merge_stderr)
        result = await self.cancel_wrapper(coro, download, ctx=ctx)

        if __debug__ and logger.isEnabledFor(TRACE_LEVEL):
            for line in result.stdout.decode().splitlines():
                logger.trace(line)
            for line in result.stderr.decode().splitlines():
                logger.error(line)

        return result

    @staticmethod
    async def cancel_wrapper(coro: Coroutine, download: Download, ctx: 'DownloadContext' = None):
        """
        Converts an async coroutine to a task.  If DownloadManager receives a kill request,
        this method will cancel the task.  Cancellation state is read through ctx.
        """
        if ctx is None:
            raise RuntimeError('cancel_wrapper requires a DownloadContext')
        download_id = download.id
        task = asyncio.create_task(coro)
        try:
            while not task.done():
                cancelled = ctx.is_cancelled() or not ctx.can_download()
                outside_window = ctx.outside_download_window()
                if cancelled:
                    logger.warning(f'Cancel download of {download.url}')
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError as e:
                        logger.info(f'Successful cancel of {download.url}', exc_info=e)
                        error = 'Download paused: outside download window' if outside_window \
                            else 'Download was canceled'
                        return DownloadResult(
                            success=False,
                            error=error,
                        )
                    finally:
                        # The killed-downloads list lives on the manager; clear via the
                        # singleton.  Tests that bypass the dispatch may not have a manager
                        # singleton wired up — silently ignore in that case.
                        try:
                            download_manager.unkill_download(download_id)
                        except Exception:
                            pass
                else:
                    # Wait for the download to complete.  Cancel if requested.
                    await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            # Outer cancellation (e.g. from a parent cancel_wrapper). Ensure the inner task is also cancelled.
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            raise

        # Return the result of the download attempt.
        return task.result()

    @staticmethod
    async def get_meta4_contents(url: str) -> bytes | None:
        try:
            meta4_url = f'{url}.meta4'
            async with aiohttp_get(meta4_url, timeout=60) as response:
                if response.status == HTTPStatus.OK:
                    contents = await response.content.read()
                    try:
                        root = ET.fromstring(contents)
                        if root.tag == '{urn:ietf:params:xml:ns:metalink4}metalink':
                            return contents
                        if root.tag == '{urn:ietf:params:xml:ns:metalink}metalink':
                            return contents
                        logger.debug(f'meta4 file was not a metalink file: {meta4_url}')
                    except Exception as e:
                        logger.debug(f'Failed to parse XML {meta4_url}', exc_info=e)
        except Exception as e:
            logger.debug(f'Failed to fetch meta4 file {url}', exc_info=e)

        return None

    async def download_file(self, download: Download, url: str, destination: pathlib.Path,
                            check_for_meta4: bool = True, concurrent: int = 3,
                            meta4_xml: bytes = None,
                            ctx: 'DownloadContext' = None) -> pathlib.Path:
        from wrolpi.files.lib import glob_shared_stem

        if not ARIA2C_PATH:
            raise DownloadError('Cannot find aria2c executable')

        # Log download time.
        with timer('download_file', level='info'):
            # Use caller-provided meta4 (pre-verified), or auto-discover from CDN.
            meta4_contents = meta4_xml
            if not meta4_contents and check_for_meta4:
                meta4_contents = await self.get_meta4_contents(url)

            info = await get_download_info(url)

            # TODO verify that this output_path is exclusive.
            output_path = destination / trim_file_name(info.name)

            with tempfile.NamedTemporaryFile(suffix='.meta4') as meta4_path:
                cmd = (
                    ARIA2C_PATH,
                    '-l', '-',  # Log to stdout for progress parsing.
                    '--log-level=notice',  # Only notice-level logs (skip debug spam).
                    '-c',  # Continue downloading a partially downloaded file.
                    f'-j{concurrent}',  # concurrent connections
                    f'-s{concurrent}',  # split into segments
                    '-d', destination,
                    url
                )
                meta4_path = pathlib.Path(meta4_path.name)
                if meta4_contents:
                    meta4_path.write_bytes(meta4_contents)
                    cmd = (*cmd,
                           '-M', meta4_path,
                           )
                else:
                    # Force aria2c to use our predicted filename.  This avoids mismatches when
                    # the URL redirects to a CDN path that doesn't match the original filename.
                    cmd = (*cmd, '-o', output_path.name)

                on_stdout = make_progress_callback(ctx.report_progress, parse_aria2c_progress)

                try:
                    result = await self.process_runner(download, cmd, destination,
                                                       stdout_callback=on_stdout, ctx=ctx)
                finally:
                    ctx.clear_progress()
                stderr = result.stderr.decode() if getattr(result, 'stderr', None) else ''
                stdout = result.stdout.decode() if getattr(result, 'stdout', None) else ''

                if result.return_code != 0:
                    output = stderr.strip() or stdout.strip() or '(no output captured)'
                    logger.error(f'FileDownloader failed (rc={result.return_code}):'
                                 f'\nstderr: {stderr[-1000:]}'
                                 f'\nstdout: {stdout[-1000:]}')
                    raise DownloadError(
                        f'{output}\n\nFileDownloader failed with return code {result.return_code}'
                    )

                if not output_path.is_file():
                    raise DownloadError(f'{stderr}\n\nOutput file not found: {output_path}')

            # Delete any trailing meta4 files.
            matching_files = glob_shared_stem(output_path)
            for file in matching_files:
                if file.name.endswith('.meta4'):
                    logger.warning(f'Deleting meta4 file: {file}')
                    file.unlink()
                if file.name.endswith('.aria2'):
                    logger.trace(f'Deleting aria2 file: {file}')
                    file.unlink()

            return output_path


class DownloadManager:
    """
    Runs a collection of workers which will download any URLs in the `download` table.

    Only one download from each domain will be downloaded at a time.  If we only have one domain (example.com) in the
    URLs to be downloaded, then only one worker will be busy.
    """
    manager = multiprocessing.Event()

    def __init__(self):
        self.instances: Tuple[Downloader] = tuple()
        self._instances = dict()
        # Diagnostic change-detection: the dispatcher runs every few seconds, so these let us log
        # the download-blocked reason and download-window state only when they CHANGE, instead of
        # once per cycle (which would bury the useful transitions and rotate them out of the logs).
        self._last_block_reason = '<unset>'
        self._last_window_state = None

    def __repr__(self):
        return f'<DownloadManager pid={os.getpid()}>'

    @property
    def disabled(self):
        # Server is going to keep running, but downloads should stop.
        return api_app.shared_ctx.download_manager_disabled

    @property
    def is_disabled(self) -> bool:
        return self.disabled.is_set()

    def disable(self):
        """Stop all downloads and downloaders."""
        if not self.disabled.is_set():
            self.disabled.set()

    @property
    def stopped(self):
        # Server is stopping and perpetual download should stop.
        return api_app.shared_ctx.download_manager_stopped

    @property
    def is_stopped(self) -> bool:
        return self.stopped.is_set()

    def stop(self):
        """Stop all downloads, downloaders and workers.  This is called when the server is shutting down."""
        if not self.is_stopped:
            self.stopped.set()
        self.disable()

    async def enable(self):
        """Enable downloading.

        perpetual_download_worker will start downloading.
        """
        self.log_info('Enabling downloading')
        self.stopped.clear()
        self.disabled.clear()

    @staticmethod
    def _get_local_now():
        """Return the current local datetime, using configured timezone or system default."""
        config = get_wrolpi_config()
        if config.timezone:
            return now().astimezone(ZoneInfo(config.timezone))
        return now().astimezone()

    @staticmethod
    def _get_local_time():
        """Return the current local time, using configured timezone or system default."""
        return DownloadManager._get_local_now().time()

    @classmethod
    def _get_local_day_start(cls):
        """Return the most recent local midnight as a timezone-aware datetime.

        Used as the lower bound when counting downloads attempted "today" for daily limits.  Comparing
        against the (UTC-aware) ``last_download_attempt`` column works because both are timezone-aware."""
        return cls._get_local_now().replace(hour=0, minute=0, second=0, microsecond=0)

    def _normalize_download_domain(self, download: 'Download') -> str:
        """Return the normalized domain used to group a Download for daily limits.

        Delegates to the Download's downloader so type-specific URL normalization applies; falls back to
        the generic normalizer when no downloader is registered for the Download."""
        downloader = None
        if download.downloader:
            try:
                downloader = self.find_downloader_by_name(download.downloader)
            except InvalidDownload:
                downloader = None
        if downloader:
            return downloader.normalize_domain(download.url)
        return normalize_domain(download.url)

    def daily_download_counts(self, session: Session) -> Tuple[int, Dict[str, int]]:
        """Count non-recurring downloads attempted since local midnight.

        Recurring downloads (those with a ``frequency``, e.g. Channel/RSS catalog updates) never count
        against the limits.  Returns ``(global_count, {domain: count})`` where domains are normalized."""
        day_start = self._get_local_day_start()
        attempted = session.query(Download).filter(
            Download.frequency.is_(None),
            Download.last_download_attempt.isnot(None),
            Download.last_download_attempt >= day_start,
        ).all()
        domain_counts: Dict[str, int] = {}
        for download in attempted:
            domain = self._normalize_download_domain(download)
            domain_counts[domain] = domain_counts.get(domain, 0) + 1
        return len(attempted), domain_counts

    def is_within_download_window(self) -> bool:
        """Returns True if current time is within the configured download window, or no window is configured."""
        config = get_wrolpi_config()
        start = config.download_window_start
        end = config.download_window_end
        if not start or not end:
            return True

        current = self._get_local_time()
        # Overnight windows (e.g., 22:00-06:00) are supported.
        within = is_within_daily_window(start, end, current)

        # Diagnostic: log only when the window opens/closes, including the computed local time and
        # timezone, so a clock/timezone mismatch (e.g. system UTC-5 vs configured America/Denver)
        # is visible at the exact moment the window is (re)evaluated.
        if within != self._last_window_state:
            self._last_window_state = within
            tz = get_wrolpi_config().timezone or 'system-default'
            self.log_debug(f'Download window {"OPEN" if within else "CLOSED"}: '
                           f'now={current.strftime("%H:%M:%S")} window={start}-{end} tz={tz}')
        return within

    @property
    def outside_download_window(self) -> bool:
        return not self.is_within_download_window()

    def blocked_download_reason(self) -> Optional[str]:
        """The first reason downloading is currently blocked, or None when downloading is allowed.

        Single source of truth for `can_download`; returning a reason string (rather than a bare
        bool) lets the dispatcher log *why* a cycle was skipped."""
        if is_secondary():
            # A secondary's library comes from its primary (see wrolpi.sync).
            return 'secondary role'
        if PYTEST:
            return None
        if self.is_disabled:
            # DownloadManager has been disabled and should not download.
            return 'download manager disabled'
        if self.is_stopped:
            # DownloadManager has been stopped and system is probably restarting.
            return 'download manager stopped'
        if not flags.have_internet.is_set():
            # Do not download without internet.
            return 'no internet'
        if wrol_mode_enabled():
            # Do not download with WROL Mode enabled.
            return 'WROL mode enabled'
        if get_wrolpi_config().require_media_mounted \
                and not flags.media_mounted.is_set():
            # No mounted drive backs every destination; refuse to fill the root disk.
            return 'media not mounted'
        if get_wrolpi_config().require_cookies_unlocked \
                and flags.cookies_exist.is_set() \
                and not flags.cookies_unlocked.is_set():
            # Do not download when cookies exist but are not unlocked.
            return 'cookies locked'
        if not self.is_within_download_window():
            # Do not download outside the configured time window.
            return 'outside download window'
        if not get_download_manager_config().successful_import:
            # Config was not valid/imported yet.
            return 'download config not imported'
        # All steps necessary for downloading have been met.
        return None

    def blocked_start_reason(self) -> Optional[str]:
        """Why no new download may start now, or None.

        Unlike `blocked_download_reason`, this does not cancel the downloads that are running (`cancel_wrapper`
        polls `can_download`): while the database is vacuumed, running downloads finish, then nothing starts."""
        if flags.db_vacuum_active.is_set():
            # A new download's writes would wait for the VACUUM, and fail after `busy_timeout`.
            return 'database is being vacuumed'
        return self.blocked_download_reason()

    @property
    def can_download(self) -> bool:
        """Returns True only if all steps necessary for downloading have been met."""
        return self.blocked_download_reason() is None

    @property
    def processing_domains(self):
        return api_app.shared_ctx.download_manager_data['processing_domains']

    @processing_domains.setter
    def processing_domains(self, value: list):
        api_app.shared_ctx.download_manager_data.update({'processing_domains': value})

    def _add_processing_domain(self, domain: str):
        self.processing_domains = list(self.processing_domains) + [domain, ]

    def _delete_processing_domain(self, domain: str):
        self.processing_domains = [i for i in self.processing_domains if i != domain]

    def register_downloader(self, instance: Downloader):
        if not isinstance(instance, Downloader):
            raise ValueError(f'Invalid downloader cannot be registered! {instance=}')
        if instance in self.instances:
            raise ValueError(f'Downloader already registered! {instance=}')

        self.instances = (*self.instances, instance)
        self._instances[instance.name] = instance

    def log(self, message: str, level=logging.DEBUG, exc_info=None):
        logger.log(level, f'{self} {message}', exc_info=exc_info)

    def log_info(self, message: str):
        return self.log(message, logging.INFO)

    def log_debug(self, message: str):
        return self.log(message, logging.DEBUG)

    def log_error(self, message: str, exc_info=None):
        return self.log(message, logging.ERROR, exc_info)

    def log_warning(self, message: str):
        return self.log(message, logging.WARNING)

    def find_downloader_by_name(self, name: str) -> Optional[Downloader]:
        """Attempt to find a registered Downloader by its name.  Raises error if it cannot be found."""
        if downloader := self._instances.get(name):
            return downloader
        raise InvalidDownload(f'Cannot find downloader with name {name}')

    def get_or_create_download(self, session: Session, url: str, reset_attempts: bool = False,
                               override_skip: bool = False) -> Download:
        """Get a Download by its URL, if it cannot be found create one."""
        if not url:
            raise ValueError('Download must have a URL')

        if download := Download.get_by_url(session, url):
            if reset_attempts:
                download.attempts = 0
            return download

        if self.is_skipped(url):
            if override_skip is True:
                self.remove_from_skip_list(url)
            else:
                raise InvalidDownload(
                    f'Refusing to download {url} because it is in the download_manager.yaml skip list')
        download = Download(url=url, status='new')
        session.add(download)
        return download

    def create_downloads(self, session: Session, urls: List[str], downloader_name: str,
                         reset_attempts: bool = False, sub_downloader_name: str = None,
                         destination: str | pathlib.Path = None, tag_names: List[str] = None, settings: dict = None,
                         override_skip: bool = False) \
            -> List[Download]:
        """Schedule all URLs for download.  If one cannot be downloaded, none will be added."""
        if not urls or not all(urls):
            raise ValueError(f'Download must have a URL: {urls=}')
        logger.debug(f'Attempting to create {len(urls)} new downloads')

        # Ensure all Tags exist before creating downloads.
        if tag_names:
            from wrolpi.tags import Tag
            existing_tag_names = {name for name, in session.query(Tag.name).filter(Tag.name.in_(tag_names))}
            missing_tag_names = set(tag_names) - existing_tag_names
            if missing_tag_names:
                raise ValidationError(f'Tag does not exist: {missing_tag_names.pop()}')

        downloads = []
        # Throws an error if no downloader is found.
        downloader = self.find_downloader_by_name(downloader_name)

        if destination:
            destination = pathlib.Path(destination) if isinstance(destination, str) else destination
            if not destination.is_absolute():
                destination = get_absolute_media_path(destination)

        if settings and settings.get('skip_already_downloaded') and urls:
            # Filter out URLs that already exist on disk (FileGroup.url) or as a completed Download.
            existing_urls = {fg.url for fg in downloader.already_downloaded(session, *urls) if fg.url}
            existing_urls.update(
                row[0] for row in session.query(Download.url)
                .filter(Download.url.in_(urls), Download.status == DownloadStatus.complete)
            )
            if existing_urls:
                urls = [u for u in urls if u not in existing_urls]
                logger.info(f'Skipped {len(existing_urls)} URL(s) already downloaded')
                if not urls:
                    logger.info('All requested URLs were already downloaded; nothing to queue')

        for url in urls:
            if url in get_download_manager_config().skip_urls and override_skip:
                # User manually entered this download, remove it from the skip list.
                self.remove_from_skip_list(url)
            elif url in get_download_manager_config().skip_urls:
                self.log_warning(f'Skipping {url} because it is in the download_manager.yaml skip list.')
                continue

            download = self.get_or_create_download(session, url, override_skip=override_skip)
            # Download may have failed, try again.
            download.renew(reset_attempts=reset_attempts)
            download.destination = destination or None
            download.downloader = downloader_name
            download.sub_downloader = sub_downloader_name
            download.tag_names = tag_names or None
            # Preserve existing settings, unless new settings are provided.
            download.settings = settings if settings is not None else download.settings
            if download.frequency and download.settings and (collection_id := download.settings.get('collection_id')):
                # Attach a recurring download to its Collection.
                download.collection_id = download.collection_id or collection_id

            downloads.append(download)

        logger.debug(f'Created {len(downloads)} new downloads')

        session.flush(downloads)
        # Save the config once the new Downloads are committed (see `_save_downloads_config_after_commit`).
        session.info[SAVE_DOWNLOADS_CONFIG_AFTER_COMMIT] = True
        try:
            from wrolpi import perpetual
            if perpetual.IN_PERPETUAL_PROCESS or PYTEST:
                # Start downloading ASAP.  Only the perpetual process runs downloads; a request worker leaves
                # them for perpetual_download_worker's next cycle (a few seconds) rather than running a download
                # inside the API worker.
                background_task(self.dispatch_downloads())
        except RuntimeError:
            # Event loop isn't running.  Probably testing?
            if not PYTEST:
                self.log_info(f'Unable to queue downloads after creating {len(downloads)} download(s).')

        return downloads

    def create_download(self, session: Session, url: str, downloader_name: str, reset_attempts: bool = False,
                        sub_downloader_name: str = None, destination: str | pathlib.Path = None,
                        tag_names: List[str] = None, settings: Dict = None,
                        override_skip: bool = False) -> Download:
        """Schedule a URL for download.  If the URL failed previously, it may be retried."""
        downloads = self.create_downloads(session, [url], downloader_name=downloader_name,
                                          reset_attempts=reset_attempts, sub_downloader_name=sub_downloader_name,
                                          destination=destination, tag_names=tag_names, settings=settings,
                                          override_skip=override_skip)
        return downloads[0]

    def recurring_download(self, session: Session, url: str, frequency: int, downloader_name: str,
                           sub_downloader_name: str = None, reset_attempts: bool = False,
                           destination: str | pathlib.Path = None, tag_names: List[str] = None,
                           settings: Dict = None, collection_id: int = None,
                           override_skip: bool = False, commit: bool = True) -> Download:
        """Schedule a recurring download.  `commit`: False only flushes (the caller's write commits)."""
        if not frequency or not isinstance(frequency, int):
            raise ValueError('Recurring download must have a frequency!')

        from wrolpi.scrape_downloader import ScrapeHTMLDownloader
        if downloader_name == ScrapeHTMLDownloader.name and frequency:
            raise InvalidDownload(f'Cannot schedule recurring download for {downloader_name=}')

        download, = self.create_downloads(session, [url, ], downloader_name=downloader_name,
                                          reset_attempts=reset_attempts, sub_downloader_name=sub_downloader_name,
                                          destination=destination, tag_names=tag_names, settings=settings,
                                          override_skip=override_skip)
        download.frequency = frequency
        if collection_id:
            download.collection_id = collection_id

        # Only recurring Downloads can be Collection Downloads - look up via Channel.
        from modules.videos.models import Channel
        if channel := Channel.get_by_url(session, url=download.url):
            download.collection_id = channel.collection_id

        if commit:
            session.commit()
        else:
            session.flush([download])

        # A Collection's config lists its Downloads.  Creating one from the download form attaches it
        # to a Collection, so save that Collection's config the same way editing a Download does.
        if download.collection_id:
            kinds = collection_kinds(download)
            if 'channel' in kinds:
                from modules.videos.lib import save_channels_config
                save_channels_config.activate_switch()
            if 'domain' in kinds:
                from modules.archive.lib import save_domains_config
                save_domains_config.activate_switch()
            if 'repo' in kinds:
                from modules.repos.lib import save_repos_config
                save_repos_config.activate_switch()

        return download

    def update_download(self, session: Session, id_: int, url: str, downloader: str,
                        destination: str | pathlib.Path = None, tag_names: List[str] = None,
                        sub_downloader: str | None = None, frequency: int = None,
                        settings: Dict = None, collection_id: int = None) -> Download:
        download = Download.find_by_id(session, id_)
        # A once-download has no frequency; a frequency of 0 ("Once") is never stored as an interval.
        frequency = frequency or None
        if collection_id and not frequency:
            raise InvalidDownload(f'A once-download cannot be associated with a Collection')
        download.url = url
        download.downloader = downloader
        download.frequency = frequency
        # Preserve existing settings, unless new settings are provided.
        download.settings = settings if settings is not None else download.settings
        # Use provided params even if empty.
        download.destination = destination or None
        download.tag_names = tag_names or None
        download.sub_downloader = sub_downloader or None
        # Update Collection relationship
        download.collection_id = collection_id

        save_downloads_config.activate_switch()
        # A Collection's config lists its Downloads; the Collection it left, and the one it is in now.
        kinds = collection_kinds(download)
        if 'channel' in kinds:
            from modules.videos.lib import save_channels_config
            save_channels_config.activate_switch()
        if 'domain' in kinds:
            from modules.archive.lib import save_domains_config
            save_domains_config.activate_switch()
        if 'repo' in kinds:
            from modules.repos.lib import save_repos_config
            save_repos_config.activate_switch()

        return download

    @wrol_mode_check
    async def dispatch_downloads(self):
        """Dispatch Sanic signals to start downloads.  This only starts as many downloads as the
         SIMULTANEOUS_DOWNLOAD_DOMAINS variable."""
        if reason := self.blocked_start_reason():
            # Don't queue downloads when blocked.  Log the reason only when it changes so the
            # 5-second dispatch cadence doesn't flood the logs (and the transition into/out of a
            # blocked state stays visible).
            if reason != self._last_block_reason:
                self._last_block_reason = reason
                self.log_debug(f'dispatch_downloads skipped: {reason}')
            return
        if self._last_block_reason is not None:
            # Just became unblocked; record the transition.
            self._last_block_reason = None
            self.log_debug('dispatch_downloads unblocked: downloading is allowed')

        if (domains := len(self.processing_domains)) > SIMULTANEOUS_DOWNLOAD_DOMAINS:
            self.log_debug(
                f'Unable to queue downloads because there are more domains than workers: {domains} >= 4')
            return

        # Find download whose domain isn't already being downloaded.
        try:
            await self._dispatch_new_downloads()
        except OperationalError as e:
            if 'locked' in str(e).lower():
                # Transient SQLite write contention (e.g. the burst of RSS catalog refreshes,
                # download claims, and config saves right after downloading is enabled at startup).
                # This dispatch cycle is a no-op; the perpetual worker retries on its next cycle, so
                # don't raise -- a raised error here floods the logs with tracebacks (and trips the
                # traceback renderer's "Variable inspector failed" noise) for a self-healing condition.
                self.log_debug('dispatch_downloads skipped: database is locked (will retry next cycle)')
                return
            raise

    async def _dispatch_new_downloads(self):
        """Claim and dispatch the next batch of `new` downloads.  Split out from `dispatch_downloads`
        so a transient "database is locked" can be handled there without retrying the signal
        dispatches inside this transaction.

        This is a read-then-write transaction (it reads the `new` downloads, then claims each by
        setting `last_download_attempt`), so it must hold the write lock from BEGIN -- which
        `get_db_session(commit=True)` does."""
        # Downloads claimed this cycle: dicts of (download_id, download_url, domain).  Two things are
        # deferred until AFTER the immediate (write) transaction below commits:
        #   * `_add_processing_domain` — it mutates shared, non-transactional state, so adding it
        #     before commit would leak the domain forever if the transaction fails (dispatch is then
        #     skipped and no signal handler ever runs to release it);
        #   * starting `signal_download_download` — starting it inside the transaction deadlocks, because it
        #     opens its own write session (also `BEGIN IMMEDIATE`, inheriting `_immediate_txn`) and blocks on
        #     the write lock this transaction still holds, timing out after `busy_timeout` with "database is
        #     locked" so no download ever starts.
        # `claimed` tracks the domains taken this cycle so the loop's own dedup / concurrency cap
        # still holds even though `processing_domains` is not mutated until after commit.
        to_dispatch = []
        claimed = []
        with get_db_session(commit=True) as session:
            new_downloads = list(session.query(Download).filter(
                Download.status == 'new',
                Download.domain not in self.processing_domains,
            ).order_by(
                Download.frequency.is_(None),
                Download.frequency,
                Download.id))
            count = 0
            download_wait = get_wrolpi_config().download_wait
            # Daily download limits.  A value of None/0 means unlimited.  Recurring downloads (Channel/RSS
            # catalog updates) are never gated and never counted; only their non-recurring children and
            # one-off downloads count.
            #
            # This is a best-effort soft cap, not a hard quota.  The count is read from the DB and the slot is
            # claimed (last_download_attempt set) inside this dispatch transaction.  The steady-state dispatcher
            # (perpetual_download_worker) is single-process and self-serializing, so it never races itself; but
            # create_downloads fires a background dispatch_downloads() to "start ASAP", which can overlap this
            # cycle in another worker and read the same pre-commit count.  At a limit boundary that can leak a
            # small, bounded overshoot (paced at one download per domain per cycle); it self-corrects the next
            # cycle once last_download_attempt is committed and visible.  Enforcing a strict cap would require
            # coordinating the count in shared_ctx with cross-process locking, which is not warranted here.
            limit_per_domain = get_wrolpi_config().download_daily_limit_per_domain or 0
            limit_global = get_wrolpi_config().download_daily_limit_global or 0
            global_count, domain_counts = 0, {}
            if limit_per_domain or limit_global:
                global_count, domain_counts = self.daily_download_counts(session)
            rate_limited_domains = {}  # Track domains we've already checked for rate limiting
            limits_enabled = bool(limit_per_domain or limit_global)
            # Diagnostic: per-cycle snapshot + a tally of why due downloads were NOT dispatched.  Only
            # emitted when there is actually due work, so it is bounded (recurring downloads only
            # appear here once renewed to `new`).  `processing_domains` is the prime suspect for a
            # stall: a dispatch that dies without cleanup leaks a slot, blocking that domain (and,
            # once 4 leak, everything) with no other symptom.
            skip_reasons: Dict[str, int] = {}
            if new_downloads:
                self.log_debug(
                    f'_dispatch_new_downloads: {len(new_downloads)} new download(s); '
                    f'processing_domains={list(self.processing_domains)}; '
                    f'daily global_count={global_count}/{limit_global or "unlimited"}; download_wait={download_wait}s')
            for download in new_downloads:
                domain = download.domain
                is_recurring = download.frequency is not None
                # Non-recurring downloads with limits enabled are grouped by their normalized domain.
                limit_domain = self._normalize_download_domain(download) \
                    if (limits_enabled and not is_recurring) else None
                if domain not in self.processing_domains and domain not in claimed and (
                        len(self.processing_domains) + len(claimed)) < SIMULTANEOUS_DOWNLOAD_DOMAINS:
                    # Daily download limits (recurring downloads bypass the gate entirely).
                    if limit_domain is not None:
                        if limit_global and global_count >= limit_global:
                            # Global daily limit reached; skip all remaining counted downloads this cycle.
                            skip_reasons['global daily limit'] = skip_reasons.get('global daily limit', 0) + 1
                            continue
                        if limit_per_domain and domain_counts.get(limit_domain, 0) >= limit_per_domain:
                            # This domain hit its daily limit; other domains may still have room.
                            skip_reasons['per-domain daily limit'] = skip_reasons.get('per-domain daily limit', 0) + 1
                            continue

                    # Per-domain rate limiting.
                    if download_wait and download_wait > 0:
                        try:
                            last_completed = api_app.shared_ctx.domain_last_download.get(domain, 0)
                            if last_completed > 0:
                                elapsed = time.time() - last_completed
                                if elapsed < download_wait:
                                    # Track this domain as rate-limited (count pending downloads)
                                    rate_limited_domains[domain] = rate_limited_domains.get(domain, 0) + 1
                                    continue  # Skip this domain, try next
                        except (AttributeError, RuntimeError):
                            pass  # shared_ctx not initialized

                    # Record the attempt time now (in this committed session) so the next dispatch cycle
                    # counts it even before the download's signal handler marks it started.
                    download.last_download_attempt = now()
                    if limit_domain is not None:
                        global_count += 1
                        domain_counts[limit_domain] = domain_counts.get(limit_domain, 0) + 1

                    # Claim now (in the DB via last_download_attempt); the shared processing_domain is
                    # added and the signal dispatched only after this transaction commits.
                    claimed.append(domain)
                    to_dispatch.append(dict(download_id=download.id, download_url=download.url, domain=domain))
                    count += 1
                else:
                    # Domain is already being processed (this cycle or a prior one), or all worker
                    # slots are in use.  A domain that stays here across many cycles points to a
                    # leaked processing_domains slot.
                    reason = 'domain already processing' if (domain in self.processing_domains or domain in claimed) \
                        else 'all download slots in use'
                    skip_reasons[reason] = skip_reasons.get(reason, 0) + 1
            if count:
                self.log_debug(f'Added {count} downloads to queue.')
            if skip_reasons:
                self.log_debug(f'_dispatch_new_downloads skipped {sum(skip_reasons.values())} due download(s): '
                               f'{skip_reasons}')
            # Log rate-limited domains once per dispatch cycle.
            for domain, pending_count in rate_limited_domains.items():
                try:
                    last_completed = api_app.shared_ctx.domain_last_download.get(domain, 0)
                    elapsed = time.time() - last_completed
                    remaining = download_wait - elapsed
                    self.log_debug(f'Rate limiting {domain}: {remaining:.1f}s remaining ({pending_count} pending)')
                except (AttributeError, RuntimeError):
                    pass

        # The immediate (write) transaction has now committed and released the write lock.  Claim the
        # shared processing_domain and start each download as its own task: doing both here (not inside
        # the txn) means a failed transaction leaks nothing, and the download's write session cannot
        # deadlock against a lock we no longer hold.  (Plain tasks, not Sanic signals: the perpetual
        # process has no Sanic server, so it has no finalized signal router.)
        for context in to_dispatch:
            self._add_processing_domain(context.pop('domain'))
            background_task(signal_download_download(**context))

    async def do_downloads(self):
        """Schedule any downloads that are new.

        Warning: Downloads will still be running even after this returns!  See `wait_for_all_downloads`.
        """
        if self.blocked_start_reason():
            return

        try:
            self.renew_recurring_downloads()
        except Exception as e:
            self.log_error(f'Unable to renew downloads!', exc_info=e)

        try:
            self.renew_deferred_once_downloads()
        except Exception as e:
            self.log_error(f'Unable to renew deferred once downloads!', exc_info=e)

        try:
            self.delete_old_once_downloads()
        except Exception as e:
            self.log_error(f'Unable to delete old downloads!', exc_info=e)

        await self.dispatch_downloads()

    async def wait_for_all_downloads(self, timeout: int = 10):
        """Signals start of all pending Downloads, waits for all Downloads to be processed.

        @param timeout: Give up waiting after this many seconds.
        @raises TimeoutError: If timeout is exceeded.

        @warning: THIS METHOD IS FOR TESTING.
        """
        with timer('wait_for_all_downloads', level='trace'):
            # Use real datetime.now to avoid `fake_now`.
            start = datetime.now()

            while (datetime.now() - start).total_seconds() < timeout:
                # Send out download signals.
                await self.dispatch_downloads()

                # Wait for processes to start.
                await asyncio.sleep(0.1)

                await await_switches()

                # Break out of loop only when all downloads have been processed.
                with get_db_session() as session:
                    statuses = {i.status for i in self.get_downloads(session)}
                    if DownloadStatus.new not in statuses and DownloadStatus.pending not in statuses:
                        # All downloads must be complete/deferred/failed.
                        break
            else:
                raise TimeoutError('Downloads never finished!')

    @staticmethod
    def retry_downloads(session: Session, reset_attempts: bool = False, include_failed: bool = True):
        """Set any incomplete Downloads to `new` so they will be retried.  The caller commits.

        @param reset_attempts: Will set `download.attempts` to 0 if True.
        @param include_failed: Also renew failed Downloads (the user's Retry); startup leaves them failed.
        """
        values = dict(status=DownloadStatus.new, attempts=0) if reset_attempts else dict(status=DownloadStatus.new)
        statuses = [DownloadStatus.pending, DownloadStatus.deferred]
        if include_failed:
            statuses.append(DownloadStatus.failed)
        retried = session.query(Download) \
            .filter(Download.status.in_(statuses)) \
            .update(values, synchronize_session=False)
        if retried:
            # A bulk update is not flushed: count it.  `status` is saved only by download_manager.yaml.
            count_config_change(session, DownloadManagerConfig.file_name)

    def retry_downloads_on_startup(self):
        """Startup is not a request: retry incomplete Downloads in a short write transaction of its own.

        A failed once-download gave up (`UnrecoverableDownloadError`, or its downloader's attempt limit) and stays
        failed: renewed, it only failed again at every boot, with a traceback in the log each time."""
        with get_db_session(commit=True) as session:
            self.retry_downloads(session, include_failed=False)

    def get_new_downloads(self, session: Session) -> Generator[Download, None, None]:
        """
        Get all "new" downloads.  This method fetches the first download each iteration, so it will fetch downloads
        that were created after calling it.
        """
        last = None
        while True:
            download = session.query(Download).filter_by(status='new').order_by(Download.id).first()
            if not download:
                return
            if download == last:
                # Got the last download again.  Is something wrong?
                return
            last = download
            yield download

    def get_recurring_downloads(self, session: Session, limit: int = None):
        """Get all Downloads that will be downloaded in the future.

        `info_json` is not loaded: it can be megabytes per row, and the download manager scans these
        rows every cycle without reading it.  It loads on access."""
        query = session.query(Download).options(defer(Download.info_json)).filter(
            Download.frequency != None  # noqa
        ).order_by(
            Download.next_download,  # Sort recurring by which will occur first, then by frequency.
            Download.frequency,  # Sort by frequency if the next_download is the same.
        )
        if limit:
            query = query.limit(limit)
        downloads = query.all()
        return downloads

    def get_once_downloads(self, session: Session, limit: int = None):
        """Get all Downloads that will not reoccur.

        `info_json` is not loaded, see `get_recurring_downloads`."""
        query = session.query(Download).options(defer(Download.info_json)).filter(
            Download.frequency == None  # noqa
        ).order_by(
            Download.last_successful_download.desc(),
            Download.id,
        )
        if limit:
            query = query.limit(limit)
        downloads = query.all()
        return downloads

    def renew_recurring_downloads(self):
        """Mark any recurring downloads that are due for download as "new".  Start a download."""
        now_ = now()

        # Decide what is due in a read session.  This runs every download-manager cycle and scans
        # every recurring Download -- with a `calculate_next_download` query per row that lacks one
        # -- so it must not hold the write lock, least of all on the usual cycle where nothing is
        # due.  WAL readers block nobody.
        due_ids = list()
        calculated = dict()
        with get_db_session() as session:
            for download in self.get_recurring_downloads(session):
                # A new download may not have a `next_download`, create it if necessary.
                next_download = download.next_download or self.calculate_next_download(session, download)
                if next_download != download.next_download:
                    calculated[download.id] = next_download
                if next_download < now_ and download.status not in (
                        DownloadStatus.new, DownloadStatus.pending):
                    due_ids.append(download.id)

        if not due_ids and not calculated:
            return

        # Take the write lock only for the rows that change.  A row's status may have moved on since
        # the read above (the dispatcher claims downloads constantly), so re-check it here.
        due = set(due_ids)
        with get_db_session(commit=True) as session:
            renewed_count = 0
            for download in session.query(Download).filter(Download.id.in_(due | set(calculated))):
                if (next_download := calculated.get(download.id)) is not None:
                    download.next_download = download.next_download or next_download
                if download.id in due and download.status not in (DownloadStatus.new, DownloadStatus.pending):
                    download.renew()
                    renewed_count += 1

            if renewed_count:
                self.log_debug(f'Renewed {renewed_count} recurring downloads')

    def renew_deferred_once_downloads(self):
        """Mark any deferred once-downloads whose backoff has elapsed as "new" so they are retried.

        `renew()` is called without `reset_attempts` so `calculate_next_download`'s backoff keeps growing."""
        now_ = now()

        # Decide what is due in a read session so the usual cycle (nothing due) never takes the write
        # lock.  See `renew_recurring_downloads` for why the read and write are split.  The status filter
        # runs in SQL because deferred once-downloads are few; the datetime comparison runs in Python to
        # match how the rest of this class compares `next_download`.
        with get_db_session() as session:
            due_ids = [i.id for i in session.query(Download).filter(
                Download.frequency == None,  # noqa
                Download.status == DownloadStatus.deferred,
            ) if i.next_download and i.next_download < now_]

        if not due_ids:
            return

        with get_db_session(commit=True) as session:
            renewed_count = 0
            for download in session.query(Download).filter(Download.id.in_(due_ids)):
                # A row's status may have moved on since the read above (the dispatcher claims
                # downloads constantly), so re-check it here.
                if download.is_deferred:
                    download.renew()
                    renewed_count += 1

            if renewed_count:
                self.log_debug(f'Renewed {renewed_count} deferred once downloads')

    @staticmethod
    def get_downloads(session: Session) -> List[Download]:
        downloads = list(session.query(Download).all())
        return downloads

    def delete_download(self, session: Session, download_id: int):
        """Delete a Download.  Returns True if a Download was deleted, otherwise return False."""
        if download := Download.get_by_id(session, download_id):
            # This saves the config twice.
            download.delete()
            return True
        return False

    def restart_download(self, session: Session, download_id: int) -> Download:
        """Renews a download and resets its download attempts."""
        download = Download.find_by_id(session, download_id)
        download.renew(reset_attempts=True)
        session.commit()

        return download

    def kill_download(self, session: Session, download_id: int):
        """Fail a Download. If it is pending, kill the Downloader so the download stops.  The caller commits."""
        logger.info(f'Killing Download: {download_id}')
        download_manager_data = api_app.shared_ctx.download_manager_data.copy()
        download_manager_data['killed_downloads'] = download_manager_data['killed_downloads'] + [download_id, ]
        api_app.shared_ctx.download_manager_data.update(download_manager_data)

        if download := Download.get_by_id(session, download_id):
            download.error = 'User stopped this download'
            download.fail()

    @staticmethod
    def unkill_download(download_id: int):
        """Remove a Download from the killed_downloads list.  This allows it to be run again."""
        download_manager_data = api_app.shared_ctx.download_manager_data.copy()
        download_manager_data['killed_downloads'] = \
            [i for i in download_manager_data['killed_downloads'] if i != download_id]
        api_app.shared_ctx.download_manager_data.update(download_manager_data)

    FINISHED_STATUSES = (DownloadStatus.complete, DownloadStatus.failed)

    def delete_old_once_downloads(self):
        """Delete all once-downloads that have expired.

        Do not delete downloads that are new, or should be tried again."""
        count = 0
        with get_db_session(commit=True) as session:
            downloads = self.get_once_downloads(session)
            one_month = now() - timedelta(days=30)
            for download in downloads:
                if download.status in self.FINISHED_STATUSES and download.last_successful_download and \
                        download.last_successful_download < one_month:
                    session.delete(download)
                    count += 1
        if count:
            self.log_debug(f'Deleted {count} once downloads')

    def list_downloaders(self) -> List[Downloader]:
        """Return a list of the Downloaders available on this Download Manager."""
        return [i for i in self.instances if i.listable]

    # Downloads should be sorted by their status in a particular order.
    _status_order = '''CASE
                        WHEN (status = 'pending') THEN 0
                        WHEN (status = 'failed') THEN 1
                        WHEN (status = 'new') THEN 2
                        WHEN (status = 'deferred') THEN 3
                        WHEN (status = 'complete') THEN 4
                    END'''

    @staticmethod
    def _parse_fe_download_row(download: dict) -> dict:
        """Raw cursor rows return JSON columns as text and datetimes as naive strings; restore
        the Python types the frontend serialization expects."""
        from wrolpi.db import parse_db_datetime
        for key in ('settings', 'tag_names'):
            if isinstance(download.get(key), str):
                download[key] = json.loads(download[key])
        for key in ('last_successful_download', 'next_download'):
            if download.get(key):
                download[key] = parse_db_datetime(download[key])
        return download

    def get_fe_downloads(self, session: Session):
        """Get downloads for the Frontend.  Uses raw SQL for faster result."""
        # Use custom SQL because SQLAlchemy is slow.
        with session_curs(session) as curs:
            stmt = f'''
                SELECT
                    attempts,
                    collection_id,
                    destination,
                    downloader,
                    error,
                    frequency,
                    id,
                    last_successful_download,
                    location,
                    next_download,
                    settings,
                    status,
                    sub_downloader,
                    tag_names,
                    url
                FROM download
                WHERE frequency IS NOT NULL
                ORDER BY
                    {self._status_order},
                    next_download NULLS LAST,
                    frequency
            '''
            curs.execute(stmt)
            recurring_downloads = [self._parse_fe_download_row(dict(i)) for i in curs.fetchall()]

            stmt = f'''
                SELECT
                    attempts,
                    destination,
                    downloader,
                    error,
                    frequency,
                    id,
                    last_successful_download,
                    location,
                    next_download,
                    settings,
                    status,
                    tag_names,
                    url,
                    -- The Downloads list names a torrent once its name is known (not just its hash).
                    CASE WHEN downloader = 'torrent'
                            AND json_extract(info_json, '$.name') != json_extract(info_json, '$.torrent_hash')
                        THEN json_extract(info_json, '$.name') END AS torrent_name
                FROM download
                WHERE frequency IS NULL
                ORDER BY
                    {self._status_order},
                    last_successful_download DESC NULLS FIRST,
                    id
                LIMIT 100
            '''
            curs.execute(stmt)
            once_downloads = [self._parse_fe_download_row(dict(i)) for i in curs.fetchall()]

            stmt = '''
                   SELECT COUNT(id) FILTER (
                       WHERE frequency IS NULL
                           AND (status = 'pending' OR status = 'new')
                       )
                   FROM download \
                   '''
            curs.execute(stmt)
            pending_once_downloads = curs.fetchone()[0]

        try:
            progress_data = dict(api_app.shared_ctx.download_manager_data.get('download_progress', {}))
        except Exception:
            progress_data = {}
        for download in once_downloads + recurring_downloads:
            if download['id'] in progress_data:
                download['progress'] = progress_data[download['id']]

        data = dict(
            recurring_downloads=recurring_downloads,
            once_downloads=once_downloads,
            pending_once_downloads=pending_once_downloads,
        )
        return data

    def get_summary(self, session: Session) -> dict:
        """
        Get a summary of what Downloads are happening as well as the status of the DownloadManager.
        """
        from sqlalchemy import func

        pending_downloads, recurring_downloads = session.query(
            func.count(Download.id).filter(Download.status == DownloadStatus.pending),
            func.count(Download.id).filter(Download.frequency != None),  # noqa
        ).one()
        daily_limit_reached = self.daily_limit_reached(session)
        summary = dict(
            pending=pending_downloads,
            recurring=recurring_downloads,
            disabled=self.is_disabled,
            stopped=self.is_stopped,
            outside_download_window=self.outside_download_window,
            daily_limit_reached=daily_limit_reached,
        )
        return summary

    def daily_limit_reached(self, session: Session) -> bool:
        """True when due (`new`, non-recurring) downloads exist and every one of them is blocked by the
        daily download limits.  This is what the UI uses to explain a stalled-looking queue; partial
        blockage (some domains capped, others still downloading) does not count."""
        limit_per_domain = get_wrolpi_config().download_daily_limit_per_domain or 0
        limit_global = get_wrolpi_config().download_daily_limit_global or 0
        if not limit_per_domain and not limit_global:
            return False

        due_downloads = session.query(Download).filter(
            Download.status == DownloadStatus.new,
            Download.frequency.is_(None),
        ).all()
        if not due_downloads:
            return False

        global_count, domain_counts = self.daily_download_counts(session)
        if limit_global and global_count >= limit_global:
            return True
        if limit_per_domain:
            return all(domain_counts.get(self._normalize_download_domain(download), 0) >= limit_per_domain
                       for download in due_downloads)
        return False

    @staticmethod
    def calculate_next_download(session: Session, download: Download) -> Optional[datetime]:
        """
        If the download is "deferred", download soon.  But, slowly increase the time between attempts.

        If the download is "complete" and the download has a frequency, schedule the download in it's next iteration.
        (Next week, month, etc.)

        When multiple same-frequency downloads are overdue (e.g., after service restart), they are spread
        dynamically from NOW using zig_zag. The most overdue download (by last_successful_download) runs
        immediately, others are spread across the frequency period.
        """
        if download.is_deferred:
            # Increase next_download slowly at first, then by large gaps later.  The largest gap is the download
            # frequency.
            hours = 3 ** (download.attempts or 1)
            seconds = hours * Seconds.hour
            if download.frequency:
                seconds = min(seconds, download.frequency)
            # Spread retries that failed together.
            seconds += random.uniform(0, seconds * DEFERRED_RETRY_JITTER)
            if download.frequency:
                # A recurring download is never retried later than its own frequency.
                seconds = min(seconds, download.frequency)
            delta = timedelta(seconds=seconds)
            return now() + delta

        if not download.frequency:
            return None
        if not download.id:
            raise ValueError('Cannot get next download when Download is not in DB.')

        freq = download.frequency
        now_ = now()

        # Get all downloads with same frequency, ordered by last_successful_download
        # (NULL/oldest first - these are most overdue)
        same_freq_downloads = session.query(Download).options(defer(Download.info_json)).filter_by(
            frequency=freq).order_by(
            Download.last_successful_download.asc().nullsfirst(),
            Download.id  # Tiebreaker for consistent ordering
        ).all()

        # Identify overdue downloads (next_download in past, NOT new downloads with NULL next_download)
        overdue_downloads = [
            d for d in same_freq_downloads
            if d.next_download is not None and d.next_download < now_
        ]

        # New download added while others are overdue: run immediately
        if download.next_download is None and len(overdue_downloads) >= 1:
            return now_

        # Multiple overdue: spread dynamically from NOW using zig_zag.  A download that just completed is not
        # overdue (its stale `next_download` is the slot it just ran in), so it waits for its next iteration;
        # otherwise it may get a slot minutes away and hold the domain's rate-limit slot while the rest starve.
        if len(overdue_downloads) > 1 and download in overdue_downloads and not download.is_complete:
            overdue_index = overdue_downloads.index(download)

            # Most overdue runs immediately
            if overdue_index == 0:
                return now_

            # Others spread across frequency period from NOW using zig_zag
            end_time = now_ + timedelta(seconds=freq)
            zagger = zig_zag(now_, end_time)
            slots = [slot for slot, _ in zip(zagger, range(len(overdue_downloads)))]
            return slots[overdue_index]

        # Normal case: use fixed iteration boundaries with zig_zag
        # Keep this Download in it's position within the like-frequency downloads.
        downloads = [i for i, in session.query(Download.id).filter_by(frequency=freq).order_by(Download.id)]
        index = downloads.index(download.id)

        # Download was successful.  Spread the same-frequency downloads out over their iteration.
        start_date = datetime(2000, 1, 1).replace(tzinfo=pytz.UTC)
        # Weeks/months/etc. since start_date.
        iterations = ((now_ - start_date) // freq).total_seconds()
        # Download slots start the next nearest iteration since 2000-01-01.
        # For example, if a weekly download was performed on 2000-01-01 it will get the same slot within
        # 2000-01-01 to 2000-01-08.
        start_date = start_date + timedelta(seconds=(iterations * freq) + freq)
        end_date = start_date + timedelta(seconds=freq)
        # Get this downloads position in the next iteration.  If a download is performed at the 3rd slot this week,
        # it will be downloaded the 3rd slot of next week.
        zagger = zig_zag(start_date, end_date)
        return [i for i, j in zip(zagger, range(len(downloads)))][index]

    @staticmethod
    def _delete_downloads(session: Session, once: bool = False, status: str = None, returning=Download.id) -> List:
        """Delete matching Downloads; returns the requested column of the deleted rows.

        (SQLAlchemy 1.3's SQLite dialect does not support DELETE ... RETURNING, so the values are
        selected before deleting, in the same transaction.)"""
        query = session.query(returning)
        delete = Download.__table__.delete()
        if once:
            query = query.filter(Download.frequency == None)  # noqa
            delete = delete.where(Download.frequency == None)  # noqa
        if status:
            query = query.filter(Download.status == status)
            delete = delete.where(Download.status == status)
        values = [i for i, in query.all()]
        session.execute(delete)
        # A Core delete is not flushed, so count it for download_manager.yaml (wrolpi.config_version).
        count_config_change(session, DownloadManagerConfig.file_name)
        return values

    def delete_completed(self, session: Session) -> List[int]:
        """Delete any completed download records."""
        deleted_ids = self._delete_downloads(session, once=True, status=DownloadStatus.complete)
        session.commit()
        return deleted_ids

    def delete_once(self, session: Session):
        """Delete all once-download records."""
        deleted_ids = self._delete_downloads(session, once=True)
        session.commit()
        save_downloads_config.activate_switch()
        return deleted_ids

    def delete_downloads_by_ids(self, session: Session, download_ids: List[int]) -> List[int]:
        """Delete specific downloads by their IDs."""
        if not download_ids:
            return []
        deleted_ids = [i for i, in session.query(Download.id).filter(Download.id.in_(download_ids)).all()]
        # A Core delete is not flushed: count it.
        count_download_changes(session, deleted_ids)
        session.execute(Download.__table__.delete().where(Download.id.in_(deleted_ids)))
        session.commit()
        save_downloads_config.activate_switch()
        return deleted_ids

    def retry_downloads_by_ids(self, session: Session, download_ids: List[int]) -> int:
        """Retry specific downloads by their IDs. Returns the number of downloads renewed."""
        if not download_ids:
            return 0
        downloads = session.query(Download).filter(Download.id.in_(download_ids)).all()
        count = 0
        for download in downloads:
            if download.status in (DownloadStatus.failed, DownloadStatus.deferred):
                download.renew(reset_attempts=True)
                count += 1
        session.commit()
        return count

    def clear_completed_by_ids(self, session: Session, download_ids: List[int]) -> List[int]:
        """Clear (delete) specific completed once-downloads by their IDs."""
        if not download_ids:
            return []
        from sqlalchemy import and_
        conditions = and_(
            Download.id.in_(download_ids),
            Download.status == DownloadStatus.complete,
            Download.frequency == None  # noqa - only once-downloads
        )
        deleted_ids = [i for i, in session.query(Download.id).filter(conditions).all()]
        session.execute(Download.__table__.delete().where(conditions))
        session.commit()
        return deleted_ids

    @staticmethod
    def is_skipped(*urls: str) -> bool:
        if skip_list := get_download_manager_config().skip_urls:
            return all(i in skip_list for i in urls)
        return False

    @staticmethod
    def add_to_skip_list(*urls: str):
        get_download_manager_config().skip_urls = sorted(list(set(get_download_manager_config().skip_urls) | set(urls)))

    @staticmethod
    def remove_from_skip_list(url: str):
        skip_urls = get_download_manager_config().skip_urls
        if url in skip_urls:
            get_download_manager_config().skip_urls = [i for i in get_download_manager_config().skip_urls if i != url]


# The global DownloadManager.  This should be used everywhere!
download_manager = DownloadManager()


async def signal_download_download(download_id: int, download_url: str):
    """Runs one Download: calls its Downloader based on the download information provided and what is in the DB.

    Started as a background task by `DownloadManager._dispatch_new_downloads` in the perpetual process."""
    from wrolpi.db import get_db_session

    with timer('signal_download_download', 'trace'):
        url = download_url
        # Derive the processing-domain from the URL up front (it is `urlparse(url).netloc`, the same
        # value the dispatcher claimed): the download row may already be gone (deleted after the
        # claim committed), in which case `find_by_id` raises before we could read `download.domain`
        # -- and the `finally` below must still release the claim, or the domain leaks forever.
        download_domain = urlparse(download_url).netloc

        name = f'download_worker'
        worker_logger = logger.getChild(name)

        try:
            worker_logger.debug(f'Got download {download_id}')

            with get_db_session(commit=True) as session:
                # Mark the download as started in new session so the change is committed.
                download = Download.find_by_id(session, download_id)
                download.started()

            downloader: Downloader = download.get_downloader()
            if not downloader:
                worker_logger.warning(f'Could not find downloader for {download.downloader=}')

            try_again = True
            try:
                # Phase-split dispatch.  Caller (us) owns transaction boundaries: a session
                # is opened for prepare_download (committing any pre-flight DB work like
                # destination resolution) and a fresh session for finalize_download (so we
                # don't hold a connection across the long-running execute_download).
                # cancel_wrapper may short-circuit with a DownloadResult instead of an
                # ExecutedX dataclass; subclasses also use that protocol to skip finalize
                # for early-exit cases (e.g. metadata-only video downloads).
                ctx = DownloadContext.production(download_manager, download_id)
                with get_db_session(commit=True) as session:
                    # Re-load the Download attached to this session so prepare_download's mutations
                    # (e.g. VideoDownloader resolving destination/tag_names onto the row) persist; the
                    # `download` loaded above is detached and writes to it would be silently lost.
                    download = Download.find_by_id(session, download_id)
                    prepared = downloader.prepare_download(session, download)
                    # Subclasses with unavoidable async prep work (e.g. VideoDownloader's
                    # extract_info / channel resolution) may declare prepare_download as
                    # `async def`; await the coroutine here.
                    if asyncio.iscoroutine(prepared):
                        prepared = await prepared

                coro = downloader.execute_download(prepared, ctx, download=download)
                executed = await downloader.cancel_wrapper(coro, download, ctx=ctx)
                if isinstance(executed, DownloadResult):
                    # cancel_wrapper or execute_download short-circuited with a result.
                    result = executed
                else:
                    with get_db_session(commit=True) as session:
                        # Re-load the Download attached to this session so finalize_download's mutations
                        # (sub_downloader, info_json, collection_id) are persisted.  The `download` loaded above
                        # is detached (its session has closed), so writes to it would be silently lost.
                        download = Download.find_by_id(session, download_id)
                        result = downloader.finalize_download(session, download, executed)
                        # finalize_download may also be async (same rationale as prepare).
                        if asyncio.iscoroutine(result):
                            result = await result
            except BotBlockedDownloadError as e:
                # Bot detection - stop all pending downloads from this domain.
                worker_logger.warning(f'BotBlockedDownloadError for {url}', exc_info=e)
                result = DownloadResult(success=False, error=str(traceback.format_exc()))
                try_again = False
                # Fail all pending/new downloads from the same domain.
                with get_db_session(commit=True) as fail_session:
                    domain = urlparse(url).netloc
                    siblings = fail_session.query(Download).filter(
                        Download.status.in_(('new', 'pending')),
                        Download.url.contains(f'://{domain}'),
                        Download.id != download_id,
                    ).all()
                    for sibling in siblings:
                        sibling.error = f'Stopped: bot detection or invalid cookies on {domain}'
                        sibling.fail()
                    if siblings:
                        worker_logger.warning(
                            f'Failed {len(siblings)} pending downloads from {domain} due to bot detection')
            except UnrecoverableDownloadError as e:
                # Download failed and should not be retried.
                worker_logger.warning(f'UnrecoverableDownloadError for {url}', exc_info=e)
                result = DownloadResult(success=False, error=str(traceback.format_exc()))
                try_again = False
            except Exception as e:
                worker_logger.warning(f'Failed to download {url}.  Will be tried again later.', exc_info=e)
                result = DownloadResult(success=False, error=str(traceback.format_exc()))

            # If download has error, and not Internet is available, tell the user!
            if result.error and not flags.have_internet.is_set():
                result.error = f'{result.error}\n\nNo internet available!'

            error_len = len(result.error) if result.error else 0
            worker_logger.debug(
                f'Got success={result.success} from {downloader} download_id={download.id} with {error_len=}')

            with get_db_session(commit=True) as session:
                # Modify the download in a new session because downloads may take a long time.
                download: Download = session.query(Download).filter_by(id=download_id).one()
                # Use a new location if provided, keep the old location if no new location is provided, otherwise
                # clear out an outdated location.
                download.location = result.location or download.location or None
                # Clear any old errors if the download succeeded.
                download.error = result.error if result.error else None

                # Set status BEFORE calculating next_download.  calculate_next_download uses
                # the download's status and last_successful_download to determine scheduling.
                # If status is still "pending" (stale), the overdue spread logic can return
                # now() for the most overdue download, causing an infinite re-download loop.
                if result.error and 'outside download window' in result.error:
                    # Download was paused due to window closing; reset to new so it resumes later.
                    download.renew()
                    download.error = result.error
                elif try_again is False and not download.frequency:
                    # Only once-downloads can fail.
                    download.fail()
                elif result.success:
                    download.complete()
                else:
                    download.defer()

                if isinstance(result.retry_seconds, int):
                    download.next_download = now() + timedelta(seconds=result.retry_seconds)
                else:
                    download.next_download = download_manager.calculate_next_download(session, download)

            # Enqueue any child downloads in a separate transaction.  The parent's status is already committed,
            # so a failure here (e.g. an unresolvable sub_downloader) cannot roll it back or leave it silently
            # "pending" — the error is logged and the parent stays finalized.
            if result.downloads:
                try:
                    with get_db_session(commit=True) as session:
                        download = Download.find_by_id(session, download_id)
                        urls = download.filter_excluded(result.downloads)
                        if urls:
                            worker_logger.info(f'Adding {len(urls)} downloads from result of {download.url}')
                            child_settings = dict(result.settings) if result.settings else {}
                            child_settings['parent_download_url'] = download.url
                            download_manager.create_downloads(session, urls,
                                                              downloader_name=download.sub_downloader,
                                                              settings=child_settings, reset_attempts=True)
                except Exception as e:
                    worker_logger.error(f'Failed to enqueue child downloads from {url}', exc_info=e)

            # Remove this domain from the running list.
            download_manager._delete_processing_domain(download_domain)
            # Allow the download to resume.
            download_manager.unkill_download(download_id)
            # Save the config now that the Download has finished.
            save_downloads_config.activate_switch()

            # Record completion time for per-domain rate limiting.
            if download_domain:
                try:
                    api_app.shared_ctx.domain_last_download[download_domain] = time.time()
                except (AttributeError, RuntimeError):
                    pass  # shared_ctx not initialized
        except asyncio.CancelledError as e:
            worker_logger.warning('Canceled!', exc_info=e)
            return
        except Exception as e:
            worker_logger.warning(f'Unexpected error', exc_info=e)
        finally:
            # Remove this domain from the running list.
            if download_domain:
                download_manager._delete_processing_domain(download_domain)
            # Ensure download progress is always cleaned up.
            clear_download_progress(download_id)


@dataclass
class DownloadDictConfig:
    downloader: str
    last_successful_download: str
    next_download: str
    url: str
    frequency: int = None
    settings: dict = None
    status: str = None
    sub_downloader: str = None


@dataclass
class DownloadManagerConfigValidator:
    version: int = None
    downloads: list[DownloadDictConfig] = field(default_factory=list)
    skip_urls: list[str] = field(default_factory=list)


def inheritable_video_defaults() -> dict:
    from modules.videos.lib import _extract_global_inheritable, get_videos_downloader_config
    return _extract_global_inheritable(get_videos_downloader_config())


def _utc(value) -> Optional[datetime]:
    """A config's datetime (or ISO string), in UTC; one without a timezone is assumed to be UTC."""
    if not value:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return (value if value.tzinfo else value.replace(tzinfo=pytz.utc)).astimezone(pytz.utc)


def zim_subscription_for(url: str, frequency: Optional[int]) -> Optional[Tuple[str, str]]:
    """The (name, language) of the ZimSubscription a recurring Kiwix Download belongs to.  None for any other
    Download, including a Kiwix URL that names no known subscription."""
    from modules.zim.lib import zim_download_url_to_name
    if not frequency or not url.startswith('https://download.kiwix.org/'):
        return None
    try:
        return zim_download_url_to_name(url)
    except Exception as e:
        logger.warning(f'Download {url} is not a known Zim subscription: {e}')
        return None


class DownloadsSection(ConfigSection):
    """download_manager.yaml's Downloads, keyed by URL.  A recurring Kiwix Download's ZimSubscription is derived
    from it: `subscription` compares the subscription's (name, language), so a missing, stale or unwanted one is
    corrected."""
    name = 'downloads'

    @staticmethod
    def _row(url, destination, downloader, frequency, last_successful_download, next_download, settings, status,
             sub_downloader, tag_names, subscription, defaults: dict) -> dict:
        return dict(
            destination=str(destination) if destination else None,
            downloader=downloader,
            frequency=frequency or None,
            last_successful_download=_utc(last_successful_download),
            next_download=_utc(next_download),
            # Settings equal to the global defaults are inherited, and not saved.
            settings=DownloadManagerConfig._filter_settings_for_yaml(settings, defaults) or None,
            status=status or DownloadStatus.new,
            sub_downloader=sub_downloader,
            tag_names=list(tag_names) if tag_names else None,
            subscription=tuple(subscription) if subscription else None,
        )

    def file_rows(self, config: dict) -> Tuple[Dict[str, dict], Set[str]]:
        defaults = inheritable_video_defaults()
        rows, invalid = dict(), set()
        for position, data in enumerate(config.get('downloads') or []):
            url = data.get('url') if isinstance(data, dict) else None
            if not url or not isinstance(url, str):
                logger.error(f'Download config entry has no url, skipping: {data!r}')
                # Counted as skipped (see `Unreadable`).
                invalid.add(Unreadable(position))
                continue
            try:
                settings = dict(data.get('settings') or {})
                # An old config kept `destination` and `tag_names` in the settings.
                destination = data.get('destination') or settings.pop('destination', None)
                tag_names = data.get('tag_names') or settings.pop('tag_names', None)
                settings.pop('destination', None)
                settings.pop('tag_names', None)
                # Stored absolute (relative to the media directory), as the database compares it.
                destination = get_absolute_media_path(destination) if destination else None
                rows[url] = self._row(
                    url, destination, data['downloader'], data.get('frequency'),
                    data.get('last_successful_download'), data.get('next_download'), settings, data.get('status'),
                    data.get('sub_downloader'), tag_names, zim_subscription_for(url, data.get('frequency')),
                    defaults)
            except Exception as e:
                logger.error(f'Skipping invalid Download in config: {data}', exc_info=e)
                invalid.add(url)
        # A subscription's name is unique: the first Download listed for it gets it.
        names = set()
        for url, row in rows.items():
            if row['subscription'] and row['subscription'][0] in names:
                logger.warning(f'Download {url} is a second Download for Zim subscription {row["subscription"][0]}')
                row['subscription'] = None
            elif row['subscription']:
                names.add(row['subscription'][0])
        return rows, invalid

    def db_rows(self, session: Session) -> Dict[str, dict]:
        from modules.zim.models import ZimSubscription
        defaults = inheritable_video_defaults()
        query = session.query(
            Download.url, Download.destination, Download.downloader, Download.frequency,
            Download.last_successful_download, Download.next_download, Download.settings, Download.status,
            Download.sub_downloader, Download.tag_names, ZimSubscription.name, ZimSubscription.language,
        ).outerjoin(ZimSubscription, ZimSubscription.download_id == Download.id) \
            .filter(*Download.saved_by_config_filter())
        return {url: self._row(url, *values, subscription=(name, language) if name else None, defaults=defaults)
                for url, *values, name, language in query}

    def upsert(self, session: Session, rows: Dict[str, dict]):
        existing = dict()
        for urls in chunks(rows):
            existing.update({i.url: i for i in session.query(Download).filter(Download.url.in_(urls))})
        values = {url: dict(
            destination=row['destination'],
            downloader=row['downloader'],
            frequency=row['frequency'],
            last_successful_download=row['last_successful_download'],
            next_download=row['next_download'],
            settings=row['settings'] or dict(),
            status=row['status'],
            sub_downloader=row['sub_downloader'],
            tag_names=row['tag_names'],
        ) for url, row in rows.items()}
        if new := [dict(url=url, **i) for url, i in values.items() if url not in existing]:
            # One statement for all new Downloads (a rebuilt database has thousands).  Not flushed: count it.
            session.execute(insert(Download), new)
            count_config_change(session, DownloadManagerConfig.file_name)
        for url, download in existing.items():
            for name, value in values[url].items():
                setattr(download, name, value)
        session.flush()
        self._sync_subscriptions(session, rows)

    @staticmethod
    def _sync_subscriptions(session: Session, rows: Dict[str, dict]):
        """Give each written Download the ZimSubscription its row names, and no other.  A subscription of that name
        on another Download (the URL changed) is moved to this one.  The Download's own columns are the file's."""
        from modules.zim.models import ZimSubscription
        ids = dict()
        for urls in chunks(rows):
            ids.update(session.query(Download.url, Download.id).filter(Download.url.in_(urls)))
        by_download = dict()
        for download_ids in chunks(ids.values()):
            by_download.update({i.download_id: i for i in
                                session.query(ZimSubscription).filter(ZimSubscription.download_id.in_(download_ids))})
        for url, row in rows.items():
            download_id = ids[url]
            current = by_download.get(download_id)
            if current is not None and current.download_id != download_id:
                current = None  # Moved to an earlier row's Download.
            if current is not None and (not row['subscription'] or current.name != row['subscription'][0]):
                session.delete(current)
                session.flush()
                current = None
            if row['subscription']:
                name, language = row['subscription']
                subscription = current or session.query(ZimSubscription).filter_by(name=name).one_or_none() \
                               or ZimSubscription(name=name)
                subscription.language = language
                subscription.download_id = download_id
                session.add(subscription)
        session.flush()

    def delete(self, session: Session, keys: Set[str]):
        for urls in chunks(keys):
            # Re-checked: a once-download may have completed since the snapshot; it is no longer saved.
            for download in session.query(Download).filter(Download.url.in_(urls),
                                                           *Download.saved_by_config_filter()):
                logger.warning(f'Deleting Download {download.url} because it is no longer in the config')
                session.delete(download)


class DownloadManagerConfig(ConfigFile):
    file_name = 'download_manager.yaml'
    sections = (DownloadsSection(),)
    default_config = dict(
        downloads=[],
        skip_urls=[],
        version=0,
    )
    validator = DownloadManagerConfigValidator

    @property
    def skip_urls(self) -> List[str]:
        return self._config['skip_urls'] or []

    @skip_urls.setter
    def skip_urls(self, value: List[str]):
        self.update({'skip_urls': value})

    @property
    def downloads(self) -> List[dict]:
        return self._config['downloads']

    @downloads.setter
    def downloads(self, value: List[dict]):
        self.update({'downloads': value})

    def prepare(self, diffs: dict):
        """Drop Tag names that no Tag has (the Tag was removed) from the Downloads to write: applying one fails the
        download.  Only once tags.yaml was imported; until then its Tags may be missing."""
        from wrolpi.tags import Tag, get_tags_config, without_tag_names
        if not get_tags_config().successful_import:
            return
        rows = [*diffs['downloads'].added.values(), *diffs['downloads'].changed.values()]
        names = set()
        for row in rows:
            names.update(row['tag_names'] or [])
            for key in ('tag_names', 'channel_tag_name'):
                names.update((row['settings'] or dict()).get(key) or [])
        if not names:
            return
        with get_db_session() as session:
            unknown = names - {i for i, in session.query(Tag.name).filter(Tag.name.in_(list(names)))}
        if not unknown:
            return
        logger.warning(f'Removing unknown Tags from Downloads: {sorted(unknown)}')
        for row in rows:
            tag_names, row['settings'] = without_tag_names(row['tag_names'], row['settings'], unknown)
            row['tag_names'] = tag_names or None
        # The file is saved without them.
        self._config_outdated = True

    def after_import(self, diffs: dict):
        if getattr(self, '_config_outdated', False):
            self._config_outdated = False
            self.background_dump.activate_switch()

    @staticmethod
    def _filter_settings_for_yaml(settings: dict, global_defaults: dict = None) -> dict:
        """Remove inheritable video settings that match current global defaults.
        Keeps YAML minimal — only overrides are persisted."""
        if not settings:
            return settings
        from modules.videos.lib import INHERITABLE_VIDEO_SETTINGS
        global_defaults = global_defaults if global_defaults is not None else inheritable_video_defaults()
        filtered = {}
        for k, v in settings.items():
            if k in INHERITABLE_VIDEO_SETTINGS and v == global_defaults.get(k):
                continue
            filtered[k] = v
        return filtered or None

    def dump_config(self, file: pathlib.Path = None, send_events=False, overwrite=False):
        try:
            with get_db_session() as session:
                version = self.db_version_for_dump(session)
                downloads: Iterable[Download] = session.query(Download).order_by(Download.url)
                new_downloads = []
                for download in downloads.filter(*Download.saved_by_config_filter()):
                    destination = download.destination
                    new_download = dict(
                        destination=str(destination) if destination else None,
                        downloader=download.downloader,
                        frequency=download.frequency,
                        last_successful_download=download.last_successful_download,
                        next_download=download.next_download,
                        settings=self._filter_settings_for_yaml(download.settings),
                        status=download.status,
                        sub_downloader=download.sub_downloader,
                        tag_names=download.tag_names,
                        url=download.url,
                    )
                    new_downloads.append(new_download)
                get_download_manager_config().update({'downloads': new_downloads, 'version': version},
                                                     overwrite=overwrite)
        except Exception as e:
            message = f'Failed to save {self.get_relative_file()} config'
            logger.error(message, exc_info=e)
            if send_events:
                Events.send_config_save_failed(message)

    def preview_backup_import(self, backup_date: str, mode: str) -> dict:
        backup_file = self._get_backup_file(backup_date)
        backup_data = self.read_config_file(backup_file)
        current_data = self.read_config_file() if self.get_file().is_file() else dict(downloads=[], version=0)

        backup_downloads = self.backup_entries(backup_data, 'downloads', backup_file, required=('url',))
        current_downloads = self.backup_entries(current_data, 'downloads', self.get_file(), required=('url',))
        self.backup_entries(backup_data, 'skip_urls', backup_file, text=True)
        self.backup_entries(current_data, 'skip_urls', self.get_file(), text=True)

        current_urls = {dl.get('url') for dl in current_downloads if dl.get('url')}
        backup_urls = {dl.get('url') for dl in backup_downloads if dl.get('url')}

        add = []
        remove = []
        unchanged = 0

        for dl in backup_downloads:
            url = dl.get('url')
            if not url:
                continue
            # In merge mode, skip once-downloads (no frequency)
            if mode == 'merge' and not dl.get('frequency'):
                continue
            if url not in current_urls:
                add.append(dict(type='download', url=url, downloader=dl.get('downloader', '')))
            else:
                unchanged += 1
        if mode == 'overwrite':
            current_url_to_dl = {dl.get('url'): dl for dl in current_downloads}
            for url in sorted(current_urls - backup_urls):
                dl = current_url_to_dl[url]
                remove.append(dict(type='download', url=url, downloader=dl.get('downloader', '')))

        return dict(mode=mode, add=add, remove=remove, unchanged=unchanged)

    def import_backup(self, backup_date: str, mode: str, send_events: bool = False):
        self._preserve_current_config()
        import shutil
        backup_file = self._get_backup_file(backup_date)
        config_file = self.get_file()

        if mode == 'overwrite':
            config_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup_file, config_file)
        elif mode == 'merge':
            backup_data = self.read_config_file(backup_file)
            current_data = self.read_config_file() if config_file.is_file() else dict(downloads=[], skip_urls=[],
                                                                                      version=0)

            current_downloads = self.backup_entries(current_data, 'downloads', config_file, required=('url',))
            backup_downloads = self.backup_entries(backup_data, 'downloads', backup_file, required=('url',))
            current_skip_urls = self.backup_entries(current_data, 'skip_urls', config_file, text=True)
            backup_skip_urls = self.backup_entries(backup_data, 'skip_urls', backup_file, text=True)
            current_urls = {dl.get('url') for dl in current_downloads if dl.get('url')}
            merged_downloads = list(current_downloads)
            for dl in backup_downloads:
                url = dl.get('url')
                # Only merge recurring downloads
                if url and url not in current_urls and dl.get('frequency'):
                    merged_downloads.append(dl)

            # Merge skip_urls
            current_skip = set(current_skip_urls)
            merged_skip = list(current_skip_urls)
            for url in backup_skip_urls:
                if url not in current_skip:
                    merged_skip.append(url)

            merged_data = dict(
                downloads=merged_downloads,
                skip_urls=merged_skip,
                version=current_data.get('version', 0) + 1,
            )
            config_file.parent.mkdir(parents=True, exist_ok=True)
            self.write_config_data(merged_data, config_file)

        # Importing a backup is the user's choice: apply it whatever the versions.
        self.import_forced(send_events=send_events)


DOWNLOAD_MANAGER_CONFIG: DownloadManagerConfig = DownloadManagerConfig()
# Each config owns only the columns it saves: counting another change would make its next import save instead of
# import.  (`attempts`, `error`, ... change on every attempt.)
register_ownership(DownloadManagerConfig.file_name, Download,
                   columns={'destination', 'downloader', 'frequency', 'last_successful_download', 'next_download',
                            'settings', 'status', 'sub_downloader', 'tag_names', 'url'})
# channels.yaml, domains.yaml and repos.yaml each save their own Collections' Downloads (the URL and how often it
# runs).  Only the config of that Collection's kind owns one.
DOWNLOAD_COLLECTION_CONFIGS = (('channel', 'channels.yaml'), ('domain', 'domains.yaml'), ('repo', 'repos.yaml'))
for _kind, _config in DOWNLOAD_COLLECTION_CONFIGS:
    register_ownership(_config, Download, columns={'url', 'frequency', 'collection_id'},
                       row=lambda download, kind=_kind: kind in collection_kinds(download))


def count_download_changes(session: Session, download_ids: List[int]):
    """Count a write that bypasses the flush (Core or bulk) to these Downloads, before it runs: for
    download_manager.yaml, and for the config of each Collection kind they belong to."""
    if not download_ids:
        return
    kinds = {i for i, in session.execute(
        text('SELECT DISTINCT c.kind FROM download d JOIN collection c ON c.id = d.collection_id '
             'WHERE d.id IN (SELECT value FROM json_each(:ids))'),
        {'ids': json.dumps(list(download_ids))})}
    count_config_change(session, DownloadManagerConfig.file_name,
                        *(config for kind, config in DOWNLOAD_COLLECTION_CONFIGS if kind in kinds))
TEST_DOWNLOAD_MANAGER_CONFIG: DownloadManagerConfig = None


@dataclass
class DownloadCacheConfigValidator:
    version: int = None
    video_durations: list = field(default_factory=list)


class DownloadCacheConfig(ConfigFile):
    file_name = 'download_cache.yaml'
    default_config = dict(
        video_durations=list(),
        version=0,
    )
    validator = DownloadCacheConfigValidator

    @property
    def video_durations(self) -> List[list]:
        return self._config['video_durations'] or list()

    @video_durations.setter
    def video_durations(self, value: List[list]):
        self.update({'video_durations': value})


DOWNLOAD_CACHE_CONFIG: DownloadCacheConfig = DownloadCacheConfig()
TEST_DOWNLOAD_CACHE_CONFIG: DownloadCacheConfig = None


@contextlib.contextmanager
def download_cache_config_context() -> Generator[DownloadCacheConfig, Any, None]:
    """Used to create a test config."""
    global TEST_DOWNLOAD_CACHE_CONFIG
    TEST_DOWNLOAD_CACHE_CONFIG = DownloadCacheConfig()
    yield TEST_DOWNLOAD_CACHE_CONFIG
    TEST_DOWNLOAD_CACHE_CONFIG = None


def get_download_cache_config() -> DownloadCacheConfig:
    global TEST_DOWNLOAD_CACHE_CONFIG
    if isinstance(TEST_DOWNLOAD_CACHE_CONFIG, ConfigFile):
        return TEST_DOWNLOAD_CACHE_CONFIG

    global DOWNLOAD_CACHE_CONFIG
    return DOWNLOAD_CACHE_CONFIG


@register_switch_handler('save_download_cache_config')
def save_download_cache_config():
    """Save the download cache config to disk."""
    get_download_cache_config().dump_config()
    logger.info('save_download_cache_config completed')


save_download_cache_config: ActivateSwitchMethod


@contextlib.contextmanager
def downloads_manager_config_context() -> Generator[DownloadManagerConfig, Any, None]:
    """Used to create a test config."""
    global TEST_DOWNLOAD_MANAGER_CONFIG
    TEST_DOWNLOAD_MANAGER_CONFIG = DownloadManagerConfig()
    yield TEST_DOWNLOAD_MANAGER_CONFIG
    TEST_DOWNLOAD_MANAGER_CONFIG = None


def get_download_manager_config() -> DownloadManagerConfig:
    global TEST_DOWNLOAD_MANAGER_CONFIG
    if isinstance(TEST_DOWNLOAD_MANAGER_CONFIG, ConfigFile):
        return TEST_DOWNLOAD_MANAGER_CONFIG

    global DOWNLOAD_MANAGER_CONFIG
    return DOWNLOAD_MANAGER_CONFIG


@register_switch_handler('save_downloads_config')
def save_downloads_config():
    """Fetch all Downloads from the DB, save them to the Download Manager Config."""
    get_download_manager_config().dump_config()
    logger.info('save_downloads_config completed')


save_downloads_config: ActivateSwitchMethod

SAVE_DOWNLOADS_CONFIG_AFTER_COMMIT = 'save_downloads_config_after_commit'


@event.listens_for(Session, 'after_commit')
def _save_downloads_config_after_commit(session: Session):
    """The switch runs in another process, which cannot see Downloads until they are committed."""
    if session.info.pop(SAVE_DOWNLOADS_CONFIG_AFTER_COMMIT, False):
        try:
            save_downloads_config.activate_switch()
        except RuntimeError:
            # Sanic's shared context does not exist.  Probably testing?
            if not PYTEST:
                logger.error('Unable to save the downloads config after creating Downloads', exc_info=True)


@event.listens_for(Session, 'after_rollback')
def _forget_downloads_config_save(session: Session):
    session.info.pop(SAVE_DOWNLOADS_CONFIG_AFTER_COMMIT, None)


async def import_downloads_config():
    """Upsert all Downloads in the Download Manager Config into the DB.

    The config is the source of truth."""
    if not PYTEST and not flags.db_up.is_set():
        logger.warning(f'Refusing to import downloads config when DB is not up.')
        return

    # The import upserts every download on the calling thread; keep it off the event loop (this runs
    # from a worker's after_server_start while the worker is already accepting requests).
    await asyncio.to_thread(get_download_manager_config().import_config)


def parse_feed(url: str) -> FeedParserDict:
    """Calls `feedparser.parse`, used for testing."""
    return feedparser.parse(url)


@dataclass
class PreparedRSS:
    """Plan produced by RSSDownloader.prepare_download.

    sub_downloader is the resolved Downloader instance used both for already_downloaded
    DB queries and to detect the 'video' branch (where URL normalization + duration
    filtering applies).  Carries the original Download stand-in fields execute and
    finalize need so neither phase has to reach back to the DB row.
    """
    url: str
    sub_downloader_name: str
    sub_downloader: 'Downloader'
    settings: dict


@dataclass
class ExecutedRSS:
    """Output of RSSDownloader.execute_download.

    candidate_urls is the post-filter, post-duration-check URL list ready for DB dedupe
    in finalize.  yt_channel_id (when present) lets finalize apply Channel info to the
    Download row.  error covers feed-parse failures.
    """
    yt_channel_id: Optional[str]
    candidate_urls: List[str]
    error: Optional[str] = None


class RSSDownloader(Downloader):
    """Downloads an RSS feed and creates new downloads for every unique link in the feed."""
    name = 'rss'
    pretty_name = 'RSS'
    listable = False

    def __repr__(self):
        return '<RSSDownloader>'

    def prepare_download(self, session: Session, download: Download) -> PreparedRSS:
        sub_downloader = download_manager.find_downloader_by_name(download.sub_downloader)
        if not sub_downloader:
            raise ValueError(f'Unable to find sub_downloader for {download.url}')
        return PreparedRSS(
            url=download.url,
            sub_downloader_name=download.sub_downloader,
            sub_downloader=sub_downloader,
            settings=download.settings or dict(),
        )

    async def execute_download(self, prepared: PreparedRSS, ctx: 'DownloadContext',
                               download: Download = None) -> ExecutedRSS:
        feed: FeedParserDict = parse_feed(prepared.url)
        if feed['bozo'] and not self.acceptable_bozo_errors(feed):
            return ExecutedRSS(yt_channel_id=None, candidate_urls=[],
                               error='Failed to parse RSS feed')

        if not isinstance(feed, dict) or not feed.get('entries'):
            return ExecutedRSS(yt_channel_id=None, candidate_urls=[],
                               error='RSS feed did not have any entries')

        yt_channel_id = feed.get('feed', dict()).get('yt_channelid')

        # Filter entries using settings; preserve filter_entries' Download-keyed signature
        # by passing a stand-in (test_rss.py calls filter_entries directly with a Download).
        log_stub = Download(url=prepared.url, settings=prepared.settings)
        entries = self.filter_entries(log_stub, feed['entries'])

        # Filter URL links.
        urls = []
        for idx, entry in enumerate(entries):
            if url := entry.get('link'):
                urls.append(url.strip())
            else:
                logger.warning(f'RSS entry {idx} did not have a link!')

        if prepared.sub_downloader_name == 'video':
            # Normalize video URLs before checking if already downloaded.
            # YouTube Shorts URLs (e.g., youtube.com/shorts/ABC123) must be converted to watch URLs
            # (e.g., youtube.com/watch?v=ABC123) to match what is stored in the database.
            from modules.videos.normalize_video_url import normalize_video_url
            urls = [normalize_video_url(i) for i in urls]

            # Pre-filter against DB + skip-list BEFORE duration filtering: each duration
            # probe sleeps random.randint(1, 3) seconds inside filter_videos, so checking
            # the DB first avoids dozens of unnecessary sleeps for feeds where most videos
            # are already downloaded.  Mirrors the legacy filter ordering.  The session is
            # opened locally and closed before the long-running filter_videos await — the
            # manager's outer session is not held across this work.
            urls = self._filter_already_known(prepared.sub_downloader, urls)

            # Duration filtering performs network I/O (yt-dlp duration probe).  Now every
            # probe is on a genuinely new URL.
            urls = await self.filter_videos(log_stub, urls)

        return ExecutedRSS(yt_channel_id=yt_channel_id, candidate_urls=urls)

    @staticmethod
    def _filter_already_known(sub_downloader: 'Downloader', urls: List[str]) -> List[str]:
        """Drop URLs already downloaded, already queued, or on the skip list.

        Opens a short-lived self-managed session for the DB queries; the manager's
        outer session is not held across this call.
        """
        if not urls:
            return urls
        with get_db_session() as session:
            already = sub_downloader.already_downloaded(session, *urls)
            already_urls = {a.url for a in already}
            urls = [u for u in urls if u not in already_urls]
            existing_download_urls = {d[0] for d in session.query(Download.url).filter(Download.url.in_(urls))}
            urls = [u for u in urls if u not in existing_download_urls]
        urls = [u for u in urls if not download_manager.is_skipped(u)]
        return urls

    def finalize_download(self, session: Session, download: Download,
                          executed: ExecutedRSS) -> DownloadResult:
        if executed.error:
            return DownloadResult(success=False, error=executed.error)

        # Apply YT channel info to the Download, if not already applied.
        if executed.yt_channel_id and not (download.location or download.collection_id):
            self.apply_yt_channel(session, download, executed.yt_channel_id)

        urls = executed.candidate_urls

        # Video URLs were already deduped in execute_download (pre-duration-filter, to
        # avoid wasted sleeps).  Non-video sub_downloaders skip the in-execute filter
        # because they don't run filter_videos, so dedupe them here.
        if download.sub_downloader != 'video':
            sub_downloader = download_manager.find_downloader_by_name(download.sub_downloader)
            if sub_downloader and urls:
                already = sub_downloader.already_downloaded(session, *urls)
                already_urls = {a.url for a in already}
                urls = [u for u in urls if u not in already_urls]
                existing_download_urls = {d[0] for d in session.query(Download.url).filter(Download.url.in_(urls))}
                urls = [u for u in urls if u not in existing_download_urls]
            urls = [u for u in urls if not download_manager.is_skipped(u)]

        logger.info(f'Successfully got {len(urls)} new URLs from RSS {download.url}')

        # Pass settings onto the next Downloader.
        from modules.videos.lib import CHANNEL_INHERITABLE_SETTINGS
        next_download_settings = dict()
        settings = download.settings or dict()
        # Pass all channel-level inheritable settings to child video downloads.
        for key in CHANNEL_INHERITABLE_SETTINGS:
            if key in settings:
                next_download_settings[key] = settings[key]
        # Pass compression on to child archive downloads.
        if 'compress_singlefile' in settings:
            next_download_settings['compress_singlefile'] = settings['compress_singlefile']
        # Use download.destination column (settings['destination'] is legacy)
        if download.destination:
            next_download_settings['destination'] = str(download.destination)
        elif i := settings.get('destination'):
            # Fallback to legacy settings for backwards compatibility
            next_download_settings['destination'] = i

        return DownloadResult(success=True, downloads=urls, settings=next_download_settings)

    @staticmethod
    async def filter_videos(download: Download, urls: list[str]) -> list[str]:
        """Filter Video URLs by comparing the Download's settings."""
        from modules.videos.downloader import fetch_video_duration
        settings = download.settings or dict()
        urls_before = urls.copy()
        maximum_duration: int = settings.get('maximum_duration')
        minimum_duration: int = settings.get('minimum_duration')
        if maximum_duration or minimum_duration:
            # RSS feeds do not have video duration in the XML, so use a cached function to fetch the duration of the
            # linked videos for filtering.
            new_urls = []
            for url in urls:
                # `fetch_video_duration` is cached so can be called frequently.
                try:
                    if maximum_duration and await fetch_video_duration(url) > maximum_duration:
                        continue
                except Exception as e:
                    logger.error(f'Failed to fetch duration: {url}', exc_info=e)
                try:
                    if minimum_duration and await fetch_video_duration(url) < minimum_duration:
                        continue
                except Exception as e:
                    logger.error(f'Failed to fetch duration: {url}', exc_info=e)
                # Download videos even if we fail to fetch their duration.
                new_urls.append(url)
                # Sleep between fetches to prevent rate limiting.
                await asyncio.sleep(random.randint(1, 3))
            urls = new_urls
            if urls_before != urls:
                logger.info(f'Filtered videos using min/maximum_duration from {len(urls_before)} to {len(urls)}')

        return urls

    @staticmethod
    def filter_entries(download: Download, entries: List[dict]) -> List[dict]:
        """Filter Feed entries using Download's settings."""
        # Use .lower() to ignore case.
        title_exclude = (download.settings or dict()).get('title_exclude', '')
        title_exclude = [i.lower() for i in title_exclude.split(',') if i]
        title_include = (download.settings or dict()).get('title_include', '')
        title_include = [i.lower() for i in title_include.split(',') if i]

        if title_exclude or title_include:
            filtered_entries = []
            for entry in entries:
                # Filter entries based off title.
                title = entry.get('title', '').lower()
                if title and title_exclude and any(i in title for i in title_exclude):
                    logger.info(f'RSSDownloader skipping excluded entry ({download.url}): {title}')
                    continue
                if title and title_include and not any(i in title for i in title_include):
                    logger.info(f'RSSDownloader skipping non-included entry ({download.url}): {title}')
                    continue
                filtered_entries.append(entry)
            entries = filtered_entries

        return entries

    @staticmethod
    def apply_yt_channel(session: Session, download: Download, yt_channel_id: str):
        """Apply Channel/Collection information to the given Download row.

        Caller (finalize_download) owns the session and commits.
        """
        from modules.videos.models import Channel
        channel = Channel.get_by_source_id(session, f'UC{yt_channel_id}')
        if channel:
            download.collection = channel.collection
            download.collection_id = channel.collection_id
            download.location = download.location or channel.location

    @staticmethod
    def acceptable_bozo_errors(feed):
        """Feedparser can report some errors, some we can ignore."""
        if 'document declared as' in str(feed['bozo_exception']):
            # Feed's encoding does not match what is declared, this is fine.
            return True
        return False


rss_downloader = RSSDownloader()
