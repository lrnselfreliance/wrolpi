"""Torrents: qBittorrent kept as config/torrents/ says, and the config following qBittorrent's WebUI."""
import asyncio
import configparser
import json
import subprocess
import time
from pathlib import Path
from unittest import mock

import aiohttp
import pytest
import yaml
from aiohttp import web

from modules.torrents import lib, qbittorrent, qbittorrent_prepare

REPOSITORY = Path(__file__).parent.parent.parent.parent
A, B, C = 'a' * 40, 'b' * 40, 'c' * 40


def make_entity(config, slug, torrent_file=True, **values):
    entity = dict(slug=slug, name=f'torrent {slug[:4]}', save_path='torrents', **values)
    config.create(slug, entity)
    if torrent_file:
        config.get_torrent_file(slug).write_bytes(f'torrent {slug}'.encode())


def qbt_torrent(hash_, tags='wrolpi', state='uploading', progress=1.0, save_path=None, **values):
    return dict(hash=hash_, name=f'torrent {hash_[:4]}', tags=tags, state=state, progress=progress,
                save_path=save_path or str(lib.get_media_directory() / 'torrents'),
                magnet_uri=f'magnet:?xt=urn:btih:{hash_}', **values)


async def test_preferences(test_directory, fake_qbittorrent):
    client = fake_qbittorrent()
    changed = await lib.enforce_preferences(client, {'state': 'connected', 'forwarded_port': 36523})
    assert changed['upnp'] is False
    assert changed['lsd'] is False
    assert changed['listen_port'] == 36523
    assert changed['autorun_enabled'] is False and changed['autorun_on_torrent_added_enabled'] is False
    assert changed['anonymous_mode'] is True
    assert changed['save_path'] == str(test_directory / 'torrents')
    # Already right: not set again.
    assert 'current_network_interface' not in changed
    assert await lib.enforce_preferences(client, {'state': 'connected', 'forwarded_port': 36523}) == {}
    # Without a forwarded port, the listening port is left alone.
    assert 'listen_port' not in lib.desired_preferences({'state': 'connected', 'forwarded_port': None})


async def test_webui_changes_only_its_preferences(test_directory, fake_qbittorrent):
    """The WebUI's Save sends every setting in its dialog; only those on the allowlist reach qBittorrent."""
    client = fake_qbittorrent(preferences={'max_active_downloads': 3, 'autorun_enabled': False, 'web_ui_port': 8091,
                                           'save_path': '/media/wrolpi/torrents'})
    ignored = await lib.set_webui_preferences({
        'max_active_downloads': 10, 'max_active_torrents': 20, 'queueing_enabled': True,
        # Would run a program, lock WROLPi out of the WebUI, or write files outside the library.
        'autorun_enabled': True, 'autorun_program': 'sh -c "id"', 'web_ui_port': 8091, 'save_path': '/etc',
    }, client=client)
    assert client.calls == [('set_preferences', {'max_active_downloads': 10, 'max_active_torrents': 20,
                                                 'queueing_enabled': True})]
    # Unchanged settings (the dialog sends them all) are not reported.
    assert ignored == ['autorun_enabled', 'autorun_program', 'save_path']

    # Nothing allowed: qBittorrent is not asked to change anything.
    client.calls.clear()
    assert await lib.set_webui_preferences({'autorun_enabled': True}, client=client) == ['autorun_enabled']
    assert client.calls == []


async def test_saving_preferences_waits_for_qbittorrent(unused_tcp_port):
    """qBittorrent takes seconds to save a changed setting (more on a busy drive); the WebUI's Save must not fail
    while it does.  Other requests keep the short timeout."""
    async def slow(request):
        await asyncio.sleep(0.5)
        return web.Response(text='v5.1.0' if request.path.endswith('version') else '')

    app = web.Application()
    app.router.add_route('*', '/api/v2/app/{name}', slow)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, '127.0.0.1', unused_tcp_port).start()
    try:
        client = qbittorrent.QBittorrent(f'http://127.0.0.1:{unused_tcp_port}')
        with mock.patch.object(qbittorrent, 'TIMEOUT', aiohttp.ClientTimeout(total=0.2)), \
                mock.patch.object(qbittorrent, 'SAVE_TIMEOUT', aiohttp.ClientTimeout(total=5)):
            await client.set_preferences({'max_active_torrents': 10})
            with pytest.raises(qbittorrent.QBittorrentUnavailable):
                await client.version()
    finally:
        await runner.cleanup()


def test_webui_cannot_change_what_wrolpi_sets(test_directory):
    """WROLPi enforces these every pass; the WebUI changing them would only be undone (or briefly take effect)."""
    managed = set(lib.desired_preferences({'state': 'connected', 'forwarded_port': 36523}))
    assert not managed & lib.WEBUI_PREFERENCES
    for refused in ('autorun_enabled', 'autorun_program', 'autorun_on_torrent_added_enabled',
                    'autorun_on_torrent_added_program', 'web_ui_address', 'web_ui_port', 'bypass_auth_subnet_whitelist',
                    'save_path', 'temp_path', 'export_dir', 'export_dir_fin', 'scan_dirs', 'file_log_path',
                    'proxy_type', 'max_ratio_act', 'current_network_interface'):
        assert refused not in lib.WEBUI_PREFERENCES, refused


async def test_new_profile_gets_every_torrent(test_torrents_config, fake_qbittorrent):
    make_entity(test_torrents_config, A)
    make_entity(test_torrents_config, B, torrent_file=False, magnet=f'magnet:?xt=urn:btih:{B}', paused=True)
    client = fake_qbittorrent()

    done = await lib.reconcile(client, wrol_mode=False)
    assert sorted(done['added']) == [A, B]
    assert set(await client.tags()) == {lib.TAG, lib.WROL_MODE_TAG}
    adds = {c[2] or c[3]: c for c in client.calls if c[0] == 'add'}
    # From its .torrent file (re-checked, never re-downloaded), into its directory.
    _, save_path, torrent, url, tags, stopped = adds[f'torrent {A}'.encode()]
    assert save_path == str(lib.get_media_directory() / 'torrents')
    assert (tags, stopped) == ([lib.TAG], False)
    # Only a magnet link: added from that.  Paused stays paused.
    _, _, _, url, tags, stopped = adds[f'magnet:?xt=urn:btih:{B}']
    assert (tags, stopped) == ([lib.TAG], True)


async def test_new_profile_in_wrol_mode(test_torrents_config, fake_qbittorrent):
    make_entity(test_torrents_config, A)
    client = fake_qbittorrent()
    await lib.reconcile(client, wrol_mode=True)
    _, _, _, _, tags, stopped = next(c for c in client.calls if c[0] == 'add')
    # Started again when WROL Mode ends.
    assert stopped and lib.WROL_MODE_TAG in tags


async def test_adopts_torrents_added_in_the_webui(test_torrents_config, fake_qbittorrent):
    client = fake_qbittorrent([qbt_torrent(A, tags='', state='downloading', progress=0.2,
                                           save_path=str(lib.get_media_directory() / 'maps'))],
                              tags=[lib.TAG])
    done = await lib.reconcile(client, wrol_mode=False)
    assert done['adopted'] == [A]
    entity = test_torrents_config.get(A)
    assert entity['save_path'] == 'maps'
    assert entity['paused'] is False
    assert entity['magnet'] == f'magnet:?xt=urn:btih:{A}'
    assert test_torrents_config.get_torrent_file(A).read_bytes() == f'torrent {A}'.encode()
    assert (await client.torrents())[0]['tags'] == lib.TAG


@pytest.mark.parametrize('save_path', ['{media}', '{media}/config', '/etc'])
async def test_webui_torrent_outside_a_library_directory_is_refused(test_torrents_config, fake_qbittorrent,
                                                                    save_path):
    """A torrent added in the WebUI to the media directory itself (or outside the library) could replace WROLPi's
    config; it is removed from qBittorrent at once (even before its metadata arrives), its files kept."""
    client = fake_qbittorrent([qbt_torrent(A, tags='', state='metaDL', progress=0,
                                           save_path=save_path.format(media=lib.get_media_directory()))],
                              tags=[lib.TAG], metadata=False)
    with mock.patch.object(lib.Events, 'send_torrent_refused') as send_torrent_refused:
        done = await lib.reconcile(client, wrol_mode=False)
    assert done['refused'] == [A]
    assert done['adopted'] == []
    assert ('delete', [A], False) in client.calls
    assert await client.torrents() == []
    assert test_torrents_config.get(A) is None
    send_torrent_refused.assert_called_once()
    assert f'torrent {A[:4]}' in send_torrent_refused.call_args.args[0]


async def test_moved_out_of_the_library_in_the_webui_is_moved_back(test_torrents_config, fake_qbittorrent):
    make_entity(test_torrents_config, A)
    client = fake_qbittorrent([qbt_torrent(A, save_path=str(lib.get_media_directory()))], tags=[lib.TAG])
    with mock.patch.object(lib.Events, 'send_torrent_refused') as send_torrent_refused:
        done = await lib.reconcile(client, wrol_mode=False)
    assert done['moved_back'] == [A]
    assert ('set_location', [A], str(lib.get_media_directory() / 'torrents')) in client.calls
    assert (await client.torrents())[0]['save_path'] == str(lib.get_media_directory() / 'torrents')
    send_torrent_refused.assert_called_once()

    # Moved to another library directory: that is the user's choice.
    await client.set_location([A], str(lib.get_media_directory() / 'maps'))
    done = await lib.reconcile(client, wrol_mode=False)
    assert done['moved_back'] == []


async def test_shared_from_the_media_directory_is_kept(test_torrents_config, fake_qbittorrent):
    """Share seeds a top-level directory from the media directory; the config records that, so it stays."""
    make_entity(test_torrents_config, A)
    test_torrents_config.update(A, save_path='.')
    client = fake_qbittorrent([qbt_torrent(A, save_path=str(lib.get_media_directory()))], tags=[lib.TAG])
    done = await lib.reconcile(client, wrol_mode=False)
    assert done['moved_back'] == []
    assert not [c for c in client.calls if c[0] in ('set_location', 'delete')]


async def test_untagged_wrolpi_torrent_is_kept_not_refused(test_torrents_config, fake_qbittorrent):
    """A WROLPi torrent whose tag was removed in the WebUI is still WROLPi's: tagged again and moved back, never
    removed from qBittorrent (which the next pass would take as "removed in the WebUI", and forget it)."""
    make_entity(test_torrents_config, A)
    client = fake_qbittorrent([qbt_torrent(A, save_path=str(lib.get_media_directory()))], tags=[lib.TAG])
    state = lib.ReconcileState()
    with mock.patch.object(lib.Events, 'send_torrent_refused'):
        await lib.reconcile(client, wrol_mode=False, state=state)
        await client.remove_tags([A], lib.TAG)
        await client.set_location([A], str(lib.get_media_directory()))
        done = await lib.reconcile(client, wrol_mode=False, state=state)
        assert (done['refused'], done['moved_back']) == ([], [A])
        assert not [c for c in client.calls if c[0] == 'delete']
        torrent, = await client.torrents()
        assert lib.TAG in torrent['tags']
        assert torrent['save_path'] == str(lib.get_media_directory() / 'torrents')
        done = await lib.reconcile(client, wrol_mode=False, state=state)
    assert done['forgotten'] == []
    assert test_torrents_config.get(A) is not None
    assert test_torrents_config.get_torrent_file(A).is_file()


async def test_webui_download_path_outside_a_library_directory_is_refused(test_torrents_config, fake_qbittorrent):
    """qBittorrent keeps a torrent's incomplete files in its download path, which the WebUI can set per torrent."""
    client = fake_qbittorrent([qbt_torrent(A, tags='', state='metaDL', progress=0,
                                           download_path=str(lib.get_media_directory()))],
                              tags=[lib.TAG], metadata=False)
    with mock.patch.object(lib.Events, 'send_torrent_refused'):
        done = await lib.reconcile(client, wrol_mode=False)
    assert done['refused'] == [A]


async def test_wrolpi_torrent_download_path_is_moved_back(test_torrents_config, fake_qbittorrent):
    make_entity(test_torrents_config, A)
    client = fake_qbittorrent([qbt_torrent(A, state='downloading', progress=0.5,
                                           download_path=str(lib.get_media_directory()))], tags=[lib.TAG])
    with mock.patch.object(lib.Events, 'send_torrent_refused') as send_torrent_refused:
        done = await lib.reconcile(client, wrol_mode=False)
    assert done['moved_back'] == [A]
    assert ('set_download_path', [A], str(lib.get_media_directory() / 'torrents')) in client.calls
    send_torrent_refused.assert_called_once()


async def test_finished_torrent_download_path_is_left_alone(test_torrents_config, fake_qbittorrent):
    """A finished torrent's files are in its save path; the download path it kept them in is no longer used."""
    make_entity(test_torrents_config, A)
    client = fake_qbittorrent([qbt_torrent(A, download_path=str(lib.get_media_directory()))], tags=[lib.TAG])
    done = await lib.reconcile(client, wrol_mode=False)
    assert done['moved_back'] == []
    assert not [c for c in client.calls if c[0] == 'set_download_path']


async def test_waits_for_metadata_before_adopting(test_torrents_config, fake_qbittorrent):
    client = fake_qbittorrent([qbt_torrent(A, tags='', state='metaDL', progress=0)], tags=[lib.TAG], metadata=False)
    done = await lib.reconcile(client, wrol_mode=False)
    assert done['adopted'] == []
    assert test_torrents_config.get(A) is None


async def test_removed_in_the_webui_leaves_the_config(test_torrents_config, fake_qbittorrent):
    make_entity(test_torrents_config, A)
    client = fake_qbittorrent([qbt_torrent(A)], tags=[lib.TAG])
    state = lib.ReconcileState()
    await lib.reconcile(client, wrol_mode=False, state=state)
    await client.delete([A])
    done = await lib.reconcile(client, wrol_mode=False, state=state)
    assert done['forgotten'] == [A]
    assert test_torrents_config.get(A) is None
    assert not test_torrents_config.get_file(A).exists()
    assert not test_torrents_config.get_torrent_file(A).exists()


def failed_to_resume(hash_, timestamp=None):
    """qBittorrent's log entry for a torrent it could not load, logged a moment from now unless told when."""
    return (timestamp or time.time() + 1,
            f'Failed to resume torrent. Torrent: "{hash_}". Reason: "File size exceeds limit."')


async def test_failed_to_load_is_not_forgotten(test_torrents_config, fake_qbittorrent):
    """A torrent qBittorrent could not load when it started is missing from it, but was not "removed in the WebUI":
    it stays in the config, and is not added again (which would replace the resume data qBittorrent still has)."""
    make_entity(test_torrents_config, A)
    make_entity(test_torrents_config, B)
    client = fake_qbittorrent([qbt_torrent(A), qbt_torrent(B)], tags=[lib.TAG])
    state = lib.ReconcileState()
    await lib.reconcile(client, wrol_mode=False, state=state)
    # qBittorrent restarts, and cannot load A.  B is removed in the WebUI.
    await client.delete([A, B])
    client.calls.clear()
    client.critical_messages = [failed_to_resume(A)]
    with mock.patch.object(lib.Events, 'send_torrent_not_loaded') as send_torrent_not_loaded:
        done = await lib.reconcile(client, wrol_mode=False, state=state)
        assert done['forgotten'] == [B] and done['not_loaded'] == [A] and done['added'] == []
        with mock.patch.object(lib.time, 'monotonic', return_value=lib.time.monotonic() + lib.ADD_GRACE_SECONDS * 2):
            done = await lib.reconcile(client, wrol_mode=False, state=state)
        # Reported once, and never added again.
        assert not any(done.values())
        send_torrent_not_loaded.assert_called_once()
        assert f'torrent {A[:4]}' in send_torrent_not_loaded.call_args.args[0]
    assert not [c for c in client.calls if c[0] == 'add']
    assert test_torrents_config.get(A) and test_torrents_config.get_torrent_file(A).is_file()
    assert test_torrents_config.get(B) is None

    # The error leaves qBittorrent's log (which keeps only the newest): the torrent is still not loaded.
    client.critical_messages = []
    with mock.patch.object(lib.time, 'monotonic', return_value=lib.time.monotonic() + lib.ADD_GRACE_SECONDS * 2):
        assert not any((await lib.reconcile(client, wrol_mode=False, state=state)).values())
    assert test_torrents_config.get(A) and not [c for c in client.calls if c[0] == 'add']

    # qBittorrent restarts again, and loads it.
    client._torrents[A] = qbt_torrent(A)
    assert not any((await lib.reconcile(client, wrol_mode=False, state=state)).values())
    # Removed in the WebUI now, it is forgotten.
    await client.delete([A])
    assert (await lib.reconcile(client, wrol_mode=False, state=state))['forgotten'] == [A]
    assert test_torrents_config.get(A) is None


async def test_older_error_does_not_keep_a_torrent_removed_in_the_webui(test_torrents_config, fake_qbittorrent):
    """qBittorrent logs errors naming a torrent it has loaded (its resume data could not be saved); they stay in its
    log.  Only an error since the torrent was last in qBittorrent says it could not be loaded."""
    make_entity(test_torrents_config, A)
    client = fake_qbittorrent([qbt_torrent(A)], tags=[lib.TAG])
    client.critical_messages = [(time.time() - 100, f"Couldn't save torrent resume data to '{A}.fastresume'.")]
    state = lib.ReconcileState()
    await lib.reconcile(client, wrol_mode=False, state=state)
    await client.delete([A])
    with mock.patch.object(lib.Events, 'send_torrent_not_loaded') as send_torrent_not_loaded:
        done = await lib.reconcile(client, wrol_mode=False, state=state)
    assert done['forgotten'] == [A] and done['not_loaded'] == []
    send_torrent_not_loaded.assert_not_called()
    assert test_torrents_config.get(A) is None


async def test_failed_to_load_are_reported_together(test_torrents_config, fake_qbittorrent):
    """Only the newest event of a subject is shown, so one event names every torrent."""
    make_entity(test_torrents_config, A)
    make_entity(test_torrents_config, B)
    client = fake_qbittorrent([], tags=[lib.TAG])
    client.critical_messages = [failed_to_resume(A), failed_to_resume(B)]
    with mock.patch.object(lib.Events, 'send_torrent_not_loaded') as send_torrent_not_loaded:
        done = await lib.reconcile(client, wrol_mode=False, state=lib.ReconcileState())
    assert done['not_loaded'] == [A, B]
    send_torrent_not_loaded.assert_called_once()
    message = send_torrent_not_loaded.call_args.args[0]
    assert f'torrent {A[:4]}' in message and f'torrent {B[:4]}' in message


async def test_failed_to_load_is_not_added_again_after_a_restart(test_torrents_config, fake_qbittorrent):
    """WROLPi restarted too, so it has never seen the torrent: it is still not added from the config."""
    make_entity(test_torrents_config, A)
    client = fake_qbittorrent([], tags=[lib.TAG])
    client.critical_messages = [failed_to_resume(A)]
    state = lib.ReconcileState()
    with mock.patch.object(lib.Events, 'send_torrent_not_loaded'):
        with mock.patch.object(lib.time, 'monotonic', return_value=1000.0):
            assert (await lib.reconcile(client, wrol_mode=False, state=state))['not_loaded'] == [A]
        with mock.patch.object(lib.time, 'monotonic', return_value=1000.0 + lib.ADD_GRACE_SECONDS):
            done = await lib.reconcile(client, wrol_mode=False, state=state)
    assert done['added'] == [] and done['forgotten'] == []
    assert not [c for c in client.calls if c[0] == 'add']
    assert test_torrents_config.get(A)


async def test_being_added_is_not_forgotten(test_torrents_config, fake_qbittorrent):
    """A torrent in the config, which qBittorrent has not shown yet, is being added (by another process); it is not
    "removed in the WebUI"."""
    make_entity(test_torrents_config, A)
    client = fake_qbittorrent([], tags=[lib.TAG])
    state = lib.ReconcileState()
    done = await lib.reconcile(client, wrol_mode=False, state=state)
    assert done['forgotten'] == [] and done['added'] == []
    assert test_torrents_config.get(A) and test_torrents_config.get_torrent_file(A).is_file()
    # The add lands.
    await lib.add_from_config(client, test_torrents_config.get(A), stopped=False)
    done = await lib.reconcile(client, wrol_mode=False, state=state)
    assert not any(done.values())
    assert test_torrents_config.get(A)


async def test_never_shown_is_added_again(test_torrents_config, fake_qbittorrent):
    """One still missing after the grace period (its add failed, or a restored config) is added, not forgotten."""
    make_entity(test_torrents_config, A)
    client = fake_qbittorrent([], tags=[lib.TAG])
    state = lib.ReconcileState()
    with mock.patch.object(lib.time, 'monotonic', return_value=1000.0):
        assert (await lib.reconcile(client, wrol_mode=False, state=state))['added'] == []
    with mock.patch.object(lib.time, 'monotonic', return_value=1000.0 + lib.ADD_GRACE_SECONDS):
        done = await lib.reconcile(client, wrol_mode=False, state=state)
    assert done['added'] == [A] and done['forgotten'] == []
    assert A in {t['hash'] for t in await client.torrents()}


async def test_removed_from_the_config_leaves_qbittorrent_keeping_files(test_torrents_config, fake_qbittorrent):
    client = fake_qbittorrent([qbt_torrent(A)], tags=[lib.TAG])
    done = await lib.reconcile(client, wrol_mode=False)
    assert done['removed'] == [A]
    assert ('delete', [A], False) in client.calls


async def test_pausing_in_the_webui_is_saved(test_torrents_config, fake_qbittorrent):
    make_entity(test_torrents_config, A)
    client = fake_qbittorrent([qbt_torrent(A, state='stoppedUP')], tags=[lib.TAG])
    await lib.reconcile(client, wrol_mode=False)
    assert test_torrents_config.get(A)['paused'] is True
    await client.start([A])
    await lib.reconcile(client, wrol_mode=False)
    assert test_torrents_config.get(A)['paused'] is False


async def test_wrol_mode_stops_torrents_and_starts_them_again(test_torrents_config, fake_qbittorrent):
    make_entity(test_torrents_config, A, complete=True)
    make_entity(test_torrents_config, B, paused=True, complete=True)
    client = fake_qbittorrent([qbt_torrent(A), qbt_torrent(B, state='stoppedUP')], tags=[lib.TAG])

    done = await lib.reconcile(client, wrol_mode=True)
    assert done['stopped'] == [A]
    # The user's wishes are unchanged.
    assert test_torrents_config.get(A)['paused'] is False

    done = await lib.reconcile(client, wrol_mode=False)
    assert done['started'] == [A]
    torrents = {t['hash']: t for t in await client.torrents()}
    assert lib.WROL_MODE_TAG not in torrents[A]['tags']
    # Paused by the user: not started.
    assert torrents[B]['state'] == 'stoppedUP'


async def test_finished_torrent_is_indexed_once(test_torrents_config, fake_qbittorrent):
    make_entity(test_torrents_config, A)
    content = lib.get_media_directory() / 'torrents' / 'planet.pmtiles'
    client = fake_qbittorrent([qbt_torrent(A, content_path=str(content))], tags=[lib.TAG])
    with mock.patch('wrolpi.files.worker.file_worker') as file_worker:
        done = await lib.reconcile(client, wrol_mode=False)
        assert done['completed'] == [A]
        file_worker.queue_refresh.assert_called_once_with([content], expand_stems=True)
        await lib.reconcile(client, wrol_mode=False)
        assert file_worker.queue_refresh.call_count == 1
    assert test_torrents_config.get(A)['complete'] is True


async def test_sync_is_skipped_without_qbittorrent(test_torrents_config):
    client = mock.Mock()
    client.version = mock.AsyncMock(side_effect=lib.QBittorrentUnavailable('down'))
    with mock.patch.object(lib, 'get_vpn_status', mock.AsyncMock(return_value={})):
        assert await lib.sync_torrents(client) is None


async def test_status(test_torrents_config, fake_qbittorrent):
    client = fake_qbittorrent([qbt_torrent(A, size=10, ratio=2.5, upspeed=5, dlspeed=0, num_leechs=1, num_seeds=3)],
                              tags=[lib.TAG])
    with mock.patch.object(lib, 'get_vpn_status', mock.AsyncMock(return_value={'state': 'connected'})):
        status = await lib.get_torrents_status(client)
    assert status['running'] is True
    assert status['connection_status'] == 'connected'
    assert status['vpn'] == {'state': 'connected'}
    assert status['torrents'][0]['save_path'] == 'torrents'
    assert status['torrents'][0]['ratio'] == 2.5


class TestPrepare:

    def test_writes_webui_and_interface_keeping_the_rest(self, tmp_path):
        path = tmp_path / 'qBittorrent' / 'config' / 'qBittorrent.conf'
        path.parent.mkdir(parents=True)
        path.write_text('[Preferences]\nWebUI\\Port=8080\nDownloads\\SavePath=/media/wrolpi/x/\n'
                        '[Network]\nCookies=@Invalid()\n')
        qbittorrent_prepare.prepare(tmp_path, '10.211.0.2', ['10.211.0.1/32'])
        config = configparser.RawConfigParser(strict=False)
        config.optionxform = str
        config.read(path)
        preferences = config['Preferences']
        assert preferences['WebUI\\Address'] == '10.211.0.2'
        assert preferences['WebUI\\Port'] == '8091'
        assert preferences['WebUI\\AuthSubnetWhitelist'] == '10.211.0.1/32'
        assert preferences['WebUI\\AuthSubnetWhitelistEnabled'] == 'true'
        assert config['BitTorrent']['Session\\Interface'] == 'vpn0'
        assert config['AutoRun']['enabled'] == 'false'
        assert config['AutoRun']['OnTorrentAdded\\Enabled'] == 'false'
        # qBittorrent's own settings are kept, case and all.
        assert preferences['Downloads\\SavePath'] == '/media/wrolpi/x/'
        assert config['Network']['Cookies'] == '@Invalid()'
        assert 'WebUI\\Port=8091' in path.read_text()

    def test_resume_files_over_100_mib_are_read(self, tmp_path):
        """qBittorrent reads a torrent's resume file at startup only when it is within its .torrent size limit
        (100 MiB unless set); a hybrid torrent of large files has a larger one."""
        path = tmp_path / 'qBittorrent' / 'config' / 'qBittorrent.conf'
        path.parent.mkdir(parents=True)
        path.write_text('[BitTorrent]\nTorrentFileSizeLimit=104857600\n')
        qbittorrent_prepare.prepare(tmp_path, '10.211.0.2', ['10.211.0.1/32'])
        config = configparser.RawConfigParser(strict=False)
        config.optionxform = str
        config.read(path)
        assert int(config['BitTorrent']['TorrentFileSizeLimit']) == 512 * 1024 * 1024

    def test_uplink(self):
        outputs = {
            ('ip', '-j', '-4', 'route', 'show', 'default'):
                json.dumps([{'dev': 'vpn-uplink', 'gateway': '10.211.0.1'}]).encode(),
            ('ip', '-j', '-4', 'addr', 'show', 'dev', 'vpn-uplink'):
                json.dumps([{'addr_info': [{'local': '10.211.0.2', 'prefixlen': 30, 'scope': 'global'}]}]).encode(),
        }
        with mock.patch.object(qbittorrent_prepare.subprocess, 'check_output', lambda cmd: outputs[tuple(cmd)]):
            assert qbittorrent_prepare.find_uplink() == ('10.211.0.2', '10.211.0.0/30')

    def test_standalone(self):
        source = (REPOSITORY / 'modules/torrents/qbittorrent_prepare.py').read_text()
        imports = {line.split()[1].split('.')[0] for line in source.splitlines() if line.startswith(('import ', 'from '))}
        assert imports <= set(__import__('sys').stdlib_module_names)


class TestInstalled:

    def test_uplink_given_runs_no_ip(self, tmp_path):
        """The Pi unit's seccomp filter forbids capset, which `ip` calls to drop its capabilities (it is killed with
        SIGSYS); so the unit gives the uplink rather than having it looked up."""
        with mock.patch.object(qbittorrent_prepare.subprocess, 'check_output',
                               side_effect=AssertionError('ran ip')):
            qbittorrent_prepare.main(['--profile', str(tmp_path), '--uplink', '10.211.0.2/30'])
        config = configparser.RawConfigParser()
        config.optionxform = str
        config.read(tmp_path / 'qBittorrent/config/qBittorrent.conf')
        assert config['Preferences']['WebUI\\Address'] == '10.211.0.2'
        assert config['Preferences']['WebUI\\AuthSubnetWhitelist'] == '10.211.0.0/30'

    def test_unit_gives_the_namespace_address(self):
        unit = (REPOSITORY / 'etc/raspberrypios/wrolpi-torrent.service').read_text()
        script = (REPOSITORY / 'etc/raspberrypios/wrolpi-vpn-netns.sh').read_text()
        assert 'NAMESPACE_ADDRESS=10.211.0.2\n' in script and 'NETWORK=10.211.0.0/30\n' in script
        assert '--uplink 10.211.0.2/30' in unit

    def test_unit(self):
        unit = (REPOSITORY / 'etc/raspberrypios/wrolpi-torrent.service').read_text()
        assert 'NetworkNamespacePath=/run/netns/wrolpi-vpn' in unit
        assert 'BindsTo=wrolpi-vpn.service' in unit
        # systemd does not bind the namespace's resolv.conf the way `ip netns exec` does.
        assert 'BindReadOnlyPaths=/etc/netns/wrolpi-vpn/resolv.conf:/etc/resolv.conf' in unit
        assert '--allow 10.211.0.1/32' in unit
        assert 'ProtectSystem=strict' in unit and 'ReadWritePaths=/media/wrolpi' in unit
        # Never WROLPi's config; qBittorrent's own state is outside the library.
        assert 'ReadOnlyPaths=/media/wrolpi/config' in unit
        assert '--profile=/var/lib/wrolpi-torrent' in unit and 'StateDirectory=wrolpi-torrent' in unit
        assert 'User=wrolpi' in unit
        for hardening in ('CapabilityBoundingSet=\n', 'PrivateDevices=yes', 'SystemCallFilter=@system-service',
                          'RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX AF_NETLINK', 'RestrictNamespaces=yes'):
            assert hardening in unit, hardening
        for script in ('repair.sh', 'pi-gen/stage2/04-wrolpi/03-run-chroot.sh',
                       'debian-live-config/config/includes.chroot/usr/local/sbin/wrolpi-bootstrap.sh',
                       'etc/raspberrypios/wrolpi.target'):
            assert 'wrolpi-torrent.service' in (REPOSITORY / script).read_text(), script
        for packages in ('pi-gen/stage2/04-wrolpi/01-packages-nr',
                         'debian-live-config/config/package-lists/wrolpi.list.chroot'):
            assert 'qbittorrent-nox' in (REPOSITORY / packages).read_text().splitlines()

    def test_upgrades_keep_qbittorrent_patched(self):
        upgrade = (REPOSITORY / 'scripts/upgrade.sh').read_text()
        assert '--only-upgrade' in upgrade and "'libtorrent-rasterbar*'" in upgrade
        assert 'docker compose build --pull --no-cache vpn' in (REPOSITORY / 'UPGRADE.md').read_text()

    @staticmethod
    def run_upgrade_blocks(tmp_path, installed: bool, online: bool = False) -> subprocess.CompletedProcess:
        """Run upgrade.sh's torrent install and patch blocks under set -e, offline (apt-get update fails) unless
        `online`."""
        upgrade = (REPOSITORY / 'scripts/upgrade.sh').read_text()
        start = upgrade.index('# Install torrents (qBittorrent)')
        patch = upgrade.index('if command -v qbittorrent-nox')
        block = upgrade[start:upgrade.index('\nfi\n', patch) + 4]
        bin_ = tmp_path / 'bin'
        bin_.mkdir()
        update = 'exit 0' if online else '[ "$1" != update ]'
        stubs = [('dpkg-query', 'exit 0'), ('apt-get', f'echo "$@" >> {tmp_path}/apt; {update}')]
        if installed:
            stubs += [(name, 'exit 0') for name in ('nft', 'openvpn', 'wg', 'qbittorrent-nox')]
        for name, body in stubs:
            (bin_ / name).write_text(f'#!/bin/sh\n{body}\n')
            (bin_ / name).chmod(0o755)
        script = tmp_path / 'block.sh'
        script.write_text(f'set -e\n{block}\necho reached repair\n')
        # Only the stubs and a shell: the machine running the tests may have the real tools.
        (bin_ / 'echo').symlink_to('/bin/echo')
        return subprocess.run(['/bin/bash', str(script)], capture_output=True, text=True, env={'PATH': str(bin_)})

    @pytest.mark.parametrize('installed', [True, False], ids=['patch', 'install'])
    def test_offline_upgrade_continues(self, tmp_path, installed):
        """WROLPi is often offline: a failed apt-get update must not end upgrade.sh (set -e) before repair.sh, whether
        the torrent tools are installed (patch them) or not yet (install them)."""
        result = self.run_upgrade_blocks(tmp_path, installed)
        assert result.returncode == 0, result.stderr
        assert 'reached repair' in result.stdout
        # Nothing is installed or upgraded from stale lists.
        assert 'install' not in (tmp_path / 'apt').read_text()

    def test_install_skips_recommended_packages(self, tmp_path):
        """Recommends pulled in pcscd, opensc, easy-rsa and an enabled openvpn.service, none of which WROLPi uses."""
        result = self.run_upgrade_blocks(tmp_path, installed=False, online=True)
        assert result.returncode == 0, result.stderr
        installs = [line for line in (tmp_path / 'apt').read_text().splitlines()
                    if line.startswith('install') and '--only-upgrade' not in line]
        assert installs and all('--no-install-recommends' in line for line in installs), installs

    def test_docker(self):
        """qBittorrent shares the tunnel's container: a container joined to another's network keeps the old, dead
        one when that container is recreated, so torrents would silently stop."""
        compose = yaml.safe_load((REPOSITORY / 'docker-compose.yml').read_text())
        assert 'torrent' not in compose['services']
        vpn = compose['services']['vpn']
        assert './test/config:/media/wrolpi/config:ro' in vpn['volumes']
        assert 'torrent-profile:/profile' in vpn['volumes']
        assert vpn['cap_drop'] == ['ALL'] and set(vpn['cap_add']) == {'NET_ADMIN', 'SETUID', 'SETGID', 'SETPCAP', 'KILL'}
        assert 'no-new-privileges:true' in vpn['security_opt']
        assert '8091:8091' in compose['services']['web']['ports']
        dockerfile = (REPOSITORY / 'docker/vpn/Dockerfile').read_text()
        assert 'qbittorrent-nox' in dockerfile and 'qbittorrent_prepare.py' in dockerfile
        entrypoint = (REPOSITORY / 'docker/vpn/entrypoint.sh').read_text()
        # qBittorrent starts only after the kill switch, unprivileged, and the container stops if either stops.
        assert entrypoint.index('while [ ! -f "${STATUS}" ]') < entrypoint.index('setpriv')
        assert '--bounding-set=-all' in entrypoint and '--no-new-privs' in entrypoint

    @pytest.mark.parametrize('caddyfile,upstream', [('etc/raspberrypios/Caddyfile', '10.211.0.2:8091'),
                                                    ('docker/web/Caddyfile', 'vpn:8091')])
    def test_caddy_serves_the_webui_but_not_its_settings(self, caddyfile, upstream):
        text = (REPOSITORY / caddyfile).read_text()
        block = text[text.index(':8091 {'):]
        block = block[:block.index('\n}\n')]
        assert f'reverse_proxy {upstream}' in block
        for refused in ('/api/v2/app/shutdown', '/api/v2/search/*'):
            assert refused in block, refused
        assert 'handle @qbittorrent_refused {\n\t\trespond "Refused by WROLPi" 403' in block
        # Its settings go to WROLPi, which passes on only those the WebUI may change.
        settings = block[block.index('handle /api/v2/app/setPreferences {'):]
        settings = settings[:settings.index('\n\t}')]
        assert 'rewrite * /api/torrents/webui/preferences' in settings
        assert ('reverse_proxy api:8081' if upstream == 'vpn:8091' else 'reverse_proxy 0.0.0.0:8081') in settings
        assert 'tls ' in block
