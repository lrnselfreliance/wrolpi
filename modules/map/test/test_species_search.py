"""Reading the species packs: search by name and place, details, range dots, and the Wikipedia article."""
from http import HTTPStatus

import pytest

from modules.map import species_search
from modules.map.species import HIGH_GRID, LOOKUP_GRID, LOW_GRID, cell_center, cell_id
from modules.map.species_search import cells_within, fts_query, haversine_km

BEND = (44.06, -121.31)
PRINEVILLE = (44.30, -120.83)  # ~47 km east of Bend.
CRATER_LAKE = (42.94, -122.10)  # ~140 km from Bend.
DENVER = (39.74, -104.99)  # In us-central.

ASPEN = dict(taxon_id=1, name='Populus tremuloides', common_name='quaking aspen', wiki_title='one', grp=1)
GRASS = dict(taxon_id=2, name='Briza maxima', common_name='big quakinggrass', grp=1)
DEER = dict(taxon_id=3, name='Odocoileus hemionus', common_name='mule deer', wiki_title='Mule_deer', grp=3)
# Its (made up) common name is exactly "aspen".
FLEABANE = dict(taxon_id=4, name='Erigeron speciosus', common_name='aspen', grp=1)


@pytest.fixture
def us_packs(test_directory, make_species_pack):
    make_species_pack('us-west', [
        {**ASPEN, 'points': [BEND, BEND, BEND, CRATER_LAKE]},
        {**GRASS, 'points': [PRINEVILLE] * 5},
        {**DEER, 'points': [BEND] + [CRATER_LAKE] * 10},
        {**FLEABANE, 'points': [PRINEVILLE]},
    ])
    make_species_pack('us-central', [
        {**ASPEN, 'points': [DENVER, DENVER]},
    ])


def taxa(results):
    return [i['taxon_id'] for i in results]


# --- Cells ------------------------------------------------------------------------------------------------------------


def test_cells_within():
    lat, lon = BEND
    cells = cells_within(lat, lon, 30)
    assert cell_id(lat, lon, LOOKUP_GRID) in cells
    # Every cell has some part within the radius: its center is within the radius plus half its diagonal (~7 km).
    assert all(haversine_km(lat, lon, *cell_center(i, LOOKUP_GRID)) < 30 + 8 for i in cells)
    assert cell_id(lat, lon + 0.2, LOOKUP_GRID) in cells  # ~16 km east.
    assert cell_id(lat, lon + 0.6, LOOKUP_GRID) not in cells  # ~48 km east.
    assert cell_id(*PRINEVILLE, LOOKUP_GRID) not in cells
    assert cell_id(*PRINEVILLE, LOOKUP_GRID) in cells_within(lat, lon, 60)

    # A tiny radius is still the point's own cell.
    assert cells_within(lat, lon, 0.001) == [cell_id(lat, lon, LOOKUP_GRID)]


def test_cells_within_antimeridian_and_pole():
    # Fiji: the radius crosses the antimeridian into the first column.
    cells = cells_within(-17.0, 179.99, 20)
    assert cell_id(-17.0, -179.95, LOOKUP_GRID) in cells
    assert cell_id(-17.0, 179.95, LOOKUP_GRID) in cells
    # Near the pole every column of the last rows is near.
    cells = cells_within(89.99, 0, 50)
    assert cell_id(89.95, 179.95, LOOKUP_GRID) in cells
    assert cell_id(89.95, -179.95, LOOKUP_GRID) in cells


@pytest.mark.parametrize('q,expected', [
    ('quaking asp', '"quaking"* "asp"*'),
    ("O'Brien", '"O"* "Brien"*'),
    ('"*', None),
    ('', None),
])
def test_fts_query(q, expected):
    assert fts_query(q) == expected


# --- Search -----------------------------------------------------------------------------------------------------------


def test_search_no_packs(test_directory):
    assert species_search.search_species(q='aspen') == []
    assert species_search.search_species(lat=BEND[0], lon=BEND[1]) == []


def test_search_by_name(us_packs):
    """Every word is a prefix; without a place the most observed come first.  A species in two regions is merged."""
    results = species_search.search_species(q='quak')
    assert taxa(results) == [1, 2]
    aspen, grass = results
    assert aspen['obs_count'] == 6  # 4 in us-west + 2 in us-central.
    assert aspen['regions'] == ['us-central', 'us-west']
    assert aspen['bbox'] == [CRATER_LAKE[1], DENVER[0], DENVER[1], BEND[0]]
    assert aspen['near_count'] is None
    assert aspen['group'] == 'Plants'
    assert aspen['common_name'] == 'quaking aspen'

    assert taxa(species_search.search_species(q='quaking aspen')) == [1]
    assert taxa(species_search.search_species(q='odocoileus')) == [3]
    assert taxa(species_search.search_species(q='nothing')) == []
    assert taxa(species_search.search_species(q='"*')) == []


def test_search_exact_name_first(us_packs):
    """A species named exactly what was searched comes first, however rarely it was seen."""
    assert taxa(species_search.search_species(q='aspen')) == [4, 1]
    assert taxa(species_search.search_species(q='Populus tremuloides')) == [1]


def test_search_near(us_packs):
    """Without a name: only species seen within the radius, the most seen nearby first."""
    lat, lon = BEND
    results = species_search.search_species(lat=lat, lon=lon, radius_km=30)
    assert [(i['taxon_id'], i['near_count']) for i in results] == [(1, 3), (3, 1)]
    # Near counts are only nearby observations; totals are every region's.
    assert results[1]['obs_count'] == 11

    # Prineville is within 60 km.  Equal near counts are ordered by total observations.
    results = species_search.search_species(lat=lat, lon=lon, radius_km=60)
    assert [(i['taxon_id'], i['near_count']) for i in results] == [(2, 5), (1, 3), (3, 1), (4, 1)]

    # Nothing is seen in the ocean.
    assert species_search.search_species(lat=30.0, lon=-140.0) == []


def test_search_name_and_near(us_packs):
    """With a name and a place, matching species seen nearby come first; the others are still listed."""
    lat, lon = BEND
    results = species_search.search_species(q='quak', lat=lat, lon=lon, radius_km=30)
    assert [(i['taxon_id'], i['near_count']) for i in results] == [(1, 3), (2, 0)]


def test_search_group_and_limit(us_packs):
    lat, lon = BEND
    assert taxa(species_search.search_species(lat=lat, lon=lon, radius_km=60, group=3)) == [3]
    assert taxa(species_search.search_species(lat=lat, lon=lon, radius_km=60, group=1)) == [2, 1, 4]
    assert taxa(species_search.search_species(lat=lat, lon=lon, radius_km=60, limit=2)) == [2, 1]
    # Neither a name nor a place: the most observed.
    assert taxa(species_search.search_species(limit=2)) == [3, 1]


# --- Details and range ------------------------------------------------------------------------------------------------


def test_get_species(us_packs):
    aspen = species_search.get_species(1)
    assert aspen['name'] == 'Populus tremuloides'
    assert aspen['obs_count'] == 6
    assert aspen['regions'] == ['us-central', 'us-west']
    assert species_search.get_species(999) is None


@pytest.mark.parametrize('grid,size', [('low', LOW_GRID), ('high', HIGH_GRID)])
def test_get_species_range(us_packs, grid, size):
    """A dot at the center of every cell the species was seen in, in every region, each once."""
    geojson = species_search.get_species_range(1, grid)
    assert geojson['type'] == 'FeatureCollection'
    dots = sorted(tuple(i['geometry']['coordinates']) for i in geojson['features'])
    expected = sorted(
        (round(cell_center(cell_id(*point, size), size)[1], 3), round(cell_center(cell_id(*point, size), size)[0], 3))
        for point in (BEND, CRATER_LAKE, DENVER))
    assert dots == expected
    assert species_search.get_species_range(999, grid) is None


# --- Wikipedia --------------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wikipedia_none(test_session, test_directory, zim_factory):
    """Without a Wikipedia Zim there is nowhere to read about a species."""
    zim_factory('gutenberg_en_all_2026-01.zim')
    assert await species_search.find_wikipedia_article(test_session, 'one', 'Populus tremuloides') is None


@pytest.mark.asyncio
async def test_wikipedia_article(test_session, test_directory, zim_factory):
    """The article is found in the best Wikipedia Zim; a missing article falls back to a search for the name."""
    mini = zim_factory('wikipedia_en_all_mini_2026-03.zim')
    maxi = zim_factory('wikipedia_en_all_maxi_2026-01.zim')
    old_maxi = zim_factory('wikipedia_en_all_maxi_2025-01.zim')
    zim_factory('wiktionary_en_all_maxi_2026-01.zim')
    test_session.commit()

    assert species_search.wikipedia_zims(test_session) == [maxi, old_maxi, mini]

    # The test Zim has an article at `one`.
    article = await species_search.find_wikipedia_article(test_session, 'one', 'Populus tremuloides')
    assert article == dict(zim_id=maxi.id, path='one', title='One', url=f'/api/zim/{maxi.id}/entry/one')

    search = dict(zim_id=None, path=None, title=None, url='/search?q=Populus%20tremuloides')
    assert await species_search.find_wikipedia_article(test_session, 'Populus_tremuloides',
                                                       'Populus tremuloides') == search
    assert await species_search.find_wikipedia_article(test_session, None, 'Populus tremuloides') == search


# --- API --------------------------------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_species_search_api(async_client, us_packs):
    request, response = await async_client.get('/api/map/species', params={'q': 'quak'})
    assert response.status_code == HTTPStatus.OK
    assert taxa(response.json['species']) == [1, 2]
    assert response.json['packs'] == 2
    assert {'code': 1, 'name': 'Plants'} in response.json['groups']

    params = {'lat': BEND[0], 'lon': BEND[1], 'radius_km': 60, 'group': 1, 'limit': 2}
    request, response = await async_client.get('/api/map/species', params=params)
    assert [(i['taxon_id'], i['near_count']) for i in response.json['species']] == [(2, 5), (1, 3)]


@pytest.mark.asyncio
@pytest.mark.parametrize('params', [
    {'lat': 40},
    {'lat': 100, 'lon': 0},
    {'lat': 0, 'lon': 181},
    {'lat': 'x', 'lon': 0},
    {'radius_km': 0},
    {'radius_km': 201},
    {'group': 'plants'},
    {'limit': 0},
    {'limit': 501},
])
async def test_species_search_api_invalid(async_client, test_directory, params):
    request, response = await async_client.get('/api/map/species', params=params)
    assert response.status_code == HTTPStatus.BAD_REQUEST


@pytest.mark.asyncio
async def test_species_detail_api(async_client, test_session, us_packs, zim_factory):
    request, response = await async_client.get('/api/map/species/1')
    assert response.status_code == HTTPStatus.OK
    assert response.json['common_name'] == 'quaking aspen'
    assert response.json['wikipedia'] is None

    zim = zim_factory('wikipedia_en_all_nopic_2026-01.zim')
    test_session.commit()
    request, response = await async_client.get('/api/map/species/1')
    assert response.json['wikipedia']['url'] == f'/api/zim/{zim.id}/entry/one'

    request, response = await async_client.get('/api/map/species/999')
    assert response.status_code == HTTPStatus.NOT_FOUND


@pytest.mark.asyncio
async def test_species_range_api(async_client, us_packs):
    for grid in ('low', 'high'):
        request, response = await async_client.get('/api/map/species/1/range', params={'grid': grid})
        assert response.status_code == HTTPStatus.OK
        assert len(response.json['features']) == 3

    request, response = await async_client.get('/api/map/species/1/range', params={'grid': 'medium'})
    assert response.status_code == HTTPStatus.BAD_REQUEST
    request, response = await async_client.get('/api/map/species/999/range')
    assert response.status_code == HTTPStatus.NOT_FOUND
