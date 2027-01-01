import {decodeTile, openTerrainFiles} from "./falloutTerrain";

// How high the ground is at a point of the map, read from the terrain files the user has downloaded
// (terrarium elevation tiles).  It is as fine as the deepest tile which can be read: the terrain
// file WROLPi offers has a sample every few hundred meters, so a summit or a ravine between two
// samples is not in it.

// No terrain file is read deeper than this: deeper tiles are of less ground than a measured point
// is placed to.
const DEEPEST_ZOOM = 13;
// The tiles kept once read: a measurement is of a few places, each asked of many times (the cursor).
const MOST_TILES_KEPT = 32;

// Terrarium: meters = R * 256 + G + B / 256 - 32768.
export function terrariumMeters(r, g, b) {
    return r * 256 + g + b / 256 - 32768;
}

// Where `lon`, `lat` is among the tiles of zoom `z`: {x, y} (the tile), {fx, fy} (0 to 1 within it).
export function tilePosition(lon, lat, z) {
    const n = 2 ** z;
    const r = lat * Math.PI / 180;
    const wrapped = ((((lon + 180) % 360) + 360) % 360) / 360 * n;
    const row = (1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2 * n;
    const x = Math.min(Math.floor(wrapped), n - 1);
    const y = Math.min(Math.max(Math.floor(row), 0), n - 1);
    return {x, y, fx: wrapped - x, fy: Math.min(Math.max(row - y, 0), 1)};
}

// The elevation (m) at the share `fx`, `fy` of the way across a tile's pixels ({data, width,
// height}), between the four samples around it.  A sample is the middle of its pixel.
export function sampleTile(image, fx, fy) {
    const {data, width, height} = image;
    const px = Math.min(Math.max(fx * width - 0.5, 0), width - 1);
    const py = Math.min(Math.max(fy * height - 0.5, 0), height - 1);
    const [x0, y0] = [Math.floor(px), Math.floor(py)];
    const [x1, y1] = [Math.min(x0 + 1, width - 1), Math.min(y0 + 1, height - 1)];
    const at = (x, y) => {
        const p = (y * width + x) * 4;
        return terrariumMeters(data[p], data[p + 1], data[p + 2]);
    };
    const [tx, ty] = [px - x0, py - y0];
    const top = at(x0, y0) * (1 - tx) + at(x1, y0) * tx;
    const bottom = at(x0, y1) * (1 - tx) + at(x1, y1) * tx;
    return top * (1 - ty) + bottom * ty;
}

// After the terrain files could not be opened they are left alone this long: the cursor asks many
// times a second, and each asking of files which cannot be had is a request, and an error shown.
const RETRY_FILES_AFTER_MS = 30_000;
let filesFailedAt = null;

// The tiles read, and those being read: {key: Promise of the tile's pixels, or of null}.
const tiles = new Map();

// The pixels of a tile of a terrain file, or null when the file has no such tile, or has one which
// is not an image (a file still being downloaded has its size, and nothing yet where some of its
// tiles are).  Such a tile is kept as it is, and not read again for every point in it; a tile
// which could not be fetched is asked for again the next time.
function readTile(index, file, z, x, y) {
    const key = `${index}/${z}/${x}/${y}`;
    let tile = tiles.get(key);
    if (tile) {
        // The tile asked for last is the last to be let go.
        tiles.delete(key);
    } else {
        tile = file.getZxy(z, x, y).then(
            found => (found?.data
                ? decodeTile(found.data).catch((e) => {
                    console.debug(`Terrain tile ${z}/${x}/${y} is not an image:`, e);
                    return null;
                })
                : null),
            () => {
                tiles.delete(key);
                return null;
            });
    }
    tiles.set(key, tile);
    while (tiles.size > MOST_TILES_KEPT) tiles.delete(tiles.keys().next().value);
    return tile;
}

// The elevation (m above sea level) of the ground at `lon`, `lat`, from the deepest tile over it
// which can be read, of any terrain file; null where no file has one, and where none could be read.
export async function elevationAt(lon, lat) {
    if (!Number.isFinite(lon) || !Number.isFinite(lat) || Math.abs(lat) > 85) return null;
    if (filesFailedAt !== null && Date.now() - filesFailedAt < RETRY_FILES_AFTER_MS) return null;
    let files;
    try {
        files = await openTerrainFiles();
        filesFailedAt = null;
    } catch (e) {
        filesFailedAt = Date.now();
        console.debug("Could not open the terrain files:", e);
        return null;
    }
    try {
        const wrapped = ((((lon + 180) % 360) + 360) % 360) - 180;
        // Every zoom of every file which covers the point, deepest first; the finer file first
        // among those of one zoom.
        const tries = [];
        files.forEach(({tiles: file, header}, index) => {
            if (wrapped < header.minLon || wrapped > header.maxLon || lat < header.minLat || lat > header.maxLat) {
                return;
            }
            const shallowest = Number.isInteger(header.minZoom) ? header.minZoom : 0;
            for (let z = Math.min(header.maxZoom, DEEPEST_ZOOM); z >= shallowest; z--) tries.push({index, file, z});
        });
        tries.sort((a, b) => b.z - a.z || a.index - b.index);
        for (const {index, file, z} of tries) {
            const {x, y, fx, fy} = tilePosition(wrapped, lat, z);
            const image = await readTile(index, file, z, x, y);
            if (!image) continue;
            const meters = sampleTile(image, fx, fy);
            if (Number.isFinite(meters)) return meters;
        }
    } catch (e) {
        console.debug("Could not read the elevation:", e);
    }
    return null;
}
