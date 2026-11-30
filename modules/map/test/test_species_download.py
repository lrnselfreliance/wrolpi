"""Subscribing to species packs and downloading them: lib helpers, the downloaders, and the API."""
import json
from http import HTTPStatus
from unittest import mock

import pytest
import yaml

from modules.map import lib
from modules.map.catalog import MAP_REGIONS, SPECIES_MANIFEST_URL
from modules.map.downloader import (
    ExecutedMapCatalog,
    PreparedSpeciesPack,
    species_catalog_downloader,
    species_pack_downloader,
)
from wrolpi.conftest import make_test_ctx
from wrolpi.downloader import Download, DownloadFrequency, import_downloads_config

SHA256 = 'a' * 64
CDN = 'https://cdn.example.com/maps/inat'


def make_pack(region: str, version: str, contents: bytes = b'pack'):
    path = lib.get_species_directory() / f'inat-{region}-{version}.species.db'
    path.write_bytes(contents)
    return path


def manifest(version: str = '20261123', *regions: str) -> dict:
    regions = regions or ('us-west', 'us-alaska')
    urls = {i: f'{CDN}/{version}/inat-{i}-{version}.species.db' for i in regions}
    return {'version': version, 'regions': urls, 'sha256': {url: SHA256 for url in urls.values()}}


# ---------------------------------------------------------------------------
# lib
# ---------------------------------------------------------------------------


def test_species_catalog(test_directory):
    """Every map region with a bbox has a species pack; terrain does not."""
    catalog = lib.get_species_catalog()
    regions = {i['region'] for i in catalog}
    assert regions == {i['region'] for i in MAP_REGIONS if i['bbox']} | {'planet'}
    assert 'terrain-z0-8' not in regions
    us_west, = [i for i in catalog if i['region'] == 'us-west']
    assert us_west['name'] == 'United States (West)'
    assert us_west['bbox'] == '-125.0,24.4,-104.0,49.4'
    assert us_west['size_estimate'] > 0


def test_species_directory(test_directory, test_wrolpi_config):
    """Packs are kept in `inat/` of the map directory."""
    assert lib.get_species_directory() == test_directory / 'map/inat'
    assert lib.get_species_directory().is_dir()


def test_species_files(test_directory):
    """Only pack files are listed, with their region and version."""
    make_pack('us-west', '20261123', b'12345')
    make_pack('europe-ne-central', '20261123')
    (lib.get_species_directory() / 'notes.txt').write_text('not a pack')
    (lib.get_species_directory() / 'inat-us-west.species.db').write_text('no version')

    files = lib.get_species_files()
    assert [(i['region'], i['version']) for i in files] == [('europe-ne-central', '20261123'), ('us-west', '20261123')]
    assert files[1]['size'] == 5
    assert files[1]['name'] == 'inat-us-west-20261123.species.db'


def test_delete_species_files(test_directory):
    """Deleting a region's packs deletes every version of it, and no other region with the same prefix."""
    old = make_pack('europe-ne', '20261023')
    new = make_pack('europe-ne', '20261123')
    other = make_pack('europe-ne-central', '20261123')

    assert lib.delete_species_files('europe-ne') is True
    assert not old.exists() and not new.exists()
    assert other.exists()
    assert lib.delete_species_files('europe-ne') is False
    # A region never names a path.
    assert lib.delete_species_files('../../etc') is False


@pytest.mark.asyncio
async def test_species_subscribe(async_client, test_session, test_directory):
    """Subscriptions share one recurring Download of the species manifest."""
    await lib.species_subscribe(test_session, 'us-alaska')
    await lib.species_subscribe(test_session, 'us-west')
    await lib.species_subscribe(test_session, 'us-west')  # Not duplicated.
    await lib.species_subscribe(test_session, 'planet')
    await lib.species_unsubscribe(test_session, 'planet')

    assert lib.get_species_subscriptions(test_session) == [{'region': 'us-alaska'}, {'region': 'us-west'}]
    download = lib._get_species_download(test_session)
    assert download.url == SPECIES_MANIFEST_URL
    assert download.downloader == 'species_catalog'
    assert download.frequency == DownloadFrequency.days30
    assert download.status == 'new'

    with pytest.raises(ValueError):
        await lib.species_subscribe(test_session, 'atlantis')
    # Terrain is a map region, but has no species.
    with pytest.raises(ValueError):
        await lib.species_subscribe(test_session, 'terrain-z0-8')


@pytest.mark.asyncio
async def test_species_unsubscribe(async_client, test_session, test_directory):
    """Unsubscribing keeps the downloaded pack; the last one deletes the Download."""
    pack = make_pack('us-alaska', '20261123')
    await lib.species_subscribe(test_session, 'us-alaska')
    await lib.species_subscribe(test_session, 'us-west')

    await lib.species_unsubscribe(test_session, 'us-alaska')
    assert lib.get_species_subscriptions(test_session) == [{'region': 'us-west'}]
    assert pack.is_file()

    await lib.species_unsubscribe(test_session, 'us-west')
    assert lib.get_species_subscriptions(test_session) == []
    assert lib._get_species_download(test_session) is None

    with pytest.raises(ValueError):
        await lib.species_unsubscribe(test_session, 'us-west')


@pytest.mark.asyncio
async def test_species_subscriptions_config(async_client, test_session, test_directory, test_download_manager_config,
                                            await_switches):
    """Subscriptions are saved to the downloads config, and come back when it is imported."""
    await lib.species_subscribe(test_session, 'us-west')
    await await_switches()

    with test_download_manager_config.open() as fh:
        downloads = yaml.safe_load(fh)['downloads']
    saved, = [i for i in downloads if i['url'] == SPECIES_MANIFEST_URL]
    assert saved['downloader'] == 'species_catalog'
    assert saved['settings'] == {'regions': [{'region': 'us-west'}]}

    test_session.query(Download).delete()
    test_session.commit()
    assert lib.get_species_subscriptions(test_session) == []

    await import_downloads_config()
    assert lib.get_species_subscriptions(test_session) == [{'region': 'us-west'}]


# ---------------------------------------------------------------------------
# SpeciesCatalogDownloader
# ---------------------------------------------------------------------------


def test_catalog_creates_pack_downloads(test_session, test_directory):
    """A species_pack Download is created for each subscribed region in the manifest, with its signed hash."""
    download = Download(url=SPECIES_MANIFEST_URL, downloader='species_catalog')
    executed = ExecutedMapCatalog(manifest=manifest(), subscribed_regions=[{'region': 'us-west'}, {'region': 'mars'}])

    result = species_catalog_downloader.finalize_download(test_session, download, executed)

    assert result.success is True
    child, = test_session.query(Download).filter_by(downloader='species_pack').all()
    assert child.url == f'{CDN}/20261123/inat-us-west-20261123.species.db'
    assert child.settings == {'region': 'us-west', 'version': '20261123', 'sha256': SHA256}
    assert child.status == 'new'


def test_catalog_replaces_old_version(test_session, test_directory):
    """A new version replaces the old version's Download; other regions' Downloads are left alone."""
    download = Download(url=SPECIES_MANIFEST_URL, downloader='species_catalog')
    subscribed = [{'region': 'us-west'}, {'region': 'us-alaska'}]
    species_catalog_downloader.finalize_download(
        test_session, download, ExecutedMapCatalog(manifest=manifest('20261023'), subscribed_regions=subscribed))
    test_session.commit()

    # The next month only us-west was rebuilt.
    new = manifest('20261123', 'us-west')
    new['regions']['us-alaska'] = f'{CDN}/20261023/inat-us-alaska-20261023.species.db'
    new['sha256'][new['regions']['us-alaska']] = SHA256
    species_catalog_downloader.finalize_download(
        test_session, download, ExecutedMapCatalog(manifest=new, subscribed_regions=subscribed))
    test_session.commit()

    urls = sorted(i.url for i in test_session.query(Download).filter_by(downloader='species_pack'))
    assert urls == [f'{CDN}/20261023/inat-us-alaska-20261023.species.db',
                    f'{CDN}/20261123/inat-us-west-20261123.species.db']


@pytest.mark.parametrize('bad_manifest,error', [
    ({'regions': {}, 'version': '20261123'}, 'does not contain regions'),
    ({'regions': {'us-west': 'https://x'}}, 'does not contain regions'),
    (manifest('20261123', 'mexico'), 'No subscribed species regions'),
])
def test_catalog_failures(test_session, test_directory, bad_manifest, error):
    download = Download(url=SPECIES_MANIFEST_URL, downloader='species_catalog')
    executed = ExecutedMapCatalog(manifest=bad_manifest, subscribed_regions=[{'region': 'us-west'}])
    result = species_catalog_downloader.finalize_download(test_session, download, executed)
    assert result.success is False
    assert error in result.error


@pytest.mark.asyncio
async def test_catalog_fetches_species_manifest(test_session, test_directory):
    """The species catalog fetches (and verifies) the manifest at its Download's URL."""
    download = Download(url=SPECIES_MANIFEST_URL, downloader='species_catalog', settings={'regions': []})
    prepared = species_catalog_downloader.prepare_download(test_session, download)
    with mock.patch('modules.map.lib.fetch_manifest', mock.AsyncMock(return_value=manifest())) as fetch:
        executed = await species_catalog_downloader.execute_download(prepared, make_test_ctx())
    fetch.assert_called_once_with(SPECIES_MANIFEST_URL)
    assert executed.manifest == manifest()


# ---------------------------------------------------------------------------
# SpeciesPackDownloader
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('settings', [
    {},
    {'region': 'us-west'},
    {'region': 'us-west', 'version': 'latest'},
    {'region': '../../etc', 'version': '20261123'},
    {'region': 'US West', 'version': '20261123'},
])
def test_pack_prepare_invalid(test_session, test_directory, settings):
    """A pack's region and version must make a pack name; nothing else is downloaded."""
    download = Download(url=f'{CDN}/x.species.db', downloader='species_pack', settings=settings)
    prepared = species_pack_downloader.prepare_download(test_session, download)
    assert prepared.error == 'Invalid region or version in download settings'


def test_pack_prepare_already_done(test_session, test_directory):
    make_pack('us-west', '20261123')
    download = Download(url=f'{CDN}/20261123/inat-us-west-20261123.species.db', downloader='species_pack',
                        settings={'region': 'us-west', 'version': '20261123', 'sha256': SHA256})
    prepared = species_pack_downloader.prepare_download(test_session, download)
    assert prepared.already_done is True
    assert prepared.output_path == test_directory / 'map/inat/inat-us-west-20261123.species.db'


@pytest.mark.asyncio
async def test_pack_refuses_without_signed_hash(test_session, test_directory):
    """With no hash in the manifest and no meta4, nothing is downloaded."""
    url = f'{CDN}/20261123/inat-us-west-20261123.species.db'
    download = Download(url=url, downloader='species_pack', settings={'region': 'us-west', 'version': '20261123'})
    prepared = species_pack_downloader.prepare_download(test_session, download)

    with mock.patch.object(species_pack_downloader, 'get_meta4_contents', mock.AsyncMock(return_value=None)), \
            mock.patch.object(species_pack_downloader, 'download_file') as download_file:
        executed = await species_pack_downloader.execute_download(prepared, make_test_ctx(), download)

    assert 'No signed hash' in executed.error
    download_file.assert_not_called()


@pytest.mark.asyncio
async def test_pack_download_replaces_old_version(test_session, test_directory):
    """The new pack is moved in only after aria2c checked it against the signed hash; then old versions go."""
    old = make_pack('us-west', '20261023', b'old')
    neighbor = make_pack('us-west-coast', '20261023', b'not this region')  # Hypothetical region with the prefix.
    url = f'{CDN}/20261123/inat-us-west-20261123.species.db'
    download = Download(url=url, downloader='species_pack',
                        settings={'region': 'us-west', 'version': '20261123', 'sha256': SHA256})
    prepared = species_pack_downloader.prepare_download(test_session, download)

    async def fake_download_file(download_, url_, destination, **kwargs):
        assert SHA256.encode() in kwargs['meta4_xml']
        # Not in the species directory until it is checked.
        assert destination == test_directory / 'map/.partial'
        path = destination / 'inat-us-west-20261123.species.db'
        path.write_bytes(b'new')
        return path

    with mock.patch.object(species_pack_downloader, 'download_file', fake_download_file):
        executed = await species_pack_downloader.execute_download(prepared, make_test_ctx(), download)

    assert executed.error is None
    assert (test_directory / 'map/inat/inat-us-west-20261123.species.db').read_bytes() == b'new'
    assert not old.exists()
    assert neighbor.exists()
    assert species_pack_downloader.finalize_download(test_session, download, executed).success is True


@pytest.mark.asyncio
async def test_pack_download_failure_keeps_old_version(test_session, test_directory):
    """A failed (or rejected) download leaves the region's current pack in place."""
    old = make_pack('us-west', '20261023', b'old')
    url = f'{CDN}/20261123/inat-us-west-20261123.species.db'
    download = Download(url=url, downloader='species_pack',
                        settings={'region': 'us-west', 'version': '20261123', 'sha256': SHA256})
    prepared = species_pack_downloader.prepare_download(test_session, download)

    with mock.patch.object(species_pack_downloader, 'download_file',
                           mock.AsyncMock(side_effect=RuntimeError('aria2c failed with return code 32'))):
        executed = await species_pack_downloader.execute_download(prepared, make_test_ctx(), download)

    assert 'Download failed' in executed.error
    assert old.read_bytes() == b'old'
    assert not (test_directory / 'map/inat/inat-us-west-20261123.species.db').exists()
    assert species_pack_downloader.finalize_download(test_session, download, executed).success is False


@pytest.mark.asyncio
async def test_pack_skipped(test_session, test_directory):
    prepared = PreparedSpeciesPack(region='us-west', already_done=True)
    executed = await species_pack_downloader.execute_download(prepared, make_test_ctx())
    assert executed.skipped is True


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_species_api(async_client, test_session, test_directory):
    """The species catalog can be fetched, subscribed to, and unsubscribed from; packs can be deleted."""
    request, response = await async_client.get('/api/map/species/subscribe')
    assert response.status_code == HTTPStatus.OK
    assert response.json['subscriptions'] == []
    assert response.json['files'] == []
    assert 'us-west' in [i['region'] for i in response.json['catalog']]

    request, response = await async_client.post('/api/map/species/subscribe', content=json.dumps({'region': 'us-west'}))
    assert response.status_code == HTTPStatus.CREATED
    request, response = await async_client.post('/api/map/species/subscribe', content=json.dumps({'region': 'mars'}))
    assert response.status_code == HTTPStatus.BAD_REQUEST

    make_pack('us-west', '20261123', b'12345')
    request, response = await async_client.get('/api/map/species/subscribe')
    assert response.json['subscriptions'] == [{'region': 'us-west'}]
    assert [(i['region'], i['version'], i['size']) for i in response.json['files']] == [('us-west', '20261123', 5)]

    request, response = await async_client.delete('/api/map/species/subscribe/us-west')
    assert response.status_code == HTTPStatus.NO_CONTENT
    request, response = await async_client.delete('/api/map/species/subscribe/us-west')
    assert response.status_code == HTTPStatus.NOT_FOUND

    request, response = await async_client.delete('/api/map/species/files/us-west')
    assert response.status_code == HTTPStatus.NO_CONTENT
    request, response = await async_client.delete('/api/map/species/files/us-west')
    assert response.status_code == HTTPStatus.NOT_FOUND

    request, response = await async_client.get('/api/map/species/subscribe')
    assert response.json['subscriptions'] == []
    assert response.json['files'] == []


def test_pack_already_done_removes_old_versions(test_session, test_directory):
    """A download that stopped before deleting the older versions is finished on the next run."""
    old = make_pack('us-west', '20261023', b'old')
    make_pack('us-west', '20261123', b'new')
    download = Download(url=f'{CDN}/20261123/inat-us-west-20261123.species.db', downloader='species_pack',
                        settings={'region': 'us-west', 'version': '20261123', 'sha256': SHA256})
    prepared = species_pack_downloader.prepare_download(test_session, download)
    assert prepared.already_done is True
    assert not old.exists()
