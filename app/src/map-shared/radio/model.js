// Radio coverage over terrain, 20 MHz to 20 GHz: how much of a transmitter's signal reaches each
// place around it, and whether a station there can answer.
// Shared by the app's map viewer and its workers: no imports from the app, no dependencies.
//
// The loss of a path is what the Irregular Terrain Model (Longley-Rice) gives for the terrain under
// it (itm.js, NTIA's model): the median of time, places and situations, over average ground.
// Buildings, trees, the ionosphere (skywave) and ducting are left out.
//
// Distances and heights are meters, frequencies MHz, powers W, gains dBi, losses dB.
import {itm, ITM_DEFAULTS} from './itm.js';

const EARTH_RADIUS = 6371000;
// The median bending of the atmosphere: the earth as 4/3 its radius.
export const EFFECTIVE_EARTH_RADIUS = EARTH_RADIUS * 4 / 3;
const METERS_PER_DEGREE = 111320;
// A profile has no more points than this: a longer path is sampled further apart.
export const MOST_PROFILE_POINTS = 400;
// And no fewer intervals than this: the model fits lines to the ground.
const FEWEST_PROFILE_POINTS = 8;
// The antenna heights (m) and frequencies (MHz) the model takes: past them the nearest is taken.
export const LOWEST_ANTENNA = 0.5;
export const HIGHEST_ANTENNA = 3000;
export const LOWEST_MHZ = 20;
export const HIGHEST_MHZ = 20000;
// The model may find a path this much (dB) better than free space, and no more: the atmosphere's
// help at the median.
const MOST_GAIN = 6;

// What a place gets, from the least: nothing, one way only (either way), or both ways.
export const NONE = 0;
export const THEY_HEAR = 1;
export const YOU_HEAR = 2;
export const WEAK = 3;
export const STRONG = 4;
// Both ways with this much to spare (dB) is strong: fading rarely takes more.
export const STRONG_MARGIN = 10;

const log10 = Math.log10;
const clamp = (v, low, high) => Math.min(Math.max(v, low), high);

// The loss (dB) of `meters` of free space at `mhz` [ITU-R P.525].
export function freeSpaceLoss(meters, mhz) {
    if (!(meters > 0)) return 0;
    return 32.45 + 20 * log10(mhz) + 20 * log10(meters / 1000);
}

// How far (m) two antennas `h1` and `h2` high see each other over a smooth earth.
export function radioHorizon(h1, h2) {
    return Math.sqrt(2 * EFFECTIVE_EARTH_RADIUS * Math.max(h1, 0)) + Math.sqrt(2 * EFFECTIVE_EARTH_RADIUS * Math.max(h2, 0));
}

// The loss (dB) of a path: over the ground `heights` (m above sea level, `spacing` meters apart,
// the first under the transmitter and the last, `heights[last]`, under the receiver), between
// antennas `hTx` and `hRx` above the ground, at `mhz`; `options` (reliabilityOptions) say how much
// of the time and places it is not to be exceeded in, the median without them.  Never less than free
// space by more than the atmosphere helps; free space where the model has no answer.
export function pathLoss(heights, last, spacing, hTx, hRx, mhz, options = ITM_DEFAULTS) {
    const d = last * spacing;
    const f = clamp(mhz, LOWEST_MHZ, HIGHEST_MHZ);
    const free = freeSpaceLoss(d, f);
    const loss = itm(heights, last, spacing, clamp(hTx, LOWEST_ANTENNA, HIGHEST_ANTENNA),
        clamp(hRx, LOWEST_ANTENNA, HIGHEST_ANTENNA), f, options);
    return Number.isFinite(loss) ? Math.max(loss, free - MOST_GAIN) : free;
}

// How sure a link may be asked to be (percent of the time and places), from the median.
export const RELIABILITIES = [50, 75, 90, 95, 99];
export const MEDIAN = 50;

// What the model is asked for a link which is to work `percent` of the time and in `percent` of the
// places like it (its mobile mode, where one percentage is of both); the median of situations, as
// the model's confidence is left.  At 50 it is the median the model gives without options.
export function reliabilityOptions(percent = MEDIAN) {
    return {...ITM_DEFAULTS, mdvar: 2, time: percent, location: percent};
}

const dbm = (watts) => 10 * log10(watts * 1000);

// A link as the model takes it, from what the user gives: {mhz, watts, feedLoss, height, gain (the
// transmitter's), otherHeight, otherGain, otherWatts (the other station's), sensitivity (dBm, of
// both receivers), reliability (percent, the median without it)}.  `out` is the loss (dB) a path may have for the other station to hear the
// transmitter, and `back` for the transmitter to hear the other station.
export function linkBudget(link) {
    const gains = link.gain + link.otherGain - link.feedLoss - link.sensitivity;
    return {
        mhz: link.mhz, hTx: link.height, hRx: link.otherHeight, options: reliabilityOptions(link.reliability),
        out: dbm(link.watts) + gains,
        back: dbm(link.otherWatts) + gains,
    };
}

// What a place gets over a path of `loss` dB.
export function linkClass(budget, loss) {
    const out = budget.out - loss, back = budget.back - loss;
    if (out >= 0 && back >= 0) return Math.min(out, back) >= STRONG_MARGIN ? STRONG : WEAK;
    if (out >= 0) return THEY_HEAR;
    if (back >= 0) return YOU_HEAR;
    return NONE;
}

// The square of cells coverage is calculated on, `radius` (m) around the transmitter, `cells`
// across: {x0, y0 (m east and north of the transmitter), cell (m), nx, ny}.
export function coverageFrame(radius, cells) {
    return {x0: -radius, y0: -radius, cell: 2 * radius / cells, nx: cells, ny: cells, radius};
}

// The bounds ([west, south, east, north], degrees) of what is `radius` (m) around `lon`, `lat`.
export function boundsAround(lon, lat, radius) {
    const dLat = radius / METERS_PER_DEGREE;
    const dLon = radius / (METERS_PER_DEGREE * Math.cos(lat * Math.PI / 180));
    return [lon - dLon, lat - dLat, lon + dLon, lat + dLat];
}

// The ground (m above sea level) x meters east and y north of `origin` ({lon, lat}), from the
// elevation grid `terrain` ({west, south, step (degrees), nx, ny, values (rows from the south)}),
// bilinear between its samples; flat without one.
export function groundOf(terrain, origin) {
    if (!terrain) return () => 0;
    const {nx, ny, values} = terrain;
    const perX = 1 / (METERS_PER_DEGREE * Math.cos(origin.lat * Math.PI / 180) * terrain.step);
    const perY = 1 / (METERS_PER_DEGREE * terrain.step);
    const fx0 = (origin.lon - terrain.west) / terrain.step, fy0 = (origin.lat - terrain.south) / terrain.step;
    return (x, y) => {
        const fx = Math.min(Math.max(fx0 + x * perX, 0), nx - 1), fy = Math.min(Math.max(fy0 + y * perY, 0), ny - 1);
        const i = Math.min(fx | 0, nx - 2), j = Math.min(fy | 0, ny - 2);
        const dx = fx - i, dy = fy - j, p = j * nx + i;
        return (values[p] * (1 - dx) + values[p + 1] * dx) * (1 - dy)
            + (values[p + nx] * (1 - dx) + values[p + nx + 1] * dx) * dy;
    };
}

// How far apart (m) the samples of the `terrain` around latitude `lat` are, where they are nearest:
// east to west, where a degree is shorter than north to south.  A profile's points are this far
// apart, so no sample is stepped over whichever way the path runs.
export function terrainSpacing(terrain, lat) {
    return terrain ? terrain.step * METERS_PER_DEGREE * Math.cos(lat * Math.PI / 180) : Infinity;
}

// How far apart (m) the samples of the `terrain` are where they are furthest: north to south.
export function coarsestSpacing(terrain) {
    return terrain.step * METERS_PER_DEGREE;
}

// What each cell of the rows `from` to `to` (not included) of `frame` gets (NONE to STRONG), row by
// row from the south: the link `budget` (linkBudget) over the `terrain` around `origin`.  Cells
// past the frame's radius get NONE.
export function coverageRows({terrain, origin, frame, budget}, from, to) {
    const ground = groundOf(terrain, origin);
    const spacing = terrainSpacing(terrain, origin.lat);
    const heights = new Float32Array(MOST_PROFILE_POINTS + 1);
    const values = new Uint8Array((to - from) * frame.nx);
    const here = ground(0, 0);
    for (let j = from; j < to; j++) {
        const y = frame.y0 + (j + 0.5) * frame.cell;
        for (let i = 0; i < frame.nx; i++) {
            const x = frame.x0 + (i + 0.5) * frame.cell;
            const d = Math.hypot(x, y);
            if (d > frame.radius) continue;
            // No ground loses much less than free space: where that is too far, so is any ground.
            if (linkClass(budget, freeSpaceLoss(d, budget.mhz) - MOST_GAIN) === NONE) continue;
            const last = Math.min(Math.max(Math.ceil(d / spacing), FEWEST_PROFILE_POINTS), MOST_PROFILE_POINTS);
            heights[0] = here;
            for (let k = 1; k <= last; k++) heights[k] = ground(x * k / last, y * k / last);
            const loss = pathLoss(heights, last, d / last, budget.hTx, budget.hRx, budget.mhz, budget.options);
            values[(j - from) * frame.nx + i] = linkClass(budget, loss);
        }
    }
    return values;
}

// What the coverage `grid` ({...frame, values}) comes to: the share of the circle which gets each
// class (`shares`, by class), and how far (m) the farthest place which can talk both ways is.
export function coverageSummary(grid) {
    const counts = [0, 0, 0, 0, 0];
    let inside = 0, farthest = 0;
    for (let j = 0; j < grid.ny; j++) {
        const y = grid.y0 + (j + 0.5) * grid.cell;
        for (let i = 0; i < grid.nx; i++) {
            const d = Math.hypot(grid.x0 + (i + 0.5) * grid.cell, y);
            if (d > grid.radius) continue;
            inside++;
            const value = grid.values[j * grid.nx + i];
            counts[value]++;
            if (value >= WEAK && d > farthest) farthest = d;
        }
    }
    return {shares: counts.map((n) => (inside ? n / inside : 0)), farthest};
}
