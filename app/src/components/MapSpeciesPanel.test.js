import React from 'react';
import {act, screen, waitFor} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {renderWithProviders as render} from '../test-utils';
import MapSpeciesPanel, {
    HIGH_ZOOM, RANGE_LAYERS, RANGE_SOURCES, rangeBounds, rangeLayers, WikipediaLink,
} from './MapSpeciesPanel';

jest.mock('../api', () => ({
    ...jest.requireActual('../api'),
    searchSpecies: jest.fn(),
    getSpecies: jest.fn(),
    getSpeciesRange: jest.fn(),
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
const dots = (n) => ({type: 'FeatureCollection', features: Array.from({length: n}, (_, i) => ({
    type: 'Feature', properties: {}, geometry: {type: 'Point', coordinates: [-111 + i * 0.1, 40]},
}))});

// The parts of a MapLibre map the panel uses: sources and layers are kept, so drawing can be checked.
function fakeMap() {
    const handlers = {};
    const sources = {}, layers = {};
    return {
        sources, layers, handlers,
        getCenter: () => ({lat: 44.06, lng: -121.31, wrap: () => ({lng: -121.31})}),
        on: jest.fn((event, fn) => {
            (handlers[event] = handlers[event] || []).push(fn);
        }),
        off: jest.fn((event, fn) => {
            handlers[event] = (handlers[event] || []).filter((i) => i !== fn);
        }),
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
        fire: (event) => (handlers[event] || []).forEach((fn) => fn()),
    };
}

beforeEach(() => {
    jest.clearAllMocks();
    api.searchSpecies.mockResolvedValue({species: [ASPEN, DEER], packs: 1, groups: GROUPS});
    api.getSpecies.mockResolvedValue({...ASPEN, wikipedia: {zim_id: 3, path: 'Populus_tremuloides',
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

describe('rangeBounds', () => {
    const at = (points) => points.map(([lon, lat]) => ({geometry: {coordinates: [lon, lat]}}));

    test('a few dots: all of them', () => {
        expect(rangeBounds(at([[-120, 37], [-118, 36], [-119, 38]]))).toEqual([[-120, 36], [-118, 38]]);
    });

    test('many dots: without the outliers on each side', () => {
        // 98 dots in the Sierra Nevada, one planted far north and one far south.
        const sierra = Array.from({length: 98}, (_, i) => [-120 + i * 0.02, 36 + i * 0.02]);
        const bounds = rangeBounds(at([...sierra, [-122.3, 47.6], [-118.2, 34.0]]));
        expect(bounds[0][1]).toBeGreaterThan(34.0);
        expect(bounds[1][1]).toBeLessThan(47.6);
        expect(bounds[0][0]).toBeGreaterThan(-122.3);
    });

    test('no dots: none', () => {
        expect(rangeBounds([])).toBeNull();
        expect(rangeBounds(undefined)).toBeNull();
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
        expect(Object.keys(map.layers).sort()).toEqual([RANGE_LAYERS.high, RANGE_LAYERS.low].sort());
        expect(map.sources[RANGE_SOURCES.low].data.features).toHaveLength(3);
        expect(map.sources[RANGE_SOURCES.high].data.features).toHaveLength(5);

        // A new style drops the map's layers; the range comes back.
        Object.keys(map.layers).forEach((id) => delete map.layers[id]);
        Object.keys(map.sources).forEach((id) => delete map.sources[id]);
        act(() => map.fire('style.load'));
        expect(Object.keys(map.layers)).toHaveLength(2);

        await userEvent.click(screen.getByRole('button', {name: 'Zoom to range'}));
        // The bounds of the dots drawn.
        expect(map.fitBounds).toHaveBeenCalledWith([[-111, 40], [-110.8, 40]], expect.objectContaining({maxZoom: 12}));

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
