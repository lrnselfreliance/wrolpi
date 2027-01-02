// Radio coverage over terrain, for the line-of-sight bands (about 30 MHz to 3 GHz): how much of a
// transmitter's signal reaches each place around it, and whether a station there can answer.
// Shared by the app's map viewer and its workers: no imports from the app, no dependencies.
//
// The loss of a path is the sum of what published methods give:
//   - free space [ITU-R P.525], or past where the ground's reflection cancels the direct ray, the
//     plane-earth loss [Parsons, "The Mobile Radio Propagation Channel", 2.3], whichever is more,
//     with antennas as high as they stand over the mean ground of the path;
//   - diffraction over the terrain and the curve of the earth, by the Bullington construction
//     [ITU-R P.526-15, 4.5.1], with the knife-edge loss of [ITU-R P.526-15, 4.1, equation 31].
// The atmosphere bends a ray as the median one does: the earth is taken as 4/3 its radius
// [ITU-R P.453].  Buildings, trees, the ionosphere (skywave) and ducting are left out.
//
// Distances and heights are meters, frequencies MHz, powers W, gains dBi, losses dB.

const SPEED_OF_LIGHT = 299792458;
const EARTH_RADIUS = 6371000;
// The median bending of the atmosphere: the earth as 4/3 its radius.
export const EFFECTIVE_EARTH_RADIUS = EARTH_RADIUS * 4 / 3;
const METERS_PER_DEGREE = 111320;
// An antenna is taken to be at least this high over the ground in the plane-earth loss (a radio in
// a hand).
const LOWEST_ANTENNA = 1;
// A profile has no more points than this: a longer path is sampled further apart.
export const MOST_PROFILE_POINTS = 400;

// What a place gets, from the least: nothing, one way only (either way), or both ways.
export const NONE = 0;
export const THEY_HEAR = 1;
export const YOU_HEAR = 2;
export const WEAK = 3;
export const STRONG = 4;
// Both ways with this much to spare (dB) is strong: fading rarely takes more.
export const STRONG_MARGIN = 10;

const log10 = Math.log10;

// The loss (dB) of `meters` of free space at `mhz` [ITU-R P.525].
export function freeSpaceLoss(meters, mhz) {
    if (!(meters > 0)) return 0;
    return 32.45 + 20 * log10(mhz) + 20 * log10(meters / 1000);
}

// The loss (dB) over `meters` of flat ground between antennas `h1` and `h2` high, far enough that
// the ground's reflection cancels most of the direct ray: it grows with the fourth power of the
// distance, whatever the frequency.
export function planeEarthLoss(meters, h1, h2) {
    if (!(meters > 0)) return 0;
    return 40 * log10(meters) - 20 * log10(Math.max(h1, LOWEST_ANTENNA)) - 20 * log10(Math.max(h2, LOWEST_ANTENNA));
}

// The loss (dB) of a knife edge of diffraction parameter `v` [ITU-R P.526-15, equation 31]; none
// for an edge well below the ray.
export function knifeEdgeLoss(v) {
    if (!(v > -0.78)) return 0;
    return 6.9 + 20 * log10(Math.sqrt((v - 0.1) ** 2 + 1) + v - 0.1);
}

// How far (m) two antennas `h1` and `h2` high see each other over a smooth earth.
export function radioHorizon(h1, h2) {
    return Math.sqrt(2 * EFFECTIVE_EARTH_RADIUS * Math.max(h1, 0)) + Math.sqrt(2 * EFFECTIVE_EARTH_RADIUS * Math.max(h2, 0));
}

// The diffraction loss (dB) over a path, by the Bullington construction [ITU-R P.526-15, 4.5.1]:
// the terrain is replaced by one knife edge, where the rays which graze the terrain from each end
// meet.  `heights` are the ground's (m above sea level) at points `spacing` apart, the first under
// the transmitter and the last (`heights[last]`) under the receiver; their antennas are `hTx` and
// `hRx` above the ground.
export function diffractionLoss(heights, last, spacing, hTx, hRx, mhz) {
    if (last < 2) return 0;
    const d = last * spacing;
    const lambda = SPEED_OF_LIGHT / (mhz * 1e6);
    const top1 = heights[0] + hTx, top2 = heights[last] + hRx;
    const curve = 1 / (2 * EFFECTIVE_EARTH_RADIUS);
    // The steepest ray from the transmitter to the terrain, and whether the ray to the receiver
    // clears it.
    let steepest1 = -Infinity;
    for (let i = 1; i < last; i++) {
        const di = i * spacing;
        const slope = (heights[i] + curve * di * (d - di) - top1) / di;
        if (slope > steepest1) steepest1 = slope;
    }
    const direct = (top2 - top1) / d;
    let v;
    if (steepest1 < direct) {
        // In sight: the point which comes nearest the ray is the edge.
        v = -Infinity;
        for (let i = 1; i < last; i++) {
            const di = i * spacing;
            const over = heights[i] + curve * di * (d - di) - (top1 * (d - di) + top2 * di) / d;
            const vi = over * Math.sqrt(2 * d / (lambda * di * (d - di)));
            if (vi > v) v = vi;
        }
    } else {
        // Out of sight: the edge is where the grazing rays from both ends meet.
        let steepest2 = -Infinity;
        for (let i = 1; i < last; i++) {
            const di = i * spacing;
            const slope = (heights[i] + curve * di * (d - di) - top2) / (d - di);
            if (slope > steepest2) steepest2 = slope;
        }
        const at = (top2 - top1 + steepest2 * d) / (steepest1 + steepest2);
        const over = top1 + steepest1 * at - (top1 * (d - at) + top2 * at) / d;
        v = over * Math.sqrt(2 * d / (lambda * at * (d - at)));
    }
    const edge = knifeEdgeLoss(v);
    return edge + (1 - Math.exp(-edge / 6)) * (10 + 0.02 * d / 1000);
}

// How high an antenna `h` above the ground `under` it stands over the ground the path crosses (its
// mean, `mean`): the reflection which cancels the direct ray is off that ground, so an antenna on
// a hill is as high as the hill.  Never less than it is above its own ground.
export function effectiveHeight(h, under, mean) {
    return Math.max(h, under + h - mean);
}

// The loss (dB) of a path over the ground `heights` (as diffractionLoss takes them).
export function pathLoss(heights, last, spacing, hTx, hRx, mhz) {
    const d = last * spacing;
    let mean = 0;
    for (let i = 0; i <= last; i++) mean += heights[i];
    mean /= last + 1;
    const reflected = planeEarthLoss(d, effectiveHeight(hTx, heights[0], mean), effectiveHeight(hRx, heights[last], mean));
    return Math.max(freeSpaceLoss(d, mhz), reflected) + diffractionLoss(heights, last, spacing, hTx, hRx, mhz);
}

const dbm = (watts) => 10 * log10(watts * 1000);

// A link as the model takes it, from what the user gives: {mhz, watts, feedLoss, height, gain (the
// transmitter's), otherHeight, otherGain, otherWatts (the other station's), sensitivity (dBm, of
// both receivers)}.  `out` is the loss (dB) a path may have for the other station to hear the
// transmitter, and `back` for the transmitter to hear the other station.
export function linkBudget(link) {
    const gains = link.gain + link.otherGain - link.feedLoss - link.sensitivity;
    return {
        mhz: link.mhz, hTx: link.height, hRx: link.otherHeight,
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

// How far apart (m) the terrain's samples are, which is how far apart a profile's points are.
export function terrainSpacing(terrain) {
    return terrain ? terrain.step * METERS_PER_DEGREE : Infinity;
}

// What each cell of the rows `from` to `to` (not included) of `frame` gets (NONE to STRONG), row by
// row from the south: the link `budget` (linkBudget) over the `terrain` around `origin`.  Cells
// past the frame's radius get NONE.
export function coverageRows({terrain, origin, frame, budget}, from, to) {
    const ground = groundOf(terrain, origin);
    const spacing = terrainSpacing(terrain);
    const heights = new Float32Array(MOST_PROFILE_POINTS + 1);
    const values = new Uint8Array((to - from) * frame.nx);
    const here = ground(0, 0);
    for (let j = from; j < to; j++) {
        const y = frame.y0 + (j + 0.5) * frame.cell;
        for (let i = 0; i < frame.nx; i++) {
            const x = frame.x0 + (i + 0.5) * frame.cell;
            const d = Math.hypot(x, y);
            if (d > frame.radius) continue;
            // No ground loses less than free space: where that is too far, so is any ground.
            if (linkClass(budget, freeSpaceLoss(d, budget.mhz)) === NONE) continue;
            // Without terrain the earth's curve is all that is in the way: a few points find it.
            const last = Math.min(Math.max(Math.ceil(d / spacing), terrain ? 2 : 16), MOST_PROFILE_POINTS);
            heights[0] = here;
            for (let k = 1; k <= last; k++) heights[k] = ground(x * k / last, y * k / last);
            const loss = pathLoss(heights, last, d / last, budget.hTx, budget.hRx, budget.mhz);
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
