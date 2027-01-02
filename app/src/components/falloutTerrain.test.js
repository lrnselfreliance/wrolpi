jest.mock('../api', () => ({getMapFiles: jest.fn()}));
jest.mock('./mapOverlays', () => ({mediaUrl: path => `/media/${path}`}));
jest.mock('pmtiles', () => ({
    __esModule: true,
    PMTiles: class {
        constructor(url) {
            this.url = url;
        }

        async getHeader() {
            return {maxZoom: this.url.includes('fine') ? 12 : 8, minLon: -180, maxLon: 180, minLat: -85, maxLat: 85};
        }

        // Every tile is the same picture (mockPixel).
        async getZxy() {
            return {data: new Uint8Array(1)};
        }
    },
}));

const FILES = {files: [
    {kind: 'terrain', path: 'map/coarse.pmtiles'},
    {kind: 'basemap', path: 'map/base.pmtiles'},
    {kind: 'terrain', path: 'map/fine.pmtiles'},
]};

describe('openTerrainFiles', () => {
    let openTerrainFiles;
    let getMapFiles;

    // The files opened are kept by the module: each test has a module which has opened none, and
    // the API that module asks.
    beforeEach(() => {
        jest.resetModules();
        ({getMapFiles} = require('../api'));
        ({openTerrainFiles} = require('./falloutTerrain'));
    });

    test('opens the terrain files, finest first', async () => {
        getMapFiles.mockResolvedValue(FILES);
        const files = await openTerrainFiles();
        expect(files.map(f => f.header.maxZoom)).toEqual([12, 8]);
    });

    test('asks for the files once, however many ask while they are being opened', async () => {
        let answer;
        getMapFiles.mockReturnValue(new Promise(resolve => {
            answer = resolve;
        }));
        const asked = [openTerrainFiles(), openTerrainFiles(), openTerrainFiles()];
        answer(FILES);
        const [a, b, c] = await Promise.all(asked);
        expect(getMapFiles).toHaveBeenCalledTimes(1);
        expect(a).toBe(b);
        expect(b).toBe(c);
        // And not again once they are open.
        expect(await openTerrainFiles()).toBe(a);
        expect(getMapFiles).toHaveBeenCalledTimes(1);
    });

    test('a list which could not be had is not kept: the next asking asks again', async () => {
        // What getMapFiles gives when the API refuses.
        getMapFiles.mockResolvedValueOnce(undefined);
        await expect(openTerrainFiles()).rejects.toThrow();
        getMapFiles.mockResolvedValue(FILES);
        expect((await openTerrainFiles()).length).toBe(2);
        expect(getMapFiles).toHaveBeenCalledTimes(2);
    });

    test('no terrain files is an answer, and is kept', async () => {
        getMapFiles.mockResolvedValue({files: [{kind: 'basemap', path: 'map/base.pmtiles'}]});
        expect(await openTerrainFiles()).toEqual([]);
        expect(await openTerrainFiles()).toEqual([]);
        expect(getMapFiles).toHaveBeenCalledTimes(1);
    });
});

describe('loadTerrainGrid', () => {
    let loadTerrainGrid;
    let getContext;
    // Terrarium: meters = R * 256 + G + B / 256 - 32768.  Every pixel of every tile is this high.
    const pixelOf = (meters) => [Math.floor((meters + 32768) / 256), (meters + 32768) % 256, 0, 255];
    let pixel;

    beforeEach(() => {
        jest.resetModules();
        require('../api').getMapFiles.mockResolvedValue(FILES);
        ({loadTerrainGrid} = require('./falloutTerrain'));
        // jsdom decodes no image: a tile is 2 pixels square, of `pixel`.
        global.createImageBitmap = jest.fn(async () => ({width: 2, height: 2}));
        getContext = jest.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => ({
            drawImage: () => null,
            getImageData: () => ({width: 2, height: 2, data: Uint8ClampedArray.from([...pixel, ...pixel, ...pixel, ...pixel])}),
        }));
    });
    afterEach(() => {
        getContext.mockRestore();
        delete global.createImageBitmap;
    });

    const BOUNDS = [-116.9, 36.2, -116.8, 36.3];

    test('ground below sea level is the sea for fallout, and kept for a reader which asks', async () => {
        pixel = pixelOf(-86);
        const fallout = await loadTerrainGrid(BOUNDS, -116.85, 36.25);
        expect(fallout.grid.values.every((v) => v === 0)).toBe(true);
        const asIs = await loadTerrainGrid(BOUNDS, -116.85, 36.25, {belowSeaLevel: true});
        expect(asIs.grid.values.every((v) => v === -86)).toBe(true);
        // Above the sea both read the same.
        pixel = pixelOf(1200);
        expect((await loadTerrainGrid(BOUNDS, -116.85, 36.25)).grid.values[0]).toBe(1200);
        expect((await loadTerrainGrid(BOUNDS, -116.85, 36.25, {belowSeaLevel: true})).grid.values[0]).toBe(1200);
    });

    test('says how far apart the file\'s own elevations are, whatever the grid read of them', async () => {
        pixel = pixelOf(100);
        const coarse = await loadTerrainGrid(BOUNDS, -116.85, 36.25, {deepestZoom: 8, samples: 50});
        const fine = await loadTerrainGrid(BOUNDS, -116.85, 36.25, {deepestZoom: 8, samples: 500});
        // A zoom 8 tile 2 pixels wide, at 36.25 degrees.
        const meters = 40075016.686 * Math.cos(36.25 * Math.PI / 180) / (256 * 2);
        expect(coarse.zoom).toBe(8);
        expect(coarse.pixelMeters).toBeCloseTo(meters, 3);
        // Ten times the samples is a grid ten times finer, of the same elevations.
        expect(fine.pixelMeters).toBeCloseTo(meters, 3);
        expect(fine.grid.step).toBeCloseTo(coarse.grid.step / 10, 9);
        // A deeper zoom is finer elevations.
        const deep = await loadTerrainGrid(BOUNDS, -116.85, 36.25, {deepestZoom: 12, samples: 50});
        expect(deep.zoom).toBe(12);
        expect(deep.pixelMeters).toBeCloseTo(meters / 16, 3);
    });
});
