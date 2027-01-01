import {elevationAt, sampleTile, terrariumMeters, tilePosition} from './mapElevation';
import {decodeTile, openTerrainFiles} from './falloutTerrain';

jest.mock('./falloutTerrain', () => ({openTerrainFiles: jest.fn(), decodeTile: jest.fn()}));

// A terrarium pixel which is `meters` high.
const pixel = meters => {
    const v = meters + 32768;
    return [Math.floor(v / 256), Math.floor(v) % 256, Math.round((v % 1) * 256), 255];
};
// A tile's pixels from rows of elevations.
const image = rows => ({
    width: rows[0].length, height: rows.length, data: Uint8ClampedArray.from(rows.flat().flatMap(pixel)),
});

describe('terrariumMeters', () => {
    test('reads sea level, a mountain and a basin', () => {
        expect(terrariumMeters(128, 0, 0)).toBe(0);
        expect(terrariumMeters(...pixel(4401.5))).toBe(4401.5);
        expect(terrariumMeters(...pixel(-86))).toBe(-86);
    });
});

describe('tilePosition', () => {
    test('finds the tile and the place within it', () => {
        expect(tilePosition(0, 0, 1)).toEqual({x: 1, y: 1, fx: 0, fy: 0});
        const p = tilePosition(-105.27, 40.015, 8);
        expect([p.x, p.y]).toEqual([53, 96]);
        expect(p.fx).toBeGreaterThan(0);
        expect(p.fx).toBeLessThan(1);
    });

    test('a longitude on another copy of the world is the same place', () => {
        expect(tilePosition(254.73, 40.015, 8).x).toBe(tilePosition(-105.27, 40.015, 8).x);
    });
});

describe('sampleTile', () => {
    const tile = image([[100, 200], [300, 400]]);

    test('the middle of a pixel is its sample', () => {
        expect(sampleTile(tile, 0.25, 0.25)).toBe(100);
        expect(sampleTile(tile, 0.75, 0.75)).toBe(400);
    });

    test('between samples is between them', () => {
        expect(sampleTile(tile, 0.5, 0.25)).toBe(150);
        expect(sampleTile(tile, 0.5, 0.5)).toBe(250);
    });

    test('the edge of a tile is its outermost sample', () => {
        expect(sampleTile(tile, 0, 0)).toBe(100);
        expect(sampleTile(tile, 1, 1)).toBe(400);
    });
});

describe('elevationAt', () => {
    const file = (header, getZxy) => ({tiles: {getZxy}, header});
    const WORLD = {minLon: -180, maxLon: 180, minLat: -85, maxLat: 85, maxZoom: 8};

    beforeEach(() => {
        decodeTile.mockReset();
        openTerrainFiles.mockReset();
    });

    test('reads the tile the point is in, at the depth of the file', async () => {
        const getZxy = jest.fn(async () => ({data: 'bytes'}));
        openTerrainFiles.mockResolvedValue([file(WORLD, getZxy)]);
        decodeTile.mockResolvedValue(image([[1655]]));
        expect(await elevationAt(-105.27, 40.015)).toBe(1655);
        expect(getZxy).toHaveBeenCalledWith(8, 53, 96);
    });

    test('a tile is read once for the points in it', async () => {
        const getZxy = jest.fn(async () => ({data: 'bytes'}));
        openTerrainFiles.mockResolvedValue([file({...WORLD, maxZoom: 7}, getZxy)]);
        decodeTile.mockResolvedValue(image([[10]]));
        await elevationAt(-105.27, 40.015);
        await elevationAt(-105.28, 40.016);
        expect(getZxy).toHaveBeenCalledTimes(1);
    });

    test('is not known where no file covers the point, or there is no file', async () => {
        const getZxy = jest.fn();
        openTerrainFiles.mockResolvedValue([file({...WORLD, minLon: 0, maxZoom: 6}, getZxy)]);
        expect(await elevationAt(-105.27, 40.015)).toBeNull();
        expect(getZxy).not.toHaveBeenCalled();
        openTerrainFiles.mockResolvedValue([]);
        expect(await elevationAt(-105.27, 40.015)).toBeNull();
    });

    test('is read from the next file when the finest has no tile there', async () => {
        const empty = jest.fn(async () => undefined);
        const coarse = jest.fn(async () => ({data: 'bytes'}));
        openTerrainFiles.mockResolvedValue([file({...WORLD, maxZoom: 5}, empty), file({...WORLD, maxZoom: 4}, coarse)]);
        decodeTile.mockResolvedValue(image([[77]]));
        expect(await elevationAt(10, 10)).toBe(77);
        expect(empty).toHaveBeenCalled();
    });

    test('a tile which is not an image is passed over for the coarser tile over it', async () => {
        // A terrain file still being downloaded has its size, and nothing yet where its deepest tiles are.
        const getZxy = jest.fn(async (z) => ({data: z >= 7 ? 'zeros' : 'bytes'}));
        openTerrainFiles.mockResolvedValue([file({...WORLD, maxZoom: 8}, getZxy)]);
        decodeTile.mockImplementation(async (data) => {
            if (data === 'zeros') throw new Error('The source image could not be decoded.');
            return image([[1234]]);
        });
        expect(await elevationAt(-60.5, -30.5)).toBe(1234);
        expect(getZxy.mock.calls.map(c => c[0])).toEqual([8, 7, 6]);
    });

    test('a tile which is not an image is not read again for the next point in it', async () => {
        const getZxy = jest.fn(async (z) => ({data: z >= 8 ? 'zeros' : 'bytes'}));
        openTerrainFiles.mockResolvedValue([file({...WORLD, maxZoom: 8}, getZxy)]);
        decodeTile.mockImplementation(async (data) => {
            if (data === 'zeros') throw new Error('The source image could not be decoded.');
            return image([[55]]);
        });
        expect(await elevationAt(70.5, -40.5)).toBe(55);
        expect(await elevationAt(70.51, -40.51)).toBe(55);
        // The cursor asks many times a second: each tile was asked for once.
        expect(getZxy).toHaveBeenCalledTimes(2);
    });

    test('a tile which could not be fetched is asked for again', async () => {
        const getZxy = jest.fn()
            .mockRejectedValueOnce(new Error('offline'))
            .mockResolvedValue({data: 'bytes'});
        openTerrainFiles.mockResolvedValue([file({...WORLD, minZoom: 3, maxZoom: 3}, getZxy)]);
        decodeTile.mockResolvedValue(image([[9]]));
        expect(await elevationAt(100.5, 50.5)).toBeNull();
        expect(await elevationAt(100.5, 50.5)).toBe(9);
    });

    test('a coarse file which can be read is used before a fine one is read coarser than it', async () => {
        const broken = jest.fn(async () => ({data: 'zeros'}));
        const whole = jest.fn(async () => ({data: 'bytes'}));
        openTerrainFiles.mockResolvedValue([
            file({...WORLD, maxZoom: 6}, broken), file({...WORLD, maxZoom: 5}, whole),
        ]);
        decodeTile.mockImplementation(async (data) => {
            if (data === 'zeros') throw new Error('The source image could not be decoded.');
            return image([[321]]);
        });
        expect(await elevationAt(-130.5, 10.5)).toBe(321);
        expect(broken.mock.calls.map(c => c[0])).toEqual([6, 5]);
        expect(whole.mock.calls.map(c => c[0])).toEqual([5]);
    });

    test('is not known when the files cannot be read, and they are not asked for again at once', async () => {
        const now = jest.spyOn(Date, 'now').mockReturnValue(1_000_000);
        try {
            openTerrainFiles.mockRejectedValue(new Error('offline'));
            expect(await elevationAt(20, 20)).toBeNull();
            expect(openTerrainFiles).toHaveBeenCalledTimes(1);
            // The cursor asks many times a second: the files are left alone for a while.
            expect(await elevationAt(20.1, 20)).toBeNull();
            expect(await elevationAt(20.2, 20)).toBeNull();
            expect(openTerrainFiles).toHaveBeenCalledTimes(1);
            // Later they are asked for again, and read when they can be.
            now.mockReturnValue(1_000_000 + 60_000);
            openTerrainFiles.mockResolvedValue([file(WORLD, jest.fn(async () => ({data: 'bytes'})))]);
            decodeTile.mockResolvedValue(image([[42]]));
            expect(await elevationAt(20.3, 20)).toBe(42);
            expect(openTerrainFiles).toHaveBeenCalledTimes(2);
        } finally {
            now.mockRestore();
        }
    });

    test('is not known beyond where the map has tiles', async () => {
        expect(await elevationAt(0, 89)).toBeNull();
        expect(await elevationAt(NaN, 0)).toBeNull();
        expect(openTerrainFiles).not.toHaveBeenCalled();
    });
});
