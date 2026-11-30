import React from 'react';
import {act, screen, waitFor, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {renderWithProviders as render} from '../test-utils';
import MapSpeciesPanel, {
    HIGH_ZOOM, MonthsBar, MonthsSeen, RANGE_LAYERS, RANGE_SOURCES, rangeBounds, rangeClusters, rangeGeoJSON,
    rangeLayers, regionNames,
    SPECIES_LAYER_PREFIX,
    SpeciesHerePopup, WikipediaLink,
} from './MapSpeciesPanel';
import {exportStyle} from './mapExport';

// The popups opened: their content, where they are, and whether they were closed.
const popups = [];
jest.mock('maplibre-gl', () => ({
    __esModule: true,
    default: {
        Popup: class {
            constructor() {
                this.removed = false;
                popups.push(this);
            }

            setLngLat(lngLat) {
                this.lngLat = lngLat;
                return this;
            }

            setDOMContent(node) {
                this.node = node;
                return this;
            }

            addTo() {
                return this;
            }

            on() {
                return this;
            }

            remove() {
                this.removed = true;
            }
        },
    },
}));

jest.mock('../api', () => ({
    ...jest.requireActual('../api'),
    searchSpecies: jest.fn(),
    getSpecies: jest.fn(),
    getSpeciesRange: jest.fn(),
    getSpeciesHere: jest.fn(),
}));

const api = require('../api');

const GROUPS = [{code: 0, name: 'Other'}, {code: 1, name: 'Plants'}, {code: 3, name: 'Mammals'}];
const ASPEN = {
    taxon_id: 54840, name: 'Populus tremuloides', common_name: 'quaking aspen', wiki_title: 'Populus_tremuloides',
    group: 'Plants', group_code: 1, obs_count: 22310, near_count: 585, bbox: [-124.9, 25.9, -104.0, 49.4],
    regions: ['us-west'],
};
const DEER = {...ASPEN, taxon_id: 42220, name: 'Odocoileus hemionus', common_name: 'Mule Deer', group: 'Mammals',
    group_code: 3, near_count: 0};
// A range of `n` neighboring cells of the 0.1° grid, as the API sends it: the first cell, then 1 apart.  The first is
// the cell whose south-west corner is 40°N 111°W.
const FIRST_CELL = 1300 * 3600 + 690;
const dots = (n) => ({grid: 0.1, count: n, deltas: n ? [FIRST_CELL, ...Array(n - 1).fill(1)] : []});

// The parts of a MapLibre map the panel uses: sources and layers are kept, so drawing can be checked.
function fakeMap() {
    const handlers = {};
    const sources = {}, layers = {};
    return {
        sources, layers, handlers,
        getCenter: () => ({lat: 44.06, lng: -121.31, wrap: () => ({lng: -121.31})}),
        // A handler of one layer's events is kept as "event:layer".
        on: jest.fn((event, layer, fn) => {
            const key = fn ? `${event}:${layer}` : event;
            (handlers[key] = handlers[key] || []).push(fn || layer);
        }),
        off: jest.fn((event, layer, fn) => {
            const key = fn ? `${event}:${layer}` : event;
            handlers[key] = (handlers[key] || []).filter((i) => i !== (fn || layer));
        }),
        getCanvas: () => ({style: {}}),
        addSource: jest.fn((id, source) => {
            sources[id] = source;
        }),
        addLayer: jest.fn((layer) => {
            layers[layer.id] = layer;
        }),
        getSource: (id) => sources[id],
        getLayer: (id) => layers[id],
        removeSource: jest.fn((id) => delete sources[id]),
        removeLayer: jest.fn((id) => delete layers[id]),
        fitBounds: jest.fn(),
        fire: (event, arg) => (handlers[event] || []).forEach((fn) => fn(arg)),
    };
}

const HERE = {
    bbox: [-121.4, 44.0, -121.3, 44.1], species_count: 12,
    species: [
        {...DEER, here_count: 40, here_months: [6, 7, 8]},
        {...ASPEN, here_count: 25, here_months: [5, 9, 10]},
    ],
};

beforeEach(() => {
    jest.clearAllMocks();
    popups.length = 0;
    api.getSpeciesHere.mockResolvedValue(HERE);
    api.searchSpecies.mockResolvedValue({species: [ASPEN, DEER], packs: 1, groups: GROUPS});
    api.getSpecies.mockResolvedValue({...ASPEN, other_names: 'trembling aspen; popple', wikipedia: {zim_id: 3, path: 'Populus_tremuloides',
            title: 'Populus tremuloides', url: '/api/zim/3/entry/Populus_tremuloides'}});
    api.getSpeciesRange.mockImplementation(async (id, grid) => dots(grid === 'low' ? 3 : 5));
});

describe('rangeLayers', () => {
    test('the low grid below HIGH_ZOOM, the high grid from it', () => {
        const [low, high] = rangeLayers(true);
        expect(low).toMatchObject({id: RANGE_LAYERS.low, source: RANGE_SOURCES.low, maxzoom: HIGH_ZOOM});
        expect(high).toMatchObject({id: RANGE_LAYERS.high, source: RANGE_SOURCES.high, minzoom: HIGH_ZOOM});
    });

    test('without precise observations, the low grid at every zoom', () => {
        const layers = rangeLayers(false);
        expect(layers).toHaveLength(1);
        expect(layers[0].maxzoom).toBeUndefined();
    });
});

test('regionNames: the planet pack is not named', () => {
    expect(regionNames(['us-west', 'us-central'])).toBe('us-west, us-central');
    expect(regionNames(['planet'])).toBe('');
    expect(regionNames(undefined)).toBe('');
});

describe('rangeGeoJSON', () => {
    test('the middle of each cell, from the differences', () => {
        const geojson = rangeGeoJSON(dots(3));
        expect(geojson.features.map((f) => f.geometry.coordinates)).toEqual(
            [[-110.95, 40.05], [-110.85, 40.05], [-110.75, 40.05]]);
    });

    test('the corners of the world', () => {
        const last = 1800 * 3600 - 1;
        expect(rangeGeoJSON({grid: 0.1, deltas: [0, last]}).features.map((f) => f.geometry.coordinates))
            .toEqual([[-179.95, -89.95], [179.95, 89.95]]);
        // The high grid has 18,000 columns.
        expect(rangeGeoJSON({grid: 0.02, deltas: [18000]}).features[0].geometry.coordinates).toEqual([-179.99, -89.97]);
    });

    test('nothing: no dots', () => {
        expect(rangeGeoJSON(undefined).features).toEqual([]);
        expect(rangeGeoJSON({grid: 0.1, deltas: []}).features).toEqual([]);
    });
});

describe('rangeBounds', () => {
    const at = (points) => points.map(([lon, lat]) => ({geometry: {coordinates: [lon, lat]}}));
    // Giant sequoia: its groves in the Sierra Nevada, and trees planted in Britain and New Zealand.
    const SIERRA = Array.from({length: 40}, (_, i) => [-120.5 + i * 0.05, 36 + i * 0.07]);
    const BRITAIN = [[-3.2, 55.9], [-1.5, 53.8], [-0.1, 51.5], [-2.6, 51.4]];
    const NEW_ZEALAND = [[175.3, -37.8], [176.2, -38.1]];
    const SEQUOIA = at([...SIERRA, ...BRITAIN, ...NEW_ZEALAND]);
    const YOSEMITE = [-119.59, 37.745];
    const LONDON = [-0.12, 51.5];

    test('one cluster: all of its dots', () => {
        expect(rangeBounds(at([[-120, 37], [-118, 36], [-119, 38]]), YOSEMITE)).toEqual([[-120, 36], [-118, 38]]);
    });

    test('the cluster nearest the middle of the map', () => {
        const [[west, south], [east, north]] = rangeBounds(SEQUOIA, YOSEMITE);
        expect([west, south]).toEqual([-120.5, 36]);
        expect(east).toBeCloseTo(-120.5 + 39 * 0.05);
        expect(north).toBeCloseTo(36 + 39 * 0.07);
        // From London, the trees planted in Britain, though there are far fewer of them.
        expect(rangeBounds(SEQUOIA, LONDON)).toEqual([[-3.2, 51.4], [-0.1, 55.9]]);
        // From Auckland, New Zealand's.
        expect(rangeBounds(SEQUOIA, [174.76, -36.85])).toEqual([[175.3, -38.1], [176.2, -37.8]]);
    });

    test('dots in touching 2° squares are one cluster; a wider gap is two', () => {
        // A chain of dots 1.5° apart across 9°: one cluster.
        const chain = Array.from({length: 7}, (_, i) => [-110 + i * 1.5, 40]);
        expect(rangeClusters(chain)).toHaveLength(1);
        // Two dots 5° apart: two clusters.
        expect(rangeClusters([[-110, 40], [-105, 40]])).toHaveLength(2);
    });

    test('across the antimeridian: one cluster, the short way, with its east past 180', () => {
        const fiji = [[178.5, -18], [179.5, -17], [-179.5, -16], [-178.5, -17]];
        expect(rangeClusters(fiji)).toHaveLength(1);
        expect(rangeBounds(at(fiji), [178, -17])).toEqual([[178.5, -18], [181.5, -16]]);
    });

    test('no dots: none', () => {
        expect(rangeBounds([], YOSEMITE)).toBeNull();
        expect(rangeBounds(undefined, YOSEMITE)).toBeNull();
    });
});

describe('months', () => {
    test('a bar per month, or nothing without any', () => {
        const {rerender} = render(<MonthsBar counts={[0, 0, 3, 10, 0, 0, 0, 0, 0, 0, 1, 0]}/>);
        expect(screen.getByRole('img', {name: 'Seen by month'})).toBeInTheDocument();
        expect(screen.getByTitle('April: 10')).toBeInTheDocument();
        rerender(<MonthsBar counts={Array(12).fill(0)}/>);
        expect(screen.queryByRole('img', {name: 'Seen by month'})).not.toBeInTheDocument();
    });

    test('the months seen, named', () => {
        render(<MonthsSeen months={[5, 10]}/>);
        expect(screen.getByLabelText('Seen in May, October')).toBeInTheDocument();
    });
});

describe('SpeciesHerePopup', () => {
    test('the species clicked, even when it is not among the most seen there', () => {
        const here = {...HERE, species: [HERE.species[0]], taxon: {...ASPEN, here_count: 2, here_months: [6]}};
        render(<SpeciesHerePopup species={ASPEN} here={here} onSelect={jest.fn()}/>);
        expect(screen.getByText('Seen 2 times in this square (about 11 km).')).toBeInTheDocument();
        expect(screen.getByLabelText('Seen in June')).toBeInTheDocument();
    });

    test("the species' count in the square, and the others seen there", async () => {
        const onSelect = jest.fn();
        render(<SpeciesHerePopup species={ASPEN} here={HERE} onSelect={onSelect}/>);
        expect(screen.getByText('Seen 25 times in this square (about 11 km).')).toBeInTheDocument();
        expect(screen.getByLabelText('Seen in May, September, October')).toBeInTheDocument();
        expect(screen.getByText('and 10 more species')).toBeInTheDocument();
        await userEvent.click(screen.getByRole('button', {name: /Mule Deer/}));
        expect(onSelect).toHaveBeenCalledWith(expect.objectContaining({taxon_id: DEER.taxon_id}));
    });
});

describe('WikipediaLink', () => {
    test('an article opens in a new tab', () => {
        render(<WikipediaLink name='Populus tremuloides'
                              wikipedia={{zim_id: 3, url: '/api/zim/3/entry/Populus_tremuloides'}}/>);
        const link = screen.getByRole('link', {name: 'Read in Wikipedia'});
        expect(link).toHaveAttribute('href', '/api/zim/3/entry/Populus_tremuloides');
        expect(link).toHaveAttribute('target', '_blank');
    });

    test('no article: a search for the name', () => {
        render(<WikipediaLink name='Populus tremuloides'
                              wikipedia={{zim_id: null, url: '/search?q=Populus%20tremuloides'}}/>);
        expect(screen.getByRole('link', {name: 'Search for Populus tremuloides'}))
            .toHaveAttribute('href', '/search?q=Populus%20tremuloides');
    });

    test('no Wikipedia: where to download it', () => {
        render(<WikipediaLink name='Populus tremuloides' wikipedia={null}/>);
        expect(screen.getByRole('link', {name: 'Download Wikipedia'})).toHaveAttribute('href', '/zim/manage');
    });
});

describe('MapSpeciesPanel', () => {
    test('lists the species near the middle of the map', async () => {
        render(<MapSpeciesPanel map={fakeMap()}/>);
        expect(await screen.findByText('quaking aspen')).toBeInTheDocument();
        expect(screen.getByText('585 nearby')).toBeInTheDocument();
        expect(screen.getByText('Not nearby')).toBeInTheDocument();
        expect(api.searchSpecies).toHaveBeenCalledWith(
            {q: '', group: null, radius_km: 30, lat: '44.0600', lon: '-121.3100'});
    });

    test('nothing downloaded: says where to subscribe', async () => {
        api.searchSpecies.mockResolvedValue({species: [], packs: 0, groups: GROUPS});
        render(<MapSpeciesPanel map={fakeMap()}/>);
        expect(await screen.findByText(/No species have been downloaded/)).toBeInTheDocument();
        expect(screen.getByRole('link', {name: 'Manage'})).toHaveAttribute('href', '/map/manage');
    });

    test('searching by name asks again', async () => {
        render(<MapSpeciesPanel map={fakeMap()}/>);
        await screen.findByText('quaking aspen');
        await userEvent.type(screen.getByLabelText('Search species'), 'aspen');
        await waitFor(() => expect(api.searchSpecies).toHaveBeenLastCalledWith(
            expect.objectContaining({q: 'aspen'})));
    });

    test('the list follows the map', async () => {
        const map = fakeMap();
        render(<MapSpeciesPanel map={map}/>);
        await screen.findByText('quaking aspen');
        const calls = api.searchSpecies.mock.calls.length;
        act(() => map.fire('moveend'));
        await waitFor(() => expect(api.searchSpecies.mock.calls.length).toBe(calls + 1));
    });

    test('a species: its range is drawn, put back after a style change, and erased on Back', async () => {
        const map = fakeMap();
        render(<MapSpeciesPanel map={map}/>);
        await userEvent.click(await screen.findByRole('button', {name: 'quaking aspen'}));

        expect(await screen.findByText(/3 places on the map/)).toBeInTheDocument();
        expect(screen.getByRole('link', {name: 'Read in Wikipedia'})).toBeInTheDocument();
        expect(screen.getByText('Also called trembling aspen, popple.')).toBeInTheDocument();
        expect(Object.keys(map.layers).sort()).toEqual([RANGE_LAYERS.high, RANGE_LAYERS.low].sort());
        expect(map.sources[RANGE_SOURCES.low].data.features).toHaveLength(3);
        expect(map.sources[RANGE_SOURCES.high].data.features).toHaveLength(5);

        // A new style drops the map's layers; the range comes back.
        Object.keys(map.layers).forEach((id) => delete map.layers[id]);
        Object.keys(map.sources).forEach((id) => delete map.sources[id]);
        act(() => map.fire('style.load'));
        expect(Object.keys(map.layers)).toHaveLength(2);

        await userEvent.click(screen.getByRole('button', {name: 'Zoom to range'}));
        // The bounds of the dots drawn: the middles of the first and last cells.
        expect(map.fitBounds).toHaveBeenCalledWith([[-110.95, 40.05], [-110.75, 40.05]],
            expect.objectContaining({maxZoom: 12}));

        await userEvent.click(screen.getByRole('button', {name: 'Back'}));
        expect(Object.keys(map.layers)).toHaveLength(0);
        expect(Object.keys(map.sources)).toHaveLength(0);
        expect(await screen.findByText('Mule Deer')).toBeInTheDocument();
    });

    test('closing the panel erases the range', async () => {
        const map = fakeMap();
        const {unmount} = render(<MapSpeciesPanel map={map}/>);
        await userEvent.click(await screen.findByRole('button', {name: 'quaking aspen'}));
        await screen.findByText(/3 places on the map/);
        unmount();
        expect(Object.keys(map.layers)).toHaveLength(0);
    });
});

describe('when requests fail', () => {
    test('a failed search keeps the last list and says so', async () => {
        const map = fakeMap();
        render(<MapSpeciesPanel map={map}/>);
        await screen.findByText('quaking aspen');
        api.searchSpecies.mockResolvedValue(undefined);
        act(() => map.fire('moveend'));
        expect(await screen.findByRole('alert')).toHaveTextContent('Could not search the species. This is the last list');
        expect(screen.getByText('quaking aspen')).toBeInTheDocument();
        expect(screen.queryByText(/No species have been seen here/)).not.toBeInTheDocument();
    });

    test('a failed first search can be tried again', async () => {
        api.searchSpecies.mockResolvedValue(undefined);
        render(<MapSpeciesPanel map={fakeMap()}/>);
        expect(await screen.findByRole('alert')).toHaveTextContent('Could not search the species.');
        expect(screen.queryByText('Searching…')).not.toBeInTheDocument();
        api.searchSpecies.mockResolvedValue({species: [ASPEN], packs: 1, groups: GROUPS});
        await userEvent.type(screen.getByLabelText('Search species'), 'a');
        expect(await screen.findByText('quaking aspen')).toBeInTheDocument();
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    });

    test('failed details: no Wikipedia suggestion, and the range is still drawn', async () => {
        api.getSpecies.mockResolvedValue(undefined);
        const map = fakeMap();
        render(<MapSpeciesPanel map={map}/>);
        await userEvent.click(await screen.findByRole('button', {name: 'quaking aspen'}));
        expect(await screen.findByText(/3 places on the map/)).toBeInTheDocument();
        expect(screen.queryByText('Download Wikipedia')).not.toBeInTheDocument();
        expect(Object.keys(map.layers)).toHaveLength(2);
    });

    test('Zoom to range waits for the dots', async () => {
        // Both grids are asked for; neither answers until the test says.
        const answers = [];
        api.getSpeciesRange.mockImplementation(() => new Promise((resolve) => answers.push(resolve)));
        render(<MapSpeciesPanel map={fakeMap()}/>);
        await userEvent.click(await screen.findByRole('button', {name: 'quaking aspen'}));
        expect(screen.getByRole('button', {name: 'Zoom to range'})).toBeDisabled();
        await act(async () => answers.forEach((resolve) => resolve(dots(3))));
        await waitFor(() => expect(screen.getByRole('button', {name: 'Zoom to range'})).toBeEnabled());
    });
});

describe('clicking a dot', () => {
    test("opens a popup of what was seen in its square; choosing one shows that species", async () => {
        const map = fakeMap();
        render(<MapSpeciesPanel map={map}/>);
        await userEvent.click(await screen.findByRole('button', {name: 'quaking aspen'}));
        await screen.findByText(/3 places on the map/);

        const dot = {features: [{geometry: {coordinates: [-121.35, 44.05]}}]};
        await act(async () => map.fire(`click:${RANGE_LAYERS.low}`, dot));
        expect(api.getSpeciesHere).toHaveBeenCalledWith(44.05, -121.35, 9, ASPEN.taxon_id);
        expect(popups).toHaveLength(1);
        expect(popups[0].lngLat).toEqual([-121.35, 44.05]);
        const popup = within(popups[0].node);
        // The stand-in Popup never puts its content in the page, so it is read where it was rendered.
        await waitFor(() => expect(popups[0].node.textContent).toContain('Seen 25 times in this square (about 11 km).'));

        // Choosing the deer closes the popup and shows the deer.
        await act(async () => popup.getByRole('button', {name: /Mule Deer/}).click());
        expect(popups[0].removed).toBe(true);
        await waitFor(() => expect(api.getSpecies).toHaveBeenLastCalledWith(DEER.taxon_id));
    });

    test('Back closes the popup and stops listening', async () => {
        const map = fakeMap();
        render(<MapSpeciesPanel map={map}/>);
        await userEvent.click(await screen.findByRole('button', {name: 'quaking aspen'}));
        await screen.findByText(/3 places on the map/);
        await act(async () => map.fire(`click:${RANGE_LAYERS.high}`, {features: [{geometry: {coordinates: [-121.3, 44]}}]}));
        await userEvent.click(screen.getByRole('button', {name: 'Back'}));
        expect(popups[0].removed).toBe(true);
        expect(map.handlers[`click:${RANGE_LAYERS.low}`]).toHaveLength(0);
    });
});

test('an exported map leaves out the range', () => {
    const style = {
        version: 8, sources: {basemap: {type: 'vector'}, [RANGE_SOURCES.low]: {type: 'geojson', data: rangeGeoJSON(dots(1))}},
        layers: [{id: 'water', type: 'fill', source: 'basemap'}, ...rangeLayers(false)],
    };
    const exported = exportStyle(style, [SPECIES_LAYER_PREFIX]);
    expect(exported.layers.map((layer) => layer.id)).toEqual(['water']);
    expect(Object.keys(exported.sources)).toEqual(['basemap']);
});
