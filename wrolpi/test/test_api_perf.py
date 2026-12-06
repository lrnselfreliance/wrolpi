"""Tests for the API benchmark scripts: scripts/api_perf.py (endpoint catalog) and scripts/api_perf_history.py
(history and regression detection).  No requests are made; history is synthetic."""
import importlib
import json
import re
import sys

import pytest

from wrolpi.api_utils import api_app
from wrolpi.vars import PROJECT_DIR

sys.path.insert(0, str(PROJECT_DIR / 'scripts'))
api_perf = importlib.import_module('api_perf')
api_perf_history = importlib.import_module('api_perf_history')

PARAM = re.compile(r'<[^>]+>|{[^}]+}')


def shape(path: str) -> str:
    """'/api/videos/{video_id}?x=1' and 'api/videos/<file_group_id:int>' both become '/api/videos/*'."""
    path = path.split('?', 1)[0]
    path = PARAM.sub('*', path)
    return '/' + path.strip('/')


def routes():
    """(method, shape) of every /api route.  Others (sanic-ext's /docs, registered once the app has started in
    an earlier test) are not part of what the benchmark covers."""
    found = set()
    for route in api_app.router.routes:
        path = shape(route.path)
        if path != '/api' and not path.startswith('/api/'):
            continue
        for method in route.methods:
            found.add((method, path))
    return found


def test_catalog_covers_get_routes():
    """Every GET route is timed or deliberately excluded, so new endpoints are not silently left out."""
    covered = {shape(e['path']) for e in api_perf.CATALOG if e['method'] == 'GET'}
    covered |= {shape(p) for p in api_perf.EXCLUDED}
    missing = sorted(path for method, path in routes() if method == 'GET' and path not in covered)
    assert not missing, f'Add these GET routes to CATALOG or EXCLUDED in scripts/api_perf.py: {missing}'


def test_catalog_entries_exist():
    """Every catalog entry and exclusion names a route the API still serves."""
    served = routes()
    stale = [(e['method'], e['path']) for e in api_perf.CATALOG if (e['method'], shape(e['path'])) not in served]
    assert not stale, f'CATALOG entries for routes that no longer exist: {stale}'
    served_paths = {path for _, path in served}
    stale = [p for p in api_perf.EXCLUDED if shape(p) not in served_paths]
    assert not stale, f'EXCLUDED entries for routes that no longer exist: {stale}'


def test_catalog_needs_are_discovered():
    """Every id a catalog entry needs is discovered at runtime (or the entry would always be skipped)."""
    source = (PROJECT_DIR / 'scripts/api_perf.py').read_text()
    discovered = set(re.findall(r"probe\('(\w+)'", source))
    discovered |= set(re.findall(r"ids\['(\w+)'\] = ", source))
    discovered |= set(api_perf._largest_collections(None)) | set(api_perf._largest_tags(None))
    needs = {e['needs'] for e in api_perf.CATALOG if e.get('needs')}
    assert needs <= discovered, f'Not discovered: {needs - discovered}'


def test_largest_collections():
    """Searching within a collection is timed against the largest of each kind."""
    payload = json.dumps({'collections': [
        dict(id=1, kind='domain', name='small.example', item_count=3),
        dict(id=2, kind='domain', name='big.example', item_count=30),
        dict(id=3, kind='author', name='An Author', item_count=None),
        dict(id=4, kind='author', name='Prolific Author', item_count=9),
        dict(id=5, kind='playlist', name='ignored', item_count=99),
    ]}).encode()
    assert api_perf._largest_collections(payload) == dict(
        largest_domain='big.example', largest_author='Prolific Author', largest_subject=None)
    assert api_perf._largest_collections(None) == dict(largest_domain=None, largest_author=None,
                                                       largest_subject=None)


def test_largest_channel_id():
    payload = json.dumps({'channels': [dict(id=7, video_count=2), dict(id=8, video_count=20),
                                       dict(id=9, video_count=None)]}).encode()
    assert api_perf._largest_channel_id(payload) == 8
    assert api_perf._largest_channel_id(json.dumps({'channels': []}).encode()) is None
    assert api_perf._largest_channel_id(b'not json') is None


def test_largest_tags():
    payload = json.dumps({'tags': [dict(name='small', file_group_count=1), dict(name='big', file_group_count=50),
                                   dict(name='middle', file_group_count=7), dict(name='none', file_group_count=None)]})
    assert api_perf._largest_tags(payload.encode()) == dict(largest_tag='big', second_largest_tag='middle')
    assert api_perf._largest_tags(json.dumps({'tags': [dict(name='only', file_group_count=2)]}).encode()) == \
           dict(largest_tag='only', second_largest_tag=None)
    assert api_perf._largest_tags(None) == dict(largest_tag=None, second_largest_tag=None)


def test_resolve_substitutes_list_items():
    """Placeholders are replaced as whole values and as whole list items; other values are left alone."""
    entry = dict(name='x', method='POST', path='/api/files/search', needs='second_largest_tag',
                 body={'search_str': '{q}', 'tag_names': ['{largest_tag}', '{second_largest_tag}'], 'limit': 20,
                       'any_tag': False, 'channel_id': '{largest_channel_id}'})
    ids = dict(q='solar', largest_tag='big', second_largest_tag='middle', largest_channel_id=8)
    assert api_perf.resolve(entry, ids)['body'] == dict(search_str='solar', tag_names=['big', 'middle'], limit=20,
                                                        any_tag=False, channel_id=8)
    assert api_perf.resolve(entry, dict(ids, second_largest_tag=None)) is None


# ----------------------------------------------------------------------------------------------
# History
# ----------------------------------------------------------------------------------------------

@pytest.fixture
def history(tmp_path):
    conn = api_perf_history.connect(tmp_path / 'history.db')
    yield conn
    conn.close()


def rows_for(timings: dict, phase='hot', passes=3, status=200, size=1000):
    """CSV-like rows: every endpoint answers in the given ms on every pass."""
    rows = []
    for name, ms in timings.items():
        for i in range(passes):
            rows.append(dict(name=name, phase=phase, method='GET', path=f'/api/{name}', ms=ms, status=status,
                             bytes=size, **{'pass': i + 1}))
    return rows


def record(conn, day: int, timings: dict, commit='aaaa', busy=False, **kwargs) -> int:
    context = dict(git_commit=commit, busy=busy, busy_reason='downloads' if busy else None)
    return api_perf_history.record_run(conn, 'host', f'2026-01-{day:02d}T00:00:00', rows_for(timings, **kwargs),
                                       context)


def kinds(conn, run_id, name='a'):
    return {f['kind'] for f in api_perf_history.evaluate(conn, run_id) if f['name'] == name}


def test_first_run_has_no_baseline(history):
    run_id = record(history, 1, {'a': 50})
    assert kinds(history, run_id) == {'new'}


def test_regression_needs_ratio_and_absolute_increase(history):
    for day in range(1, 6):
        record(history, day, {'a': 200, 'b': 10})
    # a: 200 -> 300 is +100 ms and 1.5x; b: 10 -> 90 is 9x but only +80 ms.
    run_id = record(history, 6, {'a': 300, 'b': 90})
    assert kinds(history, run_id, 'a') == {'regression'}
    assert kinds(history, run_id, 'b') == set()


def test_below_ratio_is_not_a_regression(history):
    for day in range(1, 6):
        record(history, day, {'a': 1000})
    run_id = record(history, 6, {'a': 1400})  # +400 ms but only 1.4x
    assert 'regression' not in kinds(history, run_id)


def test_improvement(history):
    for day in range(1, 6):
        record(history, day, {'a': 900})
    run_id = record(history, 6, {'a': 300})
    assert kinds(history, run_id) == {'improvement'}


def test_baseline_is_median_of_recent_runs(history):
    """One noisy earlier run does not move the baseline; runs older than BASELINE_RUNS are ignored."""
    record(history, 1, {'a': 5000})  # older than the baseline window
    for day, ms in zip(range(2, 7), [200, 200, 2000, 200, 200]):
        record(history, day, {'a': ms})
    run_id = record(history, 7, {'a': 320})
    [finding] = [f for f in api_perf_history.evaluate(history, run_id) if f['kind'] == 'regression']
    assert finding['baseline_ms'] == 200
    assert finding['baseline_runs'] == api_perf_history.BASELINE_RUNS


def test_busy_runs_are_not_baselines(history):
    for day in range(1, 6):
        record(history, day, {'a': 200})
    record(history, 6, {'a': 5000}, busy=True)
    run_id = record(history, 7, {'a': 210})
    assert kinds(history, run_id) == set()


def test_phases_have_separate_baselines(history):
    """A cold request is compared with earlier cold requests, never with hot ones."""
    for day in range(1, 6):
        record(history, day, {'a': 100})
    run_id = record(history, 6, {'a': 3000}, phase='cold', passes=1)
    assert kinds(history, run_id) == {'new'}


def test_errors_are_reported_and_not_baselines(history):
    for day in range(1, 6):
        record(history, day, {'a': 200})
    run_id = record(history, 6, {'a': 30}, status=500)
    assert kinds(history, run_id) == {'error'}
    run_id = record(history, 7, {'a': 210})
    assert kinds(history, run_id) == set()


def test_recheck_overrides_run_median(history):
    """A hot regression that does not survive the recheck is not reported."""
    for day in range(1, 6):
        record(history, day, {'a': 200})
    run_id = record(history, 6, {'a': 900})
    findings = api_perf_history.evaluate(history, run_id)
    assert [f['name'] for f in api_perf_history.needs_recheck(findings)] == ['a']

    api_perf_history.set_recheck(history, run_id, 'a', 'hot', 210)
    assert kinds(history, run_id) == set()

    api_perf_history.set_recheck(history, run_id, 'a', 'hot', 800)
    [finding] = api_perf_history.evaluate(history, run_id)
    assert finding['kind'] == 'regression' and finding['rechecked']
    assert not api_perf_history.needs_recheck([finding])


def test_cold_regressions_are_not_rechecked(history):
    for day in range(1, 6):
        record(history, day, {'a': 200}, phase='cold', passes=1)
    run_id = record(history, 6, {'a': 900}, phase='cold', passes=1)
    findings = api_perf_history.evaluate(history, run_id)
    assert [f['kind'] for f in findings] == ['regression']
    assert api_perf_history.needs_recheck(findings) == []


def test_slow_drift_is_reported_as_trend(history):
    """Each run is only a little slower than the last, so no single run regresses, but the drift shows."""
    for day, ms in enumerate([200, 205, 210, 215, 220, 260, 270, 280, 290], start=1):
        record(history, day, {'a': ms})
    run_id = record(history, 10, {'a': 300})
    assert kinds(history, run_id) == {'trend'}


def test_slow_endpoint_without_history(history):
    run_id = record(history, 1, {'a': api_perf_history.SLOW_MS + 1})
    assert kinds(history, run_id) == {'new', 'slow'}


def test_context_from_api_marks_busy():
    status = dict(version='1.0\n', current_commit='abc', downloads=dict(pending=3, stopped=False, disabled=False))
    stats = dict(file_statistics=dict(total_count=10, video_count=2), global_statistics=dict(db_size=4096))
    context = api_perf_history.context_from_api(status, stats, load=dict(minute_1='0.5'), cpu=dict(cores=4))
    assert context['version'] == '1.0' and context['git_commit'] == 'abc'
    assert context['busy'] and 'downloads' in context['busy_reason']
    assert (context['file_count'], context['video_count'], context['db_size']) == (10, 2, 4096)

    status['downloads']['stopped'] = True
    context = api_perf_history.context_from_api(status, stats, load=dict(minute_1='9.5'), cpu=dict(cores=4))
    assert context['busy'] and 'load' in context['busy_reason']

    context = api_perf_history.context_from_api(status, None, load=None, cpu=None)
    assert not context['busy'] and context['file_count'] is None


def test_unavailable_api_marks_run_busy(history):
    """Requests redirected to the fallback UI (the API was down) make the run untrustworthy."""
    rows = rows_for({'a': 10, 'b': 10})
    assert not api_perf_history.mark_unavailable({}, rows).get('busy')
    rows[0]['status'] = 503  # one endpoint timed out; the API was up
    assert not api_perf_history.mark_unavailable({}, rows).get('busy')
    rows[-1]['status'] = 302
    context = api_perf_history.mark_unavailable(dict(busy=True, busy_reason='load 9 > 4 cores'), rows)
    assert context['busy'] and context['busy_reason'] == 'load 9 > 4 cores; API unavailable for 1 of 6 requests'


def test_import_csv(history, tmp_path):
    csv_path = tmp_path / 'somehost_20260101_120000.csv'
    csv_path.write_text(
        'host,phase,pass,name,method,path,ms,status,bytes,error,dropped_caches,ready_seconds\n'
        'somehost,cold,0,a,GET,/api/a,900.0,200,10,,False,5\n'
        'somehost,hot,1,a,GET,/api/a,100.0,200,10,,,\n'
        'somehost,hot,2,a,GET,/api/a,120.0,200,10,,,\n'
        'somehost,hot,3,a,GET,/api/a,110.0,HTML,10,non-JSON 200,,\n'
    )
    run_id = api_perf_history.import_csv(history, csv_path)
    run = history.execute('SELECT * FROM run WHERE id = ?', (run_id,)).fetchone()
    assert (run['host'], run['started_at'], run['cold'], run['source']) == \
           ('somehost', '2026-01-01T12:00:00', 1, 'import')
    hot = history.execute("SELECT * FROM result WHERE run_id = ? AND phase = 'hot'", (run_id,)).fetchone()
    assert (hot['n'], hot['median_ms'], hot['errors']) == (3, 110.0, 1)

    assert api_perf_history.import_csv(history, csv_path) is None, 'imported twice'
    other = tmp_path / 'notes.csv'
    other.write_text('a,b\n1,2\n')
    assert api_perf_history.import_csv(history, other) is None


def test_suspect_paths():
    assert 'modules/videos' in api_perf_history.suspect_paths('videos/search (page 1, newest)')
    assert 'wrolpi/files' in api_perf_history.suspect_paths('files/search (query)')
    assert 'wrolpi/db.py' in api_perf_history.suspect_paths('unknown')
