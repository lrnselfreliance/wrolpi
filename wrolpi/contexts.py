import ctypes
import multiprocessing
import queue

from sanic import Sanic

from wrolpi.common import logger
from wrolpi.sync.status import default_backup_status
from wrolpi.vars import LOG_LEVEL_INT

logger = logger.getChild(__name__)


def attach_shared_contexts(app: Sanic):
    """Initializes Sanic's shared context with WROLPi's multiprocessing tools.

    This is called by main.py, and by testing."""
    manager = multiprocessing.Manager()

    # Many things wait for flags.db_up, initialize before starting.
    from wrolpi import flags

    app.shared_ctx.flags = manager.dict({i: False for i in flags.FLAG_NAMES})
    # Flag name -> pid of the process inside `with flag:` (see Flag.holder_pid).
    app.shared_ctx.flag_holders = manager.dict()

    # ConfigFile multiprocessing_dict's.
    # Shared Configs
    app.shared_ctx.wrolpi_config = manager.dict()
    app.shared_ctx.tags_config = manager.dict()
    app.shared_ctx.inventories_config = manager.dict()
    app.shared_ctx.torrents_config = manager.dict()
    # How many torrents there are and the VPN's state, for /api/status (the torrents worker keeps it).
    app.shared_ctx.torrents_summary = manager.dict()
    app.shared_ctx.catalog_config = manager.dict()
    app.shared_ctx.channels_config = manager.dict()
    app.shared_ctx.download_manager_config = manager.dict()
    app.shared_ctx.videos_downloader_config = manager.dict()
    app.shared_ctx.domains_config = manager.dict()
    app.shared_ctx.repos_config = manager.dict()
    app.shared_ctx.zims_config = manager.dict()
    app.shared_ctx.playlists_config = manager.dict()
    app.shared_ctx.archive_downloader_config = manager.dict()
    app.shared_ctx.download_cache_config = manager.dict()
    app.shared_ctx.map_pins_config = manager.dict()
    app.shared_ctx.map_nuclear_config = manager.dict()
    app.shared_ctx.maps_config = manager.dict()
    app.shared_ctx.flasher_config = manager.dict()
    app.shared_ctx.bookmarks_config = manager.dict()
    app.shared_ctx.sync_config = manager.dict()
    app.shared_ctx.recently_viewed_config = manager.dict()
    # Shared dicts.
    app.shared_ctx.uploaded_files = manager.dict()
    app.shared_ctx.status = manager.dict()
    app.shared_ctx.cache = manager.dict()
    # Secure cookies shared storage
    app.shared_ctx.secure_cookies = manager.dict()
    app.shared_ctx.secure_cookies_lock = multiprocessing.Lock()
    # Shared ints
    app.shared_ctx.log_level = multiprocessing.Value(ctypes.c_int, LOG_LEVEL_INT)

    # Download timing for per-domain rate limiting
    app.shared_ctx.domain_last_download = manager.dict()

    # Download Manager
    app.shared_ctx.download_manager_data = manager.dict()
    app.shared_ctx.download_manager_disabled = multiprocessing.Event()
    app.shared_ctx.download_manager_stopped = multiprocessing.Event()
    # Downloads are only begun on startup using the wrolpi config's value. Do not start downloads before importing
    # config.
    app.shared_ctx.download_manager_disabled.set()
    app.shared_ctx.download_manager_stopped.set()

    app.shared_ctx.single_tasks_started = multiprocessing.Event()
    app.shared_ctx.flags_initialized = multiprocessing.Event()

    # Transcode
    # Transcoding saturates every core; only one ffmpeg transcode may run machine-wide,
    # across all Sanic workers.  If the holding worker dies (SIGKILL/crash) the lock stays
    # held until the API restarts; that is accepted, transcoding is not critical work.
    app.shared_ctx.transcode_lock = multiprocessing.Lock()

    # Speed tests in flight across all workers (wrolpi.speedtest).  Informational only, no lock.
    app.shared_ctx.speedtest_active = multiprocessing.Value(ctypes.c_int, 0)

    # When any server worker last asked the manager to restart the perpetual process (wrolpi/perpetual.py).
    # Shared so the N workers issue one request per cooldown, not N.
    app.shared_ctx.perpetual_restart_requested_at = multiprocessing.Value(ctypes.c_double, 0.0)

    # When the daily scatter check runs next (time.monotonic(), wrolpi.db_vacuum); 0 until the first check is
    # scheduled.  Shared so a restarted perpetual process keeps the schedule instead of checking again at once.
    app.shared_ctx.vacuum_suggest_next_check = multiprocessing.Value(ctypes.c_double, 0.0)

    # Switches
    app.shared_ctx.switches = manager.dict()
    app.shared_ctx.switches_lock = multiprocessing.Lock()
    app.shared_ctx.switches_changed = multiprocessing.Event()
    app.shared_ctx.archive_singlefiles = multiprocessing.Queue()
    app.shared_ctx.archive_screenshots = multiprocessing.Queue()

    # Bulk tagging
    app.shared_ctx.bulk_tag = manager.dict()
    app.shared_ctx.bulk_tag_queue = manager.Queue()

    # Warnings
    app.shared_ctx.warn_once = manager.dict()

    # Configs
    app.shared_ctx.config_save_lock = multiprocessing.Lock()
    app.shared_ctx.config_update_lock = multiprocessing.Lock()
    app.shared_ctx.configs_imported = manager.dict()
    # Count of config entries skipped during each config's import (blocks dumps until re-imported cleanly).
    app.shared_ctx.configs_import_skipped = manager.dict()

    # Events.
    app.shared_ctx.events_lock = multiprocessing.Lock()
    app.shared_ctx.events_history = manager.list()

    app.shared_ctx.file_worker_public_queue = manager.Queue()
    app.shared_ctx.file_worker_status = manager.dict()
    app.shared_ctx.file_worker_jobs = manager.dict()

    # Jobs (wrolpi/jobs.py): FIFO queue of registered functions run one at a time by the
    # perpetual process.  Never persisted; an API restart loses them.
    app.shared_ctx.jobs = manager.dict()
    app.shared_ctx.jobs_queue = manager.Queue()
    app.shared_ctx.jobs_lock = multiprocessing.Lock()

    reset_shared_contexts(app)


def reset_shared_contexts(app: Sanic):
    """Resets shared contexts (dicts/lists/Events,etc.).

    Should only be called when server is starting, or could start back up."""
    # Should only be called when server is expected to start again.
    app.shared_ctx.wrolpi_config.clear()
    app.shared_ctx.tags_config.clear()
    app.shared_ctx.inventories_config.clear()
    app.shared_ctx.torrents_config.clear()
    app.shared_ctx.torrents_summary.clear()
    app.shared_ctx.catalog_config.clear()
    app.shared_ctx.channels_config.clear()
    app.shared_ctx.download_manager_config.clear()
    app.shared_ctx.videos_downloader_config.clear()
    app.shared_ctx.domains_config.clear()
    app.shared_ctx.repos_config.clear()
    app.shared_ctx.zims_config.clear()
    app.shared_ctx.playlists_config.clear()
    app.shared_ctx.archive_downloader_config.clear()
    app.shared_ctx.download_cache_config.clear()
    # Shared dicts.
    app.shared_ctx.uploaded_files.clear()
    app.shared_ctx.status.clear()
    app.shared_ctx.speedtest_active.value = 0
    app.shared_ctx.status.update(dict(
        cpu_stats=dict(),
        load_stats=dict(),
        drives_stats=list(),
        processes_stats=list(),
        memory_stats=dict(),
        # Upgrade info defaults
        update_available=False,
        latest_commit=None,
        current_commit=None,
        commits_behind=0,
        git_branch=None,
        backup=default_backup_status(),
    ))
    app.shared_ctx.cache.clear()
    # Secure cookies
    app.shared_ctx.secure_cookies.clear()
    # Shared ints
    app.shared_ctx.log_level.value = LOG_LEVEL_INT

    # Download timing
    app.shared_ctx.domain_last_download.clear()

    # Download Manager
    app.shared_ctx.download_manager_data.clear()
    app.shared_ctx.download_manager_data.update(dict(
        processing_domains=[],
        killed_downloads=[],
        download_progress={},
    ))

    # Configs
    app.shared_ctx.configs_imported.clear()
    app.shared_ctx.configs_import_skipped.clear()

    # Switches
    app.shared_ctx.switches.clear()
    app.shared_ctx.switches_changed.clear()
    while True:
        # Clear out any pending singlefile archive switches.
        try:
            app.shared_ctx.archive_singlefiles.get_nowait()
        except queue.Empty:
            break
    while True:
        # Clear out any pending screenshot generation switches.
        try:
            app.shared_ctx.archive_screenshots.get_nowait()
        except queue.Empty:
            break

    # Bulk tagging
    app.shared_ctx.bulk_tag.clear()
    app.shared_ctx.bulk_tag.update(dict(
        status='idle',  # 'idle', 'running'
        total=0,
        completed=0,
        add_tag_names=[],
        remove_tag_names=[],
        error=None,
    ))
    while True:
        # Clear out any pending bulk tag jobs.
        try:
            app.shared_ctx.bulk_tag_queue.get_nowait()
        except queue.Empty:
            break

    # File Worker
    while True:
        # Clear out any pending file tasks.
        try:
            app.shared_ctx.file_worker_public_queue.get_nowait()
        except queue.Empty:
            break
    app.shared_ctx.file_worker_status.clear()
    app.shared_ctx.file_worker_jobs.clear()

    # Jobs
    while True:
        try:
            app.shared_ctx.jobs_queue.get_nowait()
        except queue.Empty:
            break
    app.shared_ctx.jobs.clear()
    app.shared_ctx.file_worker_status.update(dict(
        status='idle',
        task_type=None,
        paths=[],
        destination=None,
        rename_from=None,
        error=None,
        operation_total=0,
        operation_processed=0,
        operation_percent=0,
    ))

    # Events.
    # Clear events_history in place to preserve references held by fixtures
    del app.shared_ctx.events_history[:]
    app.shared_ctx.single_tasks_started.clear()
    app.shared_ctx.flags_initialized.clear()
    if hasattr(app.shared_ctx, 'flag_holders'):
        app.shared_ctx.flag_holders.clear()
    if hasattr(app.shared_ctx, 'perpetual_restart_requested_at'):
        app.shared_ctx.perpetual_restart_requested_at.value = 0.0
    if hasattr(app.shared_ctx, 'vacuum_suggest_next_check'):
        app.shared_ctx.vacuum_suggest_next_check.value = 0.0

    # Do not start downloads when reloading.
    app.shared_ctx.download_manager_stopped.set()
    app.shared_ctx.download_manager_disabled.set()


def initialize_configs_contexts(app: Sanic):
    """Assign multiprocessing Dicts to their respective FileConfigs in this process."""
    from modules.inventory.common import get_inventory_configs
    from modules.videos.lib import CHANNELS_CONFIG
    from modules.videos.lib import VIDEOS_DOWNLOADER_CONFIG
    from wrolpi.common import WROLPI_CONFIG
    from wrolpi.tags import TAGS_CONFIG
    from wrolpi.downloader import DOWNLOAD_MANAGER_CONFIG

    try:  # noqa
        # Inventory is config-only (no DB); the shared dict is keyed by inventory slug.
        get_inventory_configs().initialize(app.shared_ctx.inventories_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory inventories config: {e}')

    try:
        # Torrents are config-only (no DB); the shared dict is keyed by the torrent's hash.
        from modules.torrents.lib import get_torrents_config
        get_torrents_config().initialize(app.shared_ctx.torrents_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory torrents config: {e}')

    try:
        from modules.inventory.catalog import get_catalog_config
        get_catalog_config().initialize(app.shared_ctx.catalog_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory food catalog config: {e}')

    try:
        CHANNELS_CONFIG.initialize(app.shared_ctx.channels_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory channels config: {e}')

    try:
        VIDEOS_DOWNLOADER_CONFIG.initialize(app.shared_ctx.videos_downloader_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory videos downloader config: {e}')

    try:  # noqa
        WROLPI_CONFIG.initialize(app.shared_ctx.wrolpi_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory wrolpi config config: {e}')

    try:
        TAGS_CONFIG.initialize(app.shared_ctx.tags_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory tags config: {e}')

    try:
        DOWNLOAD_MANAGER_CONFIG.initialize(app.shared_ctx.download_manager_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory download manager config: {e}')

    try:
        from modules.archive.lib import domains_config
        domains_config.initialize(app.shared_ctx.domains_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory domains config: {e}')

    try:
        from modules.repos.lib import repos_config
        repos_config.initialize(app.shared_ctx.repos_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory repos config: {e}')

    try:
        from modules.zim.lib import zims_config
        zims_config.initialize(app.shared_ctx.zims_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory zims config: {e}')

    try:
        from wrolpi.collections.config import playlists_config
        playlists_config.initialize(app.shared_ctx.playlists_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory playlists config: {e}')

    try:
        from modules.archive.lib import ARCHIVE_DOWNLOADER_CONFIG
        ARCHIVE_DOWNLOADER_CONFIG.initialize(app.shared_ctx.archive_downloader_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory archive downloader config: {e}')

    try:
        from wrolpi.downloader import DOWNLOAD_CACHE_CONFIG
        DOWNLOAD_CACHE_CONFIG.initialize(app.shared_ctx.download_cache_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory download cache config: {e}')

    try:
        from modules.map.pins import MAP_PINS_CONFIG
        MAP_PINS_CONFIG.initialize(app.shared_ctx.map_pins_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory map pins config: {e}')

    try:
        from modules.map.nuclear import MAP_NUCLEAR_CONFIG
        MAP_NUCLEAR_CONFIG.initialize(app.shared_ctx.map_nuclear_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory map nuclear config: {e}')

    try:
        from modules.map.config import MAPS_CONFIG
        MAPS_CONFIG.initialize(app.shared_ctx.maps_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory maps config: {e}')

    try:
        from modules.flasher.config import FLASHER_CONFIG
        FLASHER_CONFIG.initialize(app.shared_ctx.flasher_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory flasher config: {e}')

    try:
        from wrolpi.bookmarks import BOOKMARKS_CONFIG
        BOOKMARKS_CONFIG.initialize(app.shared_ctx.bookmarks_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory bookmarks config: {e}')

    try:
        from wrolpi.sync.config import SYNC_CONFIG
        SYNC_CONFIG.initialize(app.shared_ctx.sync_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory sync config: {e}')

    try:
        from wrolpi.files.progress import RECENTLY_VIEWED_CONFIG
        RECENTLY_VIEWED_CONFIG.initialize(app.shared_ctx.recently_viewed_config)
    except Exception as e:
        logger.error(f'Failed to initialize in-memory recently viewed config: {e}')
