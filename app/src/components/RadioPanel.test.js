import React from 'react';
import {act, cleanup, fireEvent, screen, waitFor} from '@testing-library/react';
import {renderWithProviders} from '../test-utils';
import RadioPanel, {
    ANTENNAS, BANDS, CELLS, COVERAGE_BANDS, formatDistance, heightMeters, heightShown, linkOf,
} from './RadioPanel';
import {loadTerrainGrid} from './falloutTerrain';
import {STRONG, THEY_HEAR} from '../map-shared/radio/model.js';

// No terrain files under Jest, until a test gives a grid.
jest.mock('./falloutTerrain', () => ({loadTerrainGrid: jest.fn(async () => null)}));

// The markers made: where they are, and what hears them dragged.
const mockMarkers = [];
jest.mock('maplibre-gl', () => ({
    __esModule: true,
    default: {
        Marker: class {
            constructor(options) {
                this.options = options;
                this.handlers = {};
                this.removed = false;
                mockMarkers.push(this);
            }

            setLngLat(lngLat) {
                this.lngLat = lngLat;
                return this;
            }

            getLngLat() {
                return {lng: this.lngLat[0], lat: this.lngLat[1]};
            }

            addTo() {
                return this;
            }

            on(name, handler) {
                this.handlers[name] = handler;
                return this;
            }

            remove() {
                this.removed = true;
            }
        },
    },
}));

// A map which keeps the one image source and layer the panel draws, and what listens to it.
function fakeMap() {
    const map = {
        source: null, layer: null, handlers: {},
        getSource: () => map.source,
        addSource: (id, s) => {
            map.source = {...s, id, updateImage: (i) => Object.assign(map.source, i)};
        },
        addLayer: (layer) => {
            map.layer = layer;
        },
        getLayer: () => map.layer,
        removeLayer: () => {
            map.layer = null;
        },
        removeSource: () => {
            map.source = null;
        },
        on: (name, handler) => {
            map.handlers[name] = handler;
        },
        off: (name, handler) => {
            if (map.handlers[name] === handler) delete map.handlers[name];
        },
    };
    return map;
}

// The panel as the map viewer holds it: placing is the viewer's to keep.
function Held({map, scaleUnit = 'metric', onClose}) {
    const [placing, setPlacing] = React.useState(true);
    return <RadioPanel map={map} scaleUnit={scaleUnit} placing={placing} onPlacing={setPlacing} onClose={onClose}/>;
}

const click = (map, lon, lat) => act(() => map.handlers.click({lngLat: {lng: lon, lat}}));
const drawn = (map) => waitFor(() => expect(map.source).not.toBeNull(), {timeout: 20000});

describe('what the model is given', () => {
    const typed = {mhz: 146.52, watts: 5, feedLoss: 1, height: 6, gain: 0, otherHeight: 6, otherGain: 0, otherWatts: 5,
        sensitivity: -110};

    test('heights typed in feet are meters, and are shown in either without changing', () => {
        expect(heightMeters({value: 6, imperial: true})).toBeCloseTo(1.8288, 4);
        expect(heightMeters({value: 6, imperial: false})).toBe(6);
        // Shown in the unit typed as typed, in the other to a tenth: the height itself is the same.
        for (const entry of [{value: 6, imperial: true}, {value: 2, imperial: false}, {value: 100, imperial: true}]) {
            expect(heightShown(entry, entry.imperial)).toBe(entry.value);
            expect(heightShown(entry, !entry.imperial)).not.toBe(entry.value);
        }
        expect(heightShown({value: 2, imperial: false}, true)).toBe(6.6);
        expect(heightShown({value: 100, imperial: true}, false)).toBe(30.5);
        // A number still being typed is left alone.
        expect(heightShown({value: '', imperial: true}, false)).toBe('');
        expect(heightMeters({value: '10.', imperial: true})).toBe('10.');
        expect(linkOf(typed).height).toBe(6);
    });

    test('nothing while a number is missing or cannot be', () => {
        expect(linkOf({...typed, watts: ''})).toBeNull();
        expect(linkOf({...typed, mhz: 0})).toBeNull();
        // The model is of 20 MHz to 20 GHz.
        expect(linkOf({...typed, mhz: 19})).toBeNull();
        expect(linkOf({...typed, mhz: 20001})).toBeNull();
        expect(linkOf({...typed, otherHeight: -1})).toBeNull();
    });

    test('the link is the median until a reliability is chosen', () => {
        expect(linkOf(typed).reliability).toBe(50);
        expect(linkOf({...typed, reliability: '95'}).reliability).toBe(95);
    });

    test('distances read in the map\'s unit', () => {
        expect(formatDistance(50000, false)).toBe('50 km');
        expect(formatDistance(1609.344 * 2.5, true)).toBe('2.5 mi');
    });

    test('the bands drawn are the model\'s classes, from the most', () => {
        expect(COVERAGE_BANDS[0].rate).toBe(STRONG);
        expect(COVERAGE_BANDS[COVERAGE_BANDS.length - 1].rate).toBe(THEY_HEAR);
        const rates = COVERAGE_BANDS.map((b) => b.rate);
        expect([...rates].sort((a, b) => b - a)).toEqual(rates);
        expect(BANDS.every((b) => b.mhz >= 20 && b.mhz <= 20000)).toBe(true);
    });
});

describe('the panel', () => {
    let getContext, toDataURL;
    beforeEach(() => {
        mockMarkers.length = 0;
        loadTerrainGrid.mockClear();
        loadTerrainGrid.mockImplementation(async () => null);
        // jsdom draws no canvas: an image of the right size is all the map is given.
        getContext = jest.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => ({
            createImageData: (w, h) => ({data: new Uint8ClampedArray(w * h * 4)}),
            putImageData: () => null,
        }));
        toDataURL = jest.spyOn(HTMLCanvasElement.prototype, 'toDataURL').mockImplementation(() => 'data:');
    });
    afterEach(() => {
        cleanup();
        getContext.mockRestore();
        toDataURL.mockRestore();
    });

    test('an antenna is as high as a man until the user says otherwise', () => {
        renderWithProviders(<Held map={fakeMap()}/>);
        expect(screen.getByLabelText('Your antenna height')).toHaveValue(String(ANTENNAS.handheld.meters));
        expect(screen.getByLabelText('Their antenna height')).toHaveValue('2');
        cleanup();
        renderWithProviders(<Held map={fakeMap()} scaleUnit="imperial"/>);
        expect(screen.getByLabelText('Your antenna height')).toHaveValue('6');
    });

    test('the map\'s unit changed, the heights are the same heights', async () => {
        const map = fakeMap();
        function Switching() {
            const [unit, setUnit] = React.useState('imperial');
            return <>
                <button onClick={() => setUnit((u) => (u === 'imperial' ? 'metric' : 'imperial'))}>unit</button>
                <Held map={map} scaleUnit={unit}/>
            </>;
        }
        renderWithProviders(<Switching/>);
        const height = () => screen.getByLabelText('Your antenna height').value;
        expect(height()).toBe('6');
        fireEvent.click(screen.getByText('unit'));
        expect(height()).toBe('1.8');
        expect(screen.getAllByText('Height (m)', {selector: 'label'})).toHaveLength(2);
        // And back: what was typed, not what it was rounded to on the way.
        fireEvent.click(screen.getByText('unit'));
        expect(height()).toBe('6');
        fireEvent.click(screen.getByText('unit'));
        fireEvent.click(screen.getByText('unit'));
        expect(height()).toBe('6');
        expect(screen.getByRole('textbox', {name: 'Your antenna'}).value).toBe('Handheld');
    });

    test('a run cut short by a missing number leaves no "Calculating" behind', async () => {
        // The terrain is never read: the run stays in flight.
        loadTerrainGrid.mockImplementation(() => new Promise(() => null));
        const map = fakeMap();
        renderWithProviders(<Held map={map}/>);
        await click(map, -100, 40);
        expect(await screen.findByText('Reading the terrain…', {}, {timeout: 5000})).toBeInTheDocument();
        fireEvent.change(screen.getByLabelText('Power (W)'), {target: {value: ''}});
        expect(screen.getByText(/Fill in every number to see the coverage/)).toBeInTheDocument();
        expect(screen.queryByText('Reading the terrain…')).toBeNull();
    });

    test('draws nothing until the transmitter is placed', async () => {
        const map = fakeMap();
        renderWithProviders(<Held map={map}/>);
        expect(screen.getByText('Click the map where the transmitter is.')).toBeInTheDocument();
        await act(() => new Promise((resolve) => setTimeout(resolve, 600)));
        expect(map.source).toBeNull();
        expect(loadTerrainGrid).not.toHaveBeenCalled();
    });

    test('a click places the transmitter, and its coverage is drawn around it', async () => {
        const map = fakeMap();
        renderWithProviders(<Held map={map}/>);
        await click(map, -100, 40);
        expect(mockMarkers).toHaveLength(1);
        expect(mockMarkers[0].lngLat).toEqual([-100, 40]);
        // Placed: the next click on the map is the map's own again.
        expect(map.handlers.click).toBeUndefined();
        await drawn(map);
        expect(map.source.id).toBe('radio-coverage');
        expect(map.layer.type).toBe('raster');
        // The image's corners are the radius (25 km) around the transmitter.
        const [[west, north], , [east, south]] = map.source.coordinates;
        expect((north - south) * 111.32).toBeCloseTo(50, 0);
        expect((west + east) / 2).toBeCloseTo(-100, 6);
        // The terrain was asked for finer than fallout reads it.
        expect(loadTerrainGrid.mock.calls[0][3].deepestZoom).toBeGreaterThan(9);
        // Without terrain the panel says the ground is taken as flat.
        expect(await screen.findByText(/No terrain is downloaded/)).toBeInTheDocument();
        expect(screen.getByText(/Two-way 50% of the time over/)).toBeInTheDocument();
    }, 30000);

    test('says how fine the terrain it read is', async () => {
        const nx = 201;
        const grid = {west: -100.5, south: 39.5, step: 0.005, nx, ny: nx, values: new Float32Array(nx * nx).fill(500)};
        // The file's elevations are further apart (900 m) than the grid read of them (557 m).
        loadTerrainGrid.mockImplementation(async () => ({grid, zoom: 8, coverage: 1, pixelMeters: 900}));
        const map = fakeMap();
        const {unmount} = renderWithProviders(<Held map={map}/>);
        await click(map, -100, 40);
        await drawn(map);
        expect(await screen.findByText(/a sample every 900 m/)).toBeInTheDocument();
        expect(screen.queryByText(/No terrain is downloaded/)).toBeNull();
        // The ground is asked for as it is below sea level.
        expect(loadTerrainGrid.mock.calls[0][3].belowSeaLevel).toBe(true);
        unmount();
        // A grid coarser than the file's elevations is what is said.
        loadTerrainGrid.mockImplementation(async () => ({grid, zoom: 12, coverage: 1, pixelMeters: 20}));
        const second = fakeMap();
        renderWithProviders(<Held map={second}/>);
        await click(second, -100, 40);
        await drawn(second);
        expect(await screen.findByText(/a sample every 557 m/)).toBeInTheDocument();
    }, 30000);

    test('the marker dragged moves the coverage', async () => {
        const map = fakeMap();
        renderWithProviders(<Held map={map}/>);
        await click(map, -100, 40);
        await drawn(map);
        mockMarkers[0].lngLat = [-101, 41];
        act(() => mockMarkers[0].handlers.dragend());
        await waitFor(() => expect((map.source.coordinates[0][0] + map.source.coordinates[1][0]) / 2)
            .toBeCloseTo(-101, 6), {timeout: 20000});
        expect(mockMarkers).toHaveLength(1);
    }, 40000);

    test('Move clears the coverage from the map, and Cancel puts it back', async () => {
        const map = fakeMap();
        renderWithProviders(<Held map={map}/>);
        await click(map, -100, 40);
        await drawn(map);
        const before = map.source.coordinates;
        fireEvent.click(screen.getByRole('button', {name: 'Move'}));
        expect(map.source).toBeNull();
        expect(map.layer).toBeNull();
        fireEvent.click(screen.getByRole('button', {name: 'Cancel'}));
        expect(map.source.coordinates).toEqual(before);
        // Moved, the old coverage does not come back: the new place's is drawn when it is calculated.
        fireEvent.click(screen.getByRole('button', {name: 'Move'}));
        await click(map, -90, 35);
        expect(map.source).toBeNull();
        await drawn(map);
        expect((map.source.coordinates[0][0] + map.source.coordinates[1][0]) / 2).toBeCloseTo(-90, 6);
    }, 40000);

    test('a surer link is drawn over less of the map', async () => {
        // Over rolling ground: the signal varies from place to place with how rough the ground is.
        const nx = 201;
        const grid = {west: -100.5, south: 39.5, step: 0.005, nx, ny: nx, values: new Float32Array(nx * nx)};
        for (let j = 0; j < nx; j++) for (let i = 0; i < nx; i++) grid.values[j * nx + i] = 400 + 60 * Math.sin(i / 3) * Math.cos(j / 4);
        loadTerrainGrid.mockImplementation(async () => ({grid, zoom: 8, coverage: 1}));
        const map = fakeMap();
        renderWithProviders(<Held map={map}/>);
        await click(map, -100, 40);
        expect(await screen.findByText(/Two-way 50% of the time over/, {}, {timeout: 20000})).toBeInTheDocument();
        const share = () => Number(screen.getByText(/Two-way \d+% of the time over/).textContent.match(/over (\d+)%/)[1]);
        const median = share();
        // jsdom scrolls nothing into view, which an opened dropdown asks for.
        Element.prototype.scrollIntoView = Element.prototype.scrollIntoView || (() => null);
        fireEvent.click(screen.getByRole('textbox', {name: 'Reliability'}));
        fireEvent.click(await screen.findByText('95% of the time and places'));
        expect(await screen.findByText(/Two-way 95% of the time over/, {}, {timeout: 20000})).toBeInTheDocument();
        expect(share()).toBeLessThan(median);
    }, 60000);

    test('a missing number is asked for, and nothing more is calculated', async () => {
        const map = fakeMap();
        renderWithProviders(<Held map={map}/>);
        fireEvent.change(screen.getByLabelText('Power (W)'), {target: {value: ''}});
        await click(map, -100, 40);
        expect(screen.getByText(/Fill in every number to see the coverage/)).toBeInTheDocument();
        await act(() => new Promise((resolve) => setTimeout(resolve, 600)));
        expect(map.source).toBeNull();
    });

    test('closed, its image and marker leave the map', async () => {
        const map = fakeMap();
        const {unmount} = renderWithProviders(<Held map={map}/>);
        await click(map, -100, 40);
        await drawn(map);
        unmount();
        expect(map.source).toBeNull();
        expect(map.layer).toBeNull();
        expect(mockMarkers[0].removed).toBe(true);
    }, 30000);

    test('the grid is as many cells across as the image', () => {
        expect(CELLS).toBeGreaterThanOrEqual(200);
    });
});
