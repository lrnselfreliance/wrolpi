#!/usr/bin/env python3
"""
Benchmark the read-only WROLPi API endpoints, hot and cold.

Read-only here means "does not mutate the library": every GET endpoint, plus the POST
`.../search` and `.../estimates` endpoints the React UI uses to render its pages (the Videos
page, for example, is rendered from `POST /api/videos/search`).

Usage examples:

    # Hot only (no SSH needed), 3 passes, against a host profile from <data dir>/hosts.json
    # (copy scripts/api_perf_hosts.example.json to create it).
    python3 scripts/api_perf.py --host docker

    # Cold pass (restart the API over SSH, then run every endpoint once) followed by 3 hot passes.
    python3 scripts/api_perf.py --host docker --cold

    # Additionally restart before EACH of the "page" endpoints so each gets a truly cold number.
    python3 scripts/api_perf.py --host decay --cold --cold-each

    # Ad-hoc host.
    python3 scripts/api_perf.py --url https://192.0.2.10:8443

    # Record the run in the history and report endpoints that got slower than their own baseline
    # (see scripts/api_perf_history.py).
    python3 scripts/api_perf.py --host docker --record

Results are written as CSV to <data dir>/runs/<host>_<timestamp>.csv, one row per request, and a
summary table is printed at the end.  The data dir is outside the repository so results are never
committed: --data-dir, $WROLPI_BENCH_DIR, or ~/.local/share/wrolpi-bench.  Only the standard library is
used so this runs anywhere.
"""
import argparse
import csv
import datetime
import json
import shlex
import ssl
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

import api_perf_history

# ----------------------------------------------------------------------------------------------
# Hosts
# ----------------------------------------------------------------------------------------------

# Host profiles hold LAN addresses and usernames, so they are never committed.  The first of these that
# exists is used: <data dir>/hosts.json (works from any checkout or worktree), then scripts/api_perf_hosts.json
# (gitignored).  See api_perf_hosts.example.json for the format.
HOSTS_FILES = [api_perf_history.data_dir() / 'hosts.json', Path(__file__).with_name('api_perf_hosts.json')]
HOSTS_FILE = next((p for p in HOSTS_FILES if p.exists()), HOSTS_FILES[0])


def load_hosts() -> dict:
    """Each profile: url, ssh (user@host or null), ssh_opts (list), restart (shell command run over
    ssh), drop_caches (shell command or null when the ssh user cannot do it), and optionally
    production (true: --cold also needs --restart-production)."""
    if not HOSTS_FILE.exists():
        return {}
    return json.loads(HOSTS_FILE.read_text())


HOSTS = load_hosts()

# ----------------------------------------------------------------------------------------------
# Endpoint catalog
# ----------------------------------------------------------------------------------------------
# Each entry: name, method, path, optional json body, optional `page` (which UI page issues it on
# load; used for grouping and for --cold-each), optional `needs` (an id discovered at runtime,
# substituted into the path as {video_id}, etc.).
#
# Every read-only route must be in CATALOG or in EXCLUDED; wrolpi/test/test_api_perf.py fails when a new GET
# route is in neither, so new endpoints get timed (or a reason not to).

EXCLUDED = {
    '/api/echo': 'readiness probe',
    '/api/events/feed': 'long-poll',
    '/api/extensions/<filename:str>': 'static file',
    '/api/files/zip/download': 'streams a zip',
    '/api/repos/<repo_id:int>/archive.zip': 'streams a zip',
    '/api/map/export/<export_id:str>/pdf': 'per-export file',
    '/api/torrents/<hash_:str>/torrent': 'per-torrent file',
    '/api/archive/upload': 'upload endpoint',
    '/api/upgrade/check': 'contacts the git remote',
    '/api/sync/test': 'contacts the primary WROLPi',
    '/api/worker/status': 'contacts the Worker',
    '/api/speedtest/download': 'throughput test, slow by design',
    '/api/speedtest/ping': 'latency test',
    '/api/db/schema': 'opt-in, forbidden by default',
    '/api/jobs/<job_id:str>': 'per-job status',
    '/api/files/jobs/<job_id:str>': 'per-job status',
    '/api/collections/<collection_id:int>/reorganize/status/<job_id:str>': 'per-job status',
    '/api/collections/reorganize/batch/status/<batch_job_id:str>': 'per-job status',
    '/api/collections/<collection_id:int>/reorganize/preview': 'plans a reorganize, user-initiated',
    '/api/collections/<collection_id:int>/reorganize/conflicts': 'plans a reorganize, user-initiated',
    '/api/inventory/<slug:str>/backups': 'needs an inventory slug',
    '/api/zim/<zim_id:[0-9]+>/entry/<zim_path:[ -~/]*>': 'proxies a Zim article',
    '/api/map/quad': 'needs a bounding box',
    '/api/videos/<file_group_id:int>/keyframe': 'needs a position, user-initiated (ffprobe)',
    '/api/map/species/here': 'needs coordinates',
    '/api/map/species/<taxon_id:int>': 'needs a taxon id',
    '/api/map/species/<taxon_id:int>/range': 'needs a taxon id',
    '/api/map/fallout/climatology': 'static data file',
    '/api/map/fallout/climatology/<month:int>': 'static data file',
}

CATALOG = [
    # --- root ---
    dict(name='echo', method='GET', path='/api/echo'),
    dict(name='settings', method='GET', path='/api/settings', page='app'),
    dict(name='status', method='GET', path='/api/status', page='app'),
    dict(name='statistics', method='GET', path='/api/statistics', page='home'),
    dict(name='downloaders', method='GET', path='/api/downloaders'),
    dict(name='download', method='GET', path='/api/download', page='downloads'),
    dict(name='tag', method='GET', path='/api/tag', page='app'),
    dict(name='tag/recent', method='GET', path='/api/tag/recent'),
    dict(name='extensions', method='GET', path='/api/extensions'),
    dict(name='search_suggestions', method='POST', path='/api/search_suggestions',
         body={'search_str': '{q}'}, page='search'),
    dict(name='search_file_estimates', method='POST', path='/api/search_file_estimates',
         body={'search_str': '{q}'}, page='search'),
    dict(name='search_other_estimates', method='POST', path='/api/search_other_estimates',
         body={'tag_names': []}, page='search'),

    # --- config ---
    dict(name='config', method='GET', path='/api/config/'),
    dict(name='config/backups', method='GET', path='/api/config/backups?file_name=tags.yaml'),

    # --- files ---
    dict(name='files/worker_status', method='GET', path='/api/files/worker_status'),
    dict(name='files/bulk_tag/progress', method='GET', path='/api/files/bulk_tag/progress'),
    dict(name='files (root listing)', method='POST', path='/api/files/', body={'directories': []}, page='files'),
    dict(name='files/search (no query)', method='POST', path='/api/files/search',
         body={'offset': 0, 'limit': 20}, page='search'),
    dict(name='files/search (query)', method='POST', path='/api/files/search',
         body={'offset': 0, 'limit': 20, 'search_str': '{q}'}, page='search'),
    dict(name='files/search (common word "the")', method='POST', path='/api/files/search',
         body={'offset': 0, 'limit': 20, 'search_str': 'the'}),
    dict(name='files/search (query, deep)', method='POST', path='/api/files/search',
         body={'offset': 0, 'limit': 20, 'search_str': '{q}', 'deep': True}),
    dict(name='files/search (page 50)', method='POST', path='/api/files/search',
         body={'offset': 1000, 'limit': 20, 'search_str': '{q}'}),
    dict(name='files/search (type pdf)', method='POST', path='/api/files/search',
         body={'offset': 0, 'limit': 20, 'mimetypes': ['application/pdf']}),
    dict(name='files/search (type epub)', method='POST', path='/api/files/search',
         body={'offset': 0, 'limit': 20, 'mimetypes': ['application/epub']}),
    dict(name='files/search (type pdf, query)', method='POST', path='/api/files/search',
         body={'offset': 0, 'limit': 20, 'mimetypes': ['application/pdf'], 'search_str': '{q}'}),
    dict(name='files/search (type video, query)', method='POST', path='/api/files/search',
         body={'offset': 0, 'limit': 20, 'mimetypes': ['video'], 'search_str': '{q}'}),
    dict(name='files/search (largest tag)', method='POST', path='/api/files/search',
         body={'offset': 0, 'limit': 20, 'tag_names': ['{largest_tag}']}, needs='largest_tag'),
    dict(name='files/search (two largest tags)', method='POST', path='/api/files/search',
         body={'offset': 0, 'limit': 20, 'tag_names': ['{largest_tag}', '{second_largest_tag}']},
         needs='second_largest_tag'),
    dict(name='files/search (any tag)', method='POST', path='/api/files/search',
         body={'offset': 0, 'limit': 20, 'any_tag': True}),
    dict(name='files/search (largest tag, query)', method='POST', path='/api/files/search',
         body={'offset': 0, 'limit': 20, 'tag_names': ['{largest_tag}'], 'search_str': '{q}'}, needs='largest_tag'),
    dict(name='files/search_directories', method='POST', path='/api/files/search_directories',
         body={'path': 'vid'}),

    # --- collections ---
    # The pages list one kind at a time (the unfiltered list is used only by discovery, below); authors are the most.
    dict(name='collections (authors)', method='GET', path='/api/collections/?kind=author', page='authors'),
    dict(name='collections (channels)', method='GET', path='/api/collections/?kind=channel', page='channels'),
    dict(name='collections (subjects)', method='GET', path='/api/collections/?kind=subject', page='subjects'),
    dict(name='collections (domains)', method='GET', path='/api/collections/?kind=domain', page='domains'),
    dict(name='collections/<id>', method='GET', path='/api/collections/{collection_id}', needs='collection_id'),
    # The search page searches domains and playlists by name; with nothing to search by it sends no request.
    dict(name='collections/search (domain, query)', method='POST', path='/api/collections/search',
         body={'kind': 'domain', 'search_str': '{q}'}, page='search'),
    dict(name='collections/reorganize/channels', method='GET', path='/api/collections/reorganize/channels'),
    dict(name='collections/reorganize/domains', method='GET', path='/api/collections/reorganize/domains'),

    # --- videos ---
    dict(name='videos/statistics', method='GET', path='/api/videos/statistics', page='videos-stats'),
    dict(name='videos/download-defaults', method='GET', path='/api/videos/download-defaults'),
    dict(name='videos/cookies/status', method='GET', path='/api/videos/cookies/status'),
    dict(name='videos/suggested-user-agent', method='GET', path='/api/videos/suggested-user-agent'),
    dict(name='videos/channels', method='GET', path='/api/videos/channels', page='videos'),
    dict(name='videos/channels/<id>', method='GET', path='/api/videos/channels/{channel_id}',
         needs='channel_id', page='channel'),
    dict(name='videos/channels/search', method='POST', path='/api/videos/channels/search', body={'tag_names': []}),
    dict(name='videos/search (page 1, newest)', method='POST', path='/api/videos/search',
         body={'offset': 0, 'limit': 24, 'order_by': '-published_datetime'}, page='videos'),
    dict(name='videos/search (page 1, -view_count)', method='POST', path='/api/videos/search',
         body={'offset': 0, 'limit': 24, 'order_by': '-view_count'}),
    dict(name='videos/search (page 50, newest)', method='POST', path='/api/videos/search',
         body={'offset': 1176, 'limit': 24, 'order_by': '-published_datetime'}),
    dict(name='videos/search (query, rank)', method='POST', path='/api/videos/search',
         body={'offset': 0, 'limit': 24, 'order_by': 'rank', 'search_str': '{q}'}, page='videos-search'),
    dict(name='videos/search (common word "the")', method='POST', path='/api/videos/search',
         body={'offset': 0, 'limit': 24, 'order_by': 'rank', 'search_str': 'the'}),
    dict(name='videos/search (query, deep)', method='POST', path='/api/videos/search',
         body={'offset': 0, 'limit': 24, 'order_by': 'rank', 'search_str': '{q}', 'deep': True}),
    dict(name='videos/search (channel)', method='POST', path='/api/videos/search',
         body={'offset': 0, 'limit': 24, 'order_by': '-published_datetime', 'channel_id': '{channel_id}'},
         needs='channel_id', page='channel'),
    dict(name='videos/search (largest channel)', method='POST', path='/api/videos/search',
         body={'offset': 0, 'limit': 24, 'order_by': '-published_datetime', 'channel_id': '{largest_channel_id}'},
         needs='largest_channel_id'),
    dict(name='videos/search (largest channel, query)', method='POST', path='/api/videos/search',
         body={'offset': 0, 'limit': 24, 'order_by': 'rank', 'search_str': '{q}',
               'channel_id': '{largest_channel_id}'}, needs='largest_channel_id'),
    dict(name='videos/search (largest, -size)', method='POST', path='/api/videos/search',
         body={'offset': 0, 'limit': 24, 'order_by': '-size'}),
    dict(name='videos/search (longest, -length)', method='POST', path='/api/videos/search',
         body={'offset': 0, 'limit': 24, 'order_by': '-length'}),
    dict(name='videos/search (-size_to_duration)', method='POST', path='/api/videos/search',
         body={'offset': 0, 'limit': 24, 'order_by': '-size_to_duration'}),
    dict(name='videos/search (recently viewed)', method='POST', path='/api/videos/search',
         body={'offset': 0, 'limit': 24, 'order_by': '-viewed'}),
    dict(name='videos/search (censored)', method='POST', path='/api/videos/search',
         body={'offset': 0, 'limit': 24, 'order_by': '-published_datetime', 'censored': True}),
    dict(name='videos/search (largest tag)', method='POST', path='/api/videos/search',
         body={'offset': 0, 'limit': 24, 'order_by': '-published_datetime', 'tag_names': ['{largest_tag}']},
         needs='largest_tag'),
    dict(name='videos/search (any tag)', method='POST', path='/api/videos/search',
         body={'offset': 0, 'limit': 24, 'order_by': '-published_datetime', 'any_tag': True}),
    dict(name='videos/search (largest tag, query)', method='POST', path='/api/videos/search',
         body={'offset': 0, 'limit': 24, 'order_by': 'rank', 'search_str': '{q}', 'tag_names': ['{largest_tag}']},
         needs='largest_tag'),
    dict(name='videos/<id>', method='GET', path='/api/videos/{video_id}', needs='video_id', page='video'),
    dict(name='videos/<id>/comments', method='GET', path='/api/videos/{video_id}/comments', needs='video_id',
         page='video'),
    dict(name='videos/<id>/captions', method='GET', path='/api/videos/{video_id}/captions', needs='video_id'),
    dict(name='videos/<id>/description', method='GET', path='/api/videos/{video_id}/description', needs='video_id'),

    # --- archive ---
    dict(name='archive/statistics', method='GET', path='/api/archive/statistics', page='archives-stats'),
    dict(name='archive/browsers', method='GET', path='/api/archive/browsers'),
    dict(name='archive/search (page 1)', method='POST', path='/api/archive/search',
         body={'offset': 0, 'limit': 20, 'order_by': '-published_datetime'}, page='archives'),
    dict(name='archive/search (query)', method='POST', path='/api/archive/search',
         body={'offset': 0, 'limit': 20, 'search_str': '{q}'}, page='archives-search'),
    dict(name='archive/search (query, deep)', method='POST', path='/api/archive/search',
         body={'offset': 0, 'limit': 20, 'search_str': '{q}', 'deep': True}),
    dict(name='archive/search (largest domain)', method='POST', path='/api/archive/search',
         body={'offset': 0, 'limit': 20, 'order_by': '-published_datetime', 'domain': '{largest_domain}'},
         needs='largest_domain'),
    dict(name='archive/search (largest domain, query)', method='POST', path='/api/archive/search',
         body={'offset': 0, 'limit': 20, 'search_str': '{q}', 'domain': '{largest_domain}'}, needs='largest_domain'),
    dict(name='archive/search (largest, -size)', method='POST', path='/api/archive/search',
         body={'offset': 0, 'limit': 20, 'order_by': '-size'}),
    dict(name='archive/search (recently viewed)', method='POST', path='/api/archive/search',
         body={'offset': 0, 'limit': 20, 'order_by': '-viewed'}),
    dict(name='archive/search (-published_modified_datetime)', method='POST', path='/api/archive/search',
         body={'offset': 0, 'limit': 20, 'order_by': '-published_modified_datetime'}),
    dict(name='archive/search (largest tag)', method='POST', path='/api/archive/search',
         body={'offset': 0, 'limit': 20, 'order_by': '-published_datetime', 'tag_names': ['{largest_tag}']},
         needs='largest_tag'),
    dict(name='archive/search (any tag)', method='POST', path='/api/archive/search',
         body={'offset': 0, 'limit': 20, 'order_by': '-published_datetime', 'any_tag': True}),
    dict(name='archive/<id>', method='GET', path='/api/archive/{archive_id}', needs='archive_id', page='archive'),

    # --- docs ---
    dict(name='docs/statistics', method='GET', path='/api/docs/statistics'),
    dict(name='docs/search (page 1)', method='POST', path='/api/docs/search', body={'limit': 20}, page='docs'),
    dict(name='docs/search (query)', method='POST', path='/api/docs/search', body={'limit': 20, 'search_str': '{q}'}),
    dict(name='docs/search (type pdf)', method='POST', path='/api/docs/search',
         body={'limit': 20, 'mimetype': 'application/pdf'}),
    dict(name='docs/search (type epub)', method='POST', path='/api/docs/search',
         body={'limit': 20, 'mimetype': 'application/epub'}),
    dict(name='docs/search (largest author)', method='POST', path='/api/docs/search',
         body={'limit': 20, 'author': '{largest_author}'}, needs='largest_author'),
    dict(name='docs/search (largest subject)', method='POST', path='/api/docs/search',
         body={'limit': 20, 'subject': '{largest_subject}'}, needs='largest_subject'),
    dict(name='docs/search (largest tag)', method='POST', path='/api/docs/search',
         body={'limit': 20, 'tag_names': ['{largest_tag}']}, needs='largest_tag'),
    dict(name='docs/search (any tag)', method='POST', path='/api/docs/search',
         body={'limit': 20, 'any_tag': True}),
    dict(name='docs/<id>', method='GET', path='/api/docs/{doc_id}', needs='doc_id'),
    dict(name='docs/<id>/sections', method='GET', path='/api/docs/{doc_id}/sections', needs='doc_id'),
    dict(name='docs/<id>/sections/<ordinal>', method='GET', path='/api/docs/{doc_id}/sections/{doc_section}',
         needs='doc_id'),
    dict(name='docs/<id>/sections/search', method='POST', path='/api/docs/{doc_id}/sections/search',
         body={'search_str': '{q}'}, needs='doc_id'),

    # --- zim ---
    dict(name='zim', method='GET', path='/api/zim/', page='zim'),
    dict(name='zim/subscribe', method='GET', path='/api/zim/subscribe'),
    dict(name='zim/outdated', method='GET', path='/api/zim/outdated'),
    dict(name='zim/search', method='POST', path='/api/zim/search', body={'search_str': '{q}', 'limit': 10},
         page='search'),
    dict(name='zim/search_estimates', method='POST', path='/api/zim/search_estimates',
         body={'search_str': '{q}'}, page='search'),

    # --- map ---
    dict(name='map/files', method='GET', path='/api/map/files', page='map'),
    dict(name='map/subscribe', method='GET', path='/api/map/subscribe'),
    dict(name='map/pins', method='GET', path='/api/map/pins', page='map'),
    dict(name='map/search', method='GET', path='/api/map/search?q={q}&limit=20&offset=0'),
    dict(name='map/search/estimate', method='GET', path='/api/map/search/estimate?q={q}'),
    dict(name='map/search/status', method='GET', path='/api/map/search/status'),
    dict(name='map/weather', method='GET', path='/api/map/weather', page='map'),
    dict(name='map/nuclear/targets', method='GET', path='/api/map/nuclear/targets'),
    dict(name='map/fallout/winds/latest', method='GET', path='/api/map/fallout/winds/latest'),
    dict(name='map/species/subscribe', method='GET', path='/api/map/species/subscribe'),
    dict(name='map/species (query)', method='GET', path='/api/map/species?q={q}'),

    # --- inventory ---
    dict(name='inventory', method='GET', path='/api/inventory/', page='inventory'),
    dict(name='inventory/catalog', method='GET', path='/api/inventory/catalog'),

    # --- flasher ---
    dict(name='flasher/configs', method='GET', path='/api/flasher/configs'),
    dict(name='flasher/search', method='POST', path='/api/flasher/search', body={}),

    # --- repos ---
    dict(name='repos', method='GET', path='/api/repos/', page='repos'),
    dict(name='repos/search', method='POST', path='/api/repos/search', body={'search_str': '{q}'}),
    dict(name='repos/<id>', method='GET', path='/api/repos/{repo_id}', needs='repo_id', page='repo'),
    dict(name='repos/<id>/tree', method='GET', path='/api/repos/{repo_id}/tree', needs='repo_id', page='repo'),
    dict(name='repos/<id>/log', method='GET', path='/api/repos/{repo_id}/log', needs='repo_id'),

    # --- misc ---
    dict(name='bookmarks', method='GET', path='/api/bookmarks/', page='app'),
    dict(name='jobs', method='GET', path='/api/jobs/'),
    dict(name='torrents', method='GET', path='/api/torrents/', page='torrents'),
    dict(name='sync/info', method='GET', path='/api/sync/info'),
    dict(name='sync/status', method='GET', path='/api/sync/status'),
    dict(name='speedtest/info', method='GET', path='/api/speedtest/info'),
]

# Endpoints that get their own restart when --cold-each is used: what a user hits when they open
# a page.  Keep this short: each entry costs a restart + readiness wait.
COLD_EACH = [
    'videos/search (page 1, newest)',
    'videos/channels',
    'videos/statistics',
    'files/search (no query)',
    'files/search (query)',
    'archive/search (page 1)',
    'statistics',
    'status',
    'settings',
]

# ----------------------------------------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------------------------------------

SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode = ssl.CERT_NONE


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # While the API is down, Caddy 302s /api/* to the Controller's fallback UI, which answers 200
    # with HTML.  Following that would make a down API look like a fast one.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=SSL_CTX))


def request(base_url: str, method: str, path: str, body=None, timeout: float = 180.0) -> dict:
    """Perform one request, reading the whole body.  Returns timing + status + size."""
    url = base_url.rstrip('/') + path
    data = None
    headers = {'Accept': 'application/json'}
    if body is not None:
        data = json.dumps(body).encode()
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    start = time.perf_counter()
    status, size, error, payload, ctype = None, 0, None, None, ''
    try:
        with OPENER.open(req, timeout=timeout) as resp:
            payload = resp.read()
            status = resp.status
            size = len(payload)
            ctype = resp.headers.get('Content-Type', '')
    except urllib.error.HTTPError as e:
        status = e.code
        try:
            payload = e.read()
            size = len(payload)
        except Exception:
            pass
        error = f'HTTP {e.code}'
    except Exception as e:  # timeouts, connection refused, etc.
        error = type(e).__name__ + (f': {e}' if str(e) else '')
    elapsed = time.perf_counter() - start
    if status == 200 and 'json' not in ctype:
        # A 200 that is not JSON did not come from the API (fallback UI, proxy page, ...).
        status, error = 'HTML', f'non-JSON 200 ({ctype.split(";")[0] or "no content-type"})'
    return dict(ms=round(elapsed * 1000, 1), status=status, bytes=size, error=error, payload=payload)


def get_json(base_url: str, path: str) -> Optional[dict]:
    """GET a JSON object, or None if the request fails (context for the history is best-effort)."""
    r = request(base_url, 'GET', path, timeout=60)
    if r['status'] != 200:
        return None
    try:
        data = json.loads(r['payload'])
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def wait_ready(base_url: str, timeout: float = 300.0) -> float:
    """Poll /api/echo until it answers 200.  Returns seconds waited."""
    start = time.perf_counter()
    while time.perf_counter() - start < timeout:
        r = request(base_url, 'GET', '/api/echo', timeout=5)
        if r['status'] == 200:
            return round(time.perf_counter() - start, 1)
        time.sleep(1)
    raise TimeoutError(f'{base_url} did not become ready within {timeout}s')


# ----------------------------------------------------------------------------------------------
# SSH / cold
# ----------------------------------------------------------------------------------------------

def ssh(host: dict, cmd: str, check: bool = True) -> subprocess.CompletedProcess:
    argv = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', *host['ssh_opts'], host['ssh'], cmd]
    proc = subprocess.run(argv, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise RuntimeError(f'ssh {host["ssh"]} {shlex.quote(cmd)} failed rc={proc.returncode}: {proc.stderr.strip()}')
    return proc


def go_cold(host: dict, log) -> dict:
    """Restart the API (and drop the OS page cache when we can), then wait for readiness."""
    dropped = False
    if host.get('drop_caches'):
        proc = ssh(host, host['drop_caches'], check=False)
        dropped = proc.returncode == 0
        if not dropped:
            log(f'  ! drop_caches failed (continuing, process-cold only): {proc.stderr.strip()}')
    t = time.perf_counter()
    ssh(host, host['restart'])
    # Give the old process a moment to die so we don't get a "ready" from the old process.
    time.sleep(2)
    ready = wait_ready(host['url'])
    total = round(time.perf_counter() - t, 1)
    log(f'  restarted (drop_caches={dropped}); API ready after {ready}s (restart+ready {total}s)')
    return dict(dropped_caches=dropped, ready_seconds=ready)


# ----------------------------------------------------------------------------------------------
# Discovery of ids
# ----------------------------------------------------------------------------------------------

def _first_id(payload: Optional[bytes], *keys) -> Optional[int]:
    if not payload:
        return None
    try:
        data = json.loads(payload)
    except Exception:
        return None
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
        if data is None:
            return None
    if isinstance(data, list) and data:
        item = data[0]
        return item.get('id') if isinstance(item, dict) else None
    return None


# Searching within a collection is timed against the largest of each kind: the worst case a user can pick.
LARGEST_COLLECTION_KEYS = {
    'domain': ('largest_domain', 'name'),
    'author': ('largest_author', 'name'),
    'subject': ('largest_subject', 'name'),
}


def _largest_collections(payload: Optional[bytes]) -> dict:
    """The id or name of the largest collection (by item_count) of each kind in LARGEST_COLLECTION_KEYS."""
    found = {key: None for key, _ in LARGEST_COLLECTION_KEYS.values()}
    try:
        collections = json.loads(payload)['collections']
    except Exception:
        return found
    largest = {}
    for collection in collections:
        kind = collection.get('kind')
        if kind in LARGEST_COLLECTION_KEYS and \
                (collection.get('item_count') or 0) > (largest.get(kind, {}).get('item_count') or 0):
            largest[kind] = collection
    for kind, collection in largest.items():
        key, field = LARGEST_COLLECTION_KEYS[kind]
        found[key] = collection.get(field)
    return found


def _largest_channel_id(payload: Optional[bytes]) -> Optional[int]:
    """The id of the Channel with the most videos (a Channel's id is not its Collection's)."""
    try:
        channels = json.loads(payload)['channels']
    except Exception:
        return None
    channel = max(channels, key=lambda i: i.get('video_count') or 0, default=None)
    return channel.get('id') if channel else None


def _largest_tags(payload: Optional[bytes]) -> dict:
    """The names of the two Tags on the most FileGroups: filtering by the largest Tag is the worst case a user can
    pick, and by both, the worst case of requiring several Tags."""
    try:
        tags = json.loads(payload)['tags']
    except Exception:
        tags = []
    tags = sorted(tags, key=lambda i: i.get('file_group_count') or 0, reverse=True)
    names = [i.get('name') for i in tags[:2]] + [None, None]
    return dict(largest_tag=names[0], second_largest_tag=names[1])


def discover_ids(base_url: str, log) -> dict:
    ids = {}

    def probe(key, method, path, body, *keys):
        r = request(base_url, method, path, body)
        probe.payloads[path] = r['payload']
        ids[key] = _first_id(r['payload'], *keys)
        log(f'  [discover ] {r["ms"]:9.1f} ms  {r["status"]}  {r["bytes"]:>9} B  {path}'
            + (f'  <-- {r["error"]}' if r['error'] else ''))

    probe.payloads = {}
    probe('video_id', 'POST', '/api/videos/search', {'offset': 0, 'limit': 1, 'order_by': '-published_datetime'},
          'file_groups')
    probe('archive_id', 'POST', '/api/archive/search', {'offset': 0, 'limit': 1}, 'file_groups')
    probe('doc_id', 'POST', '/api/docs/search', {'limit': 1}, 'file_groups')
    # A read starts at the first section at or after an ordinal: 0 is the start of any Doc.
    ids['doc_section'] = 0
    probe('channel_id', 'GET', '/api/videos/channels', None, 'channels')
    ids['largest_channel_id'] = _largest_channel_id(probe.payloads['/api/videos/channels'])
    probe('collection_id', 'GET', '/api/collections/', None, 'collections')
    ids.update(_largest_collections(probe.payloads['/api/collections/']))
    probe('repo_id', 'GET', '/api/repos/', None, 'repos')
    probe('tag_id', 'GET', '/api/tag', None, 'tags')
    ids.update(_largest_tags(probe.payloads['/api/tag']))
    log(f'  discovered ids: {ids}')
    return ids


def resolve(entry: dict, ids: dict) -> Optional[dict]:
    """Substitute discovered ids (and the {q} search term) into an entry.
    Returns None when a required id is missing."""
    needs = entry.get('needs')
    if needs and ids.get(needs) is None:
        return None
    e = dict(entry)
    q = ids.get('q', 'solar')
    e['path'] = e['path'].replace('{q}', urllib.parse.quote(q))
    values = {'{q}': q, **{'{%s}' % k: v for k, v in ids.items() if v is not None and k != 'q'}}

    def substitute(value):
        # A placeholder is a whole value, or a whole item of a list (e.g. tag_names).
        if isinstance(value, list):
            return [substitute(i) for i in value]
        return values.get(value, value) if isinstance(value, str) else value

    if e.get('body'):
        e['body'] = {bk: substitute(bv) for bk, bv in e['body'].items()}
    for k, v in ids.items():
        if v is None or k == 'q':
            continue
        e['path'] = e['path'].replace('{%s}' % k, str(v))
    return e


# ----------------------------------------------------------------------------------------------
# Runner
# ----------------------------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--host', choices=sorted(HOSTS), help=f'A host profile from {HOSTS_FILE}.')
    g.add_argument('--url', help='Ad-hoc base URL, e.g. https://192.0.2.10:8443 (hot only unless --ssh given).')
    ap.add_argument('--cold', action='store_true', help='Restart the API over SSH, run one cold pass first.')
    ap.add_argument('--cold-each', action='store_true',
                    help='Also restart before each COLD_EACH endpoint for per-endpoint cold numbers.')
    ap.add_argument('--hot-passes', type=int, default=3, help='Number of hot passes (default 3).')
    ap.add_argument('--query', default='solar',
                    help='Search term substituted for {q} in the catalog (default "solar"; "the" rows are fixed worst-case).')
    ap.add_argument('--only', help='Substring filter on endpoint names.')
    ap.add_argument('--timeout', type=float, default=180.0, help='Per-request timeout in seconds.')
    ap.add_argument('--restart-production', action='store_true',
                    help='Allow --cold on a host profile marked "production": true (it restarts the API users rely on).')
    ap.add_argument('--record', action='store_true',
                    help='Save the run to the history and report regressions against earlier runs of this host.')
    ap.add_argument('--recheck', type=int, default=5,
                    help='With --record, re-time each hot regression this many times before reporting it (default 5).')
    ap.add_argument('--data-dir', help='History and run output (default $WROLPI_BENCH_DIR or'
                                       ' ~/.local/share/wrolpi-bench).  Keep this outside the repository.')
    args = ap.parse_args()

    if args.host:
        host = dict(HOSTS[args.host], name=args.host)
    else:
        host = dict(url=args.url, name=args.url.replace('https://', '').replace('http://', '').replace(':', '_'),
                    ssh=None, ssh_opts=[], restart=None, drop_caches=None)
    if args.cold and not host.get('ssh'):
        ap.error('--cold requires a --host profile with SSH access')
    if args.cold and host.get('production') and not args.restart_production:
        ap.error(f'{host["name"]} is a production host; --cold restarts its API.  Add --restart-production to do it anyway.')
    host.setdefault('ssh_opts', [])

    base = host['url']
    started = datetime.datetime.now()
    stamp = started.strftime('%Y%m%d_%H%M%S')
    data_dir = api_perf_history.data_dir(args.data_dir)
    out_dir = data_dir / 'runs'
    out_dir.mkdir(exist_ok=True)
    out_csv = out_dir / f'{host["name"]}_{stamp}.csv'
    log_path = out_dir / f'{host["name"]}_{stamp}.log'
    log_file = open(log_path, 'w')

    def log(msg=''):
        print(msg, flush=True)
        log_file.write(msg + '\n')
        log_file.flush()

    log(f'== WROLPi API perf: {host["name"]} ({base}) at {stamp}')
    ready = wait_ready(base, timeout=30)
    log(f'  reachable (echo answered after {ready}s)')
    # Taken before the passes: load caused by this benchmark must not mark the host busy.
    # /api/statistics is fetched after the passes so it cannot warm anything a cold pass measures.
    status = get_json(base, '/api/status')
    load = get_json(base, '/controller/api/stats/load')
    cpu = get_json(base, '/controller/api/stats/cpu')

    ids = discover_ids(base, log)
    ids['q'] = args.query
    log(f'  query term: {args.query!r}')
    catalog = [e for e in (resolve(e, ids) for e in CATALOG) if e]
    skipped = [e['name'] for e in CATALOG if not resolve(e, ids)]
    if args.only:
        catalog = [e for e in catalog if args.only in e['name']]
    if skipped:
        log(f'  skipped (no id on this host): {skipped}')
    log(f'  {len(catalog)} endpoints')

    rows = []
    writer = csv.DictWriter(open(out_csv, 'w', newline=''),
                            fieldnames=['host', 'phase', 'pass', 'name', 'method', 'path', 'ms', 'status', 'bytes',
                                        'error', 'dropped_caches', 'ready_seconds'])
    writer.writeheader()

    def run_pass(phase: str, pass_no: int, entries, extra=None):
        for e in entries:
            r = request(base, e['method'], e['path'], e.get('body'), timeout=args.timeout)
            row = dict(host=host['name'], phase=phase, **{'pass': pass_no}, name=e['name'], method=e['method'],
                       path=e['path'], ms=r['ms'], status=r['status'], bytes=r['bytes'], error=r['error'] or '',
                       **(extra or {}))
            rows.append(row)
            writer.writerow(row)
            flag = '' if r['status'] == 200 else f'  <-- {r["error"]}'
            log(f'  [{phase:9}] {r["ms"]:9.1f} ms  {r["status"]}  {r["bytes"]:>9} B  {e["name"]}{flag}')

    # --- cold-each: restart before each key endpoint ---
    if args.cold and args.cold_each:
        log('\n-- cold-each: restart before each page endpoint')
        by_name = {e['name']: e for e in catalog}
        for name in COLD_EACH:
            if name not in by_name:
                continue
            info = go_cold(host, log)
            run_pass('cold-each', 0, [by_name[name]], extra=info)

    # --- cold pass: one restart, then every endpoint once, in catalog order ---
    if args.cold:
        log('\n-- cold pass: restart, then every endpoint once')
        info = go_cold(host, log)
        run_pass('cold', 0, catalog, extra=info)

    # --- hot passes ---
    for i in range(1, args.hot_passes + 1):
        log(f'\n-- hot pass {i}/{args.hot_passes}')
        run_pass('hot', i, catalog)

    # --- summary ---
    log(f'\n== Summary for {host["name"]} ({base})  [ms]')
    header = f'{"endpoint":42} {"cold-each":>9} {"cold":>9} {"hot min":>9} {"hot med":>9} {"hot max":>9} {"status":>6} {"bytes":>9}'
    log(header)
    log('-' * len(header))
    summary = []
    for e in catalog:
        name = e['name']
        ce = [r['ms'] for r in rows if r['name'] == name and r['phase'] == 'cold-each']
        cold = [r['ms'] for r in rows if r['name'] == name and r['phase'] == 'cold']
        hot = [r['ms'] for r in rows if r['name'] == name and r['phase'] == 'hot']
        statuses = {r['status'] for r in rows if r['name'] == name}
        size = max((r['bytes'] for r in rows if r['name'] == name), default=0)
        fmt = lambda v: f'{v:9.0f}' if v is not None else f'{"-":>9}'
        hot_min = min(hot) if hot else None
        hot_med = statistics.median(hot) if hot else None
        hot_max = max(hot) if hot else None
        summary.append(dict(name=name, cold_each=ce[0] if ce else None, cold=cold[0] if cold else None,
                            hot_min=hot_min, hot_med=hot_med, hot_max=hot_max, status=statuses, bytes=size))
        st = ','.join(str(s) for s in sorted(statuses, key=str))
        log(f'{name:42} {fmt(ce[0] if ce else None)} {fmt(cold[0] if cold else None)} {fmt(hot_min)} '
            f'{fmt(hot_med)} {fmt(hot_max)} {st:>6} {size:>9}')

    # Slowest endpoints, by hot median and by cold.
    def top(key, n=10):
        vals = [s for s in summary if s[key] is not None]
        return sorted(vals, key=lambda s: -s[key])[:n]

    log('\n-- slowest by hot median')
    for s in top('hot_med'):
        log(f'  {s["hot_med"]:9.0f} ms  {s["name"]}')
    if any(s['cold'] is not None for s in summary):
        log('\n-- slowest cold')
        for s in top('cold'):
            log(f'  {s["cold"]:9.0f} ms  {s["name"]}')

    # Page-load view: sum of the endpoints a page fires when opened (they run in parallel in the
    # browser, so the max is the floor and the sum is the ceiling of what the user waits).
    pages = {}
    for e in catalog:
        if e.get('page'):
            pages.setdefault(e['page'], []).append(e['name'])
    log('\n-- page load (hot median / cold): max = parallel floor, sum = serial ceiling')
    for page, names in sorted(pages.items()):
        ss = [s for s in summary if s['name'] in names]
        hm = [s['hot_med'] for s in ss if s['hot_med'] is not None]
        cd = [s['cold'] for s in ss if s['cold'] is not None]
        hot_txt = f'hot max {max(hm):7.0f} sum {sum(hm):7.0f}' if hm else 'hot -'
        cold_txt = f'cold max {max(cd):7.0f} sum {sum(cd):7.0f}' if cd else ''
        log(f'  {page:16} {hot_txt}   {cold_txt}   ({len(names)} calls)')

    if args.record:
        stats = get_json(base, '/api/statistics')
        context = api_perf_history.context_from_api(status, stats, load, cpu)
        api_perf_history.mark_unavailable(context, rows)
        conn = api_perf_history.connect(data_dir / 'history.db')
        run_id = api_perf_history.record_run(
            conn, host['name'], started.isoformat(timespec='seconds'), rows, context, cold=args.cold,
            query=args.query, extra_context=dict(hot_passes=args.hot_passes, only=args.only,
                                                 cold_each=args.cold_each, csv=out_csv.name))
        by_name = {e['name']: e for e in catalog}
        suspects = api_perf_history.needs_recheck(api_perf_history.evaluate(conn, run_id))
        if suspects and args.recheck > 0:
            log(f'\n-- rechecking {len(suspects)} possible regressions ({args.recheck} requests each)')
            for finding in suspects:
                e = by_name[finding['name']]
                times = []
                for _ in range(args.recheck):
                    r = request(base, e['method'], e['path'], e.get('body'), timeout=args.timeout)
                    if r['status'] == 200:
                        times.append(r['ms'])
                recheck_ms = statistics.median(times) if times else None
                api_perf_history.set_recheck(conn, run_id, finding['name'], 'hot', recheck_ms)
                log(f'  {finding["name"]}: run median {finding["ms"]:.0f} ms, recheck median '
                    f'{"failed" if recheck_ms is None else f"{recheck_ms:.0f} ms"}')
        log('\n' + api_perf_history.report(conn, run_id, Path(__file__).resolve().parent.parent))

    log(f'\nrows: {out_csv}\nlog:  {log_path}')


if __name__ == '__main__':
    sys.exit(main())
