jest.mock('../api', () => ({getMapFiles: jest.fn()}));
jest.mock('./mapOverlays', () => ({mediaUrl: path => `/media/${path}`}));
jest.mock('pmtiles', () => ({
    __esModule: true,
    PMTiles: class {
        constructor(url) {
            this.url = url;
        }

        async getHeader() {
            return {maxZoom: this.url.includes('fine') ? 12 : 8};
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
