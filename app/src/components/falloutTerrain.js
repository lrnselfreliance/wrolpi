import {PMTiles} from "pmtiles";
import {getMapFiles} from "../api";
import {mediaUrl} from "./mapOverlays";

// The ground under a fallout plume, read from the terrain files the user has downloaded (terrarium
// elevation tiles), as an elevation grid the model reads (map-shared/fallout/terrain.js).

// No more tiles than this are read for one plume; a wider plume is read at a coarser zoom.
const MAX_TILES = 36;
// Deeper than this adds nothing: a spot of fallout is at least a kilometer across.
const DEEPEST_ZOOM = 9;
// How many samples the grid has along its longer side.
const GRID_SAMPLES = 600;
// Around the equator (m): a zoom's tiles share it.
const EARTH_CIRCUMFERENCE = 40075016.686;

function tileX(lon, z) {
    return Math.floor((lon + 180) / 360 * 2 ** z);
}

// The tile column `x` names at zoom `z`, wrapped around the antimeridian.
function wrapTileX(x, z) {
    const n = 2 ** z;
    return ((x % n) + n) % n;
}

function tileY(lat, z) {
    const r = lat * Math.PI / 180;
    return Math.floor((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2 * 2 ** z);
}

// The pixels of a terrain tile as it is stored (an image).
export async function decodeTile(data) {
    const bitmap = await createImageBitmap(new Blob([data]));
    const canvas = document.createElement("canvas");
    canvas.width = bitmap.width;
    canvas.height = bitmap.height;
    const context = canvas.getContext("2d", {willReadFrequently: true});
    context.drawImage(bitmap, 0, 0);
    return context.getImageData(0, 0, bitmap.width, bitmap.height);
}

// The terrain files being opened, or opened: what every asking waits for.
let terrainFiles = null;

// The terrain files, finest first: [{tiles (PMTiles), header}].
//
// They are asked for once, however many ask while they are being opened.  Only an answer is kept:
// when the list could not be had this throws, and the next asking asks again.
export function openTerrainFiles() {
    if (terrainFiles) return terrainFiles;
    const opening = (async () => {
        const data = await getMapFiles();
        // Nothing is what getMapFiles gives when the API refuses; no terrain files is an empty list.
        if (!Array.isArray(data?.files)) throw new Error("The map files could not be listed");
        const files = data.files.filter((f) => f.kind === "terrain");
        const opened = await Promise.all(files.map(async (f) => {
            const tiles = new PMTiles(`${window.location.origin}${mediaUrl(f.path)}`);
            return {tiles, header: await tiles.getHeader()};
        }));
        return opened.sort((a, b) => b.header.maxZoom - a.header.maxZoom);
    })();
    terrainFiles = opening;
    opening.catch(() => {
        if (terrainFiles === opening) terrainFiles = null;
    });
    return opening;
}

// The terrarium elevation (m) at `lon`, `lat` of the read tiles, or null where none was read.
// Below sea level is the sea floor, mostly, and fallout lands on the water: it is taken as the sea
// unless `belowSeaLevel` keeps it (dry land lies below the sea too).
//
// `tiles` has, for each tile of the zoom read (`n` tiles across the world), the picture its ground
// is in: {image, across, left, top}.  That is the tile itself (across 1), or a coarser tile over it
// where the tile itself could not be read, in which it is one of `across` tiles each way, `left`
// from the west and `top` from the north.
function sample(tiles, n, lon, lat, belowSeaLevel) {
    const r = lat * Math.PI / 180;
    // A plume may cross the antimeridian: longitudes wrap.
    const fx = ((((lon + 180) % 360) + 360) % 360) / 360 * n;
    const fy = (1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2 * n;
    const tile = tiles.get(`${Math.floor(fx)}/${Math.floor(fy)}`);
    if (!tile) return null;
    const {image, across, left, top} = tile;
    const px = Math.min(Math.floor((left + fx % 1) / across * image.width), image.width - 1);
    const py = Math.min(Math.floor((top + fy % 1) / across * image.height), image.height - 1);
    const p = (py * image.width + px) * 4;
    const d = image.data;
    // Terrarium: meters = R * 256 + G + B / 256 - 32768.
    const meters = d[p] * 256 + d[p + 1] + d[p + 2] / 256 - 32768;
    if (!Number.isFinite(meters)) return null;
    return belowSeaLevel ? meters : Math.max(0, meters);
}

// An elevation grid over `bounds` ([west, south, east, north], degrees) around ground zero at `lon`,
// `lat`, or null when no terrain file covers ground zero.  Where no file covers the grid, it is as
// high as ground zero (flat ground, as the model takes it without terrain).  {grid, zoom, coverage
// (share of samples read from a file), pixelMeters (how far apart the file's own elevations are on
// the ground at `lat`, at the coarsest zoom read: the grid's samples may be nearer than that, and
// are then the same elevation repeated)}.
//
// A tile which cannot be read at the zoom chosen is read from the coarser tile over it, and so on
// up: a file still being downloaded has its size, and nothing yet where some of its tiles are, and
// a file need not hold every tile of its deepest zoom.  What fallout needs of the ground is the default; another reader
// may ask for finer (`deepestZoom`, `maxTiles` read at most, `samples` along the longer side), and
// for the ground below sea level as it is (`belowSeaLevel`).
export async function loadTerrainGrid(bounds, lon, lat, {
    deepestZoom = DEEPEST_ZOOM, maxTiles = MAX_TILES, samples = GRID_SAMPLES, belowSeaLevel = false,
} = {}) {
    const files = await openTerrainFiles();
    if (!files.length) return null;
    // Web Mercator tiles end at 85 degrees.
    const [west, east] = [bounds[0], bounds[2]];
    const [south, north] = [Math.max(bounds[1], -85), Math.min(bounds[3], 85)];
    const covering = files.filter(({header: h}) =>
        h.minLon < east && h.maxLon > west && h.minLat < north && h.maxLat > south);
    if (!covering.length) return null;

    let zoom = Math.min(deepestZoom, Math.max(...covering.map((f) => f.header.maxZoom)));
    const count = (z) => (tileX(east, z) - tileX(west, z) + 1) * (tileY(south, z) - tileY(north, z) + 1);
    while (zoom > 0 && count(zoom) > maxTiles) zoom--;

    // The pixels of tile `x`, `y` of zoom `z`, from the finest file which has it as an image, or
    // null; read once, however many of the tiles under it ask.
    const pictures = new Map();
    const picture = (z, x, y) => {
        const key = `${z}/${x}/${y}`;
        if (!pictures.has(key)) {
            pictures.set(key, (async () => {
                for (const {tiles: file, header} of covering) {
                    if (header.maxZoom < z) continue;
                    try {
                        const tile = await file.getZxy(z, x, y);
                        if (tile?.data) return await decodeTile(tile.data);
                    } catch (e) {
                        // Not an image, or not to be had: another file, or a coarser tile, may be.
                    }
                }
                return null;
            })());
        }
        return pictures.get(key);
    };

    // Each tile from the deepest zoom at which it can be read.
    const tiles = new Map();
    const reads = [];
    let coarsest = zoom;
    for (let x = tileX(west, zoom); x <= tileX(east, zoom); x++) {
        for (let y = tileY(north, zoom); y <= tileY(south, zoom); y++) {
            const column = wrapTileX(x, zoom);
            reads.push((async () => {
                for (let z = zoom; z >= 0; z--) {
                    const across = 2 ** (zoom - z);
                    const image = await picture(z, Math.floor(column / across), Math.floor(y / across));
                    if (!image) continue;
                    tiles.set(`${column}/${y}`, {image, across, left: column % across, top: y % across});
                    coarsest = Math.min(coarsest, z);
                    return;
                }
            })());
        }
    }
    await Promise.all(reads);
    if (!tiles.size) return null;

    const n = 2 ** zoom;
    const groundZero = sample(tiles, n, lon, lat, belowSeaLevel);
    if (groundZero === null) return null;

    const step = Math.max(east - west, north - south) / samples;
    const nx = Math.ceil((east - west) / step) + 1;
    const ny = Math.ceil((north - south) / step) + 1;
    const values = new Float32Array(nx * ny);
    let read = 0;
    for (let j = 0; j < ny; j++) {
        for (let i = 0; i < nx; i++) {
            const v = sample(tiles, n, west + i * step, south + j * step, belowSeaLevel);
            values[j * nx + i] = v === null ? groundZero : v;
            if (v !== null) read++;
        }
    }
    const tileWidth = tiles.values().next().value.image.width;
    const pixelMeters = EARTH_CIRCUMFERENCE * Math.cos(lat * Math.PI / 180) / (2 ** coarsest * tileWidth);
    return {grid: {west, south, step, nx, ny, values}, zoom, coverage: read / (nx * ny), pixelMeters};
}
