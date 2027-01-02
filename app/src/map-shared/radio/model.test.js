import {
    boundsAround, coverageFrame, coverageRows, coverageSummary, diffractionLoss, effectiveHeight, freeSpaceLoss,
    groundOf,
    knifeEdgeLoss, linkBudget, linkClass, NONE, pathLoss, planeEarthLoss, radioHorizon, STRONG, THEY_HEAR, WEAK,
    YOU_HEAR,
} from './model.js';

const flat = (points, height = 0) => new Float32Array(points + 1).fill(height);

describe('losses', () => {
    test('free space is 32.45 dB at 1 km and 1 MHz, and 20 dB more per tenfold', () => {
        expect(freeSpaceLoss(1000, 1)).toBeCloseTo(32.45, 2);
        expect(freeSpaceLoss(10000, 100)).toBeCloseTo(92.45, 2);
        expect(freeSpaceLoss(0, 100)).toBe(0);
    });

    test('plane earth grows 40 dB per tenfold, and less with higher antennas', () => {
        expect(planeEarthLoss(10000, 10, 10)).toBeCloseTo(120, 6);
        expect(planeEarthLoss(100000, 10, 10) - planeEarthLoss(10000, 10, 10)).toBeCloseTo(40, 6);
        // Below a hand's height an antenna is taken as a hand's height.
        expect(planeEarthLoss(10000, 0, 0.5)).toBeCloseTo(160, 6);
    });

    test('a knife edge on the ray loses 6 dB, far below it nothing, above it more', () => {
        expect(knifeEdgeLoss(0)).toBeCloseTo(6.03, 1);
        expect(knifeEdgeLoss(-1)).toBe(0);
        expect(knifeEdgeLoss(-Infinity)).toBe(0);
        // P.526's curve: about 13 dB at v = 1, about 24 dB at v = 4.
        expect(knifeEdgeLoss(1)).toBeCloseTo(13.5, 0);
        expect(knifeEdgeLoss(4)).toBeGreaterThan(24);
        expect(knifeEdgeLoss(4)).toBeLessThan(26);
    });

    test('the radio horizon of a 100 m mast and a person is about 46 km', () => {
        // 4.12 km * (sqrt(100) + sqrt(1.5)).
        expect(radioHorizon(100, 1.5) / 1000).toBeCloseTo(46.2, 0);
    });
});

describe('diffraction', () => {
    test('high antennas over a short flat path lose nothing', () => {
        expect(diffractionLoss(flat(20), 20, 100, 30, 30, 146)).toBe(0);
    });

    test('a ridge across the path loses much, and more at a higher frequency', () => {
        const heights = flat(20);
        heights[10] = 200;
        const vhf = diffractionLoss(heights, 20, 500, 10, 10, 146);
        const uhf = diffractionLoss(heights, 20, 500, 10, 10, 446);
        expect(vhf).toBeGreaterThan(25);
        expect(uhf).toBeGreaterThan(vhf + 3);
    });

    test('a ridge below the ray between two hilltops loses nothing', () => {
        const heights = flat(20);
        heights[0] = 500;
        heights[20] = 500;
        heights[10] = 200;
        expect(diffractionLoss(heights, 20, 500, 10, 10, 146)).toBe(0);
    });

    test('the curve of the earth is in the way far past the horizon', () => {
        // Two people 60 km apart over the sea: the horizon of both is about 10 km.
        const near = diffractionLoss(flat(50), 50, 100, 1.5, 1.5, 146);
        const far = diffractionLoss(flat(200), 200, 300, 1.5, 1.5, 146);
        expect(far).toBeGreaterThan(near + 8);
        expect(far).toBeGreaterThan(20);
    });

    test('a path is as lossy one way as the other', () => {
        const heights = flat(30);
        heights[7] = 150;
        heights[22] = 90;
        const reversed = Float32Array.from(heights).reverse();
        expect(diffractionLoss(heights, 30, 400, 20, 2, 446))
            .toBeCloseTo(diffractionLoss(reversed, 30, 400, 2, 20, 446), 3);
    });

    test('the loss of a flat path is free space or plane earth, and the diffraction', () => {
        const heights = flat(20, 300);
        expect(pathLoss(heights, 20, 500, 10, 10, 146)).toBeCloseTo(
            Math.max(freeSpaceLoss(10000, 146), planeEarthLoss(10000, 10, 10))
            + diffractionLoss(heights, 20, 500, 10, 10, 146), 6);
    });

    test('an antenna on a hill is as high as the hill over the ground of the path', () => {
        expect(effectiveHeight(2, 500, 100)).toBe(402);
        // In a hollow it is still as high as it is above its own ground.
        expect(effectiveHeight(2, 100, 500)).toBe(2);
        // A person on a 500 m hill reaches a person on the plain with far less loss than from the plain.
        const hill = flat(40);
        hill[0] = 500;
        hill[1] = 250;
        expect(pathLoss(hill, 40, 500, 2, 2, 146)).toBeLessThan(pathLoss(flat(40), 40, 500, 2, 2, 146) - 30);
    });
});

const LINK = {mhz: 146, watts: 5, feedLoss: 0, height: 10, gain: 3, otherHeight: 1.5, otherGain: 0, otherWatts: 5, sensitivity: -110};

describe('the link', () => {
    test('5 W is 37 dBm: the loss allowed is what is sent less what must arrive', () => {
        const budget = linkBudget(LINK);
        expect(budget.out).toBeCloseTo(36.99 + 3 + 110, 1);
        expect(budget.back).toBeCloseTo(budget.out, 6);
    });

    test('a place is strong, weak, heard one way, or nothing', () => {
        const budget = linkBudget({...LINK, watts: 50, otherWatts: 0.5});
        // 50 W reaches 20 dB further than 0.5 W answers.
        expect(linkClass(budget, budget.back - 10)).toBe(STRONG);
        expect(linkClass(budget, budget.back - 9)).toBe(WEAK);
        expect(linkClass(budget, budget.back + 1)).toBe(THEY_HEAR);
        expect(linkClass(budget, budget.out + 1)).toBe(NONE);
        const quiet = linkBudget({...LINK, watts: 0.5, otherWatts: 50});
        expect(linkClass(quiet, quiet.out + 1)).toBe(YOU_HEAR);
    });
});

describe('the ground', () => {
    const terrain = {west: -1, south: -1, step: 0.01, nx: 201, ny: 201, values: new Float32Array(201 * 201)};
    // The ground climbs to the east: as many meters as hundredths of a degree from the west edge.
    for (let j = 0; j < 201; j++) for (let i = 0; i < 201; i++) terrain.values[j * 201 + i] = i;

    test('is read between the samples, and as the edge beyond them', () => {
        const ground = groundOf(terrain, {lon: 0, lat: 0});
        expect(ground(0, 0)).toBeCloseTo(100, 3);
        expect(ground(111320 * 0.005, 5000)).toBeCloseTo(100.5, 3);
        expect(ground(1e9, 0)).toBeCloseTo(200, 3);
        expect(groundOf(null, {lon: 0, lat: 0})(500, 500)).toBe(0);
    });

    test('bounds around a place are wider in longitude away from the equator', () => {
        const [west, south, east, north] = boundsAround(10, 60, 111320);
        expect(north - south).toBeCloseTo(2, 6);
        expect(east - west).toBeCloseTo(4, 3);
    });
});

describe('coverage', () => {
    const origin = {lon: 0, lat: 0};
    const frame = coverageFrame(20000, 40);
    const budget = linkBudget(LINK);

    test('over flat ground is a disc: strong near, nothing past the radius', () => {
        const values = coverageRows({terrain: null, origin, frame, budget}, 0, frame.ny);
        const at = (i, j) => values[j * frame.nx + i];
        expect(at(20, 20)).toBe(STRONG);
        expect(at(0, 0)).toBe(NONE);
        // The same a cell east as a cell west, north as south.
        for (let j = 0; j < frame.ny; j++) {
            for (let i = 0; i < frame.nx; i++) {
                expect(at(i, j)).toBe(at(frame.nx - 1 - i, j));
                expect(at(i, j)).toBe(at(i, frame.ny - 1 - j));
            }
        }
    });

    test('a ridge to the east shadows the east, and not the west', () => {
        // A wall 400 m high, 5 km east of the transmitter, north to south.
        const nx = 401, step = 0.001;
        const terrain = {west: -0.2, south: -0.2, step, nx, ny: nx, values: new Float32Array(nx * nx)};
        const wall = Math.round((0.2 + 5000 / 111320) / step);
        for (let j = 0; j < nx; j++) terrain.values[j * nx + wall] = 400;
        const values = coverageRows({terrain, origin, frame, budget}, 0, frame.ny);
        const row = 20 * frame.nx;
        // 8.5 km east (behind the wall) against 8.5 km west.
        expect(values[row + 28]).toBe(NONE);
        expect(values[row + 11]).toBeGreaterThanOrEqual(WEAK);
    });

    test('rows calculated apart are the rows calculated together', () => {
        const inputs = {terrain: null, origin, frame, budget};
        const whole = coverageRows(inputs, 0, frame.ny);
        const part = coverageRows(inputs, 10, 20);
        expect(Array.from(part)).toEqual(Array.from(whole.slice(10 * frame.nx, 20 * frame.nx)));
    });

    test('its summary is the share of the circle, and the farthest answer', () => {
        const values = coverageRows({terrain: null, origin, frame, budget}, 0, frame.ny);
        const summary = coverageSummary({...frame, values});
        expect(summary.shares.reduce((a, b) => a + b, 0)).toBeCloseTo(1, 6);
        expect(summary.shares[STRONG]).toBeGreaterThan(0);
        expect(summary.farthest).toBeGreaterThan(1000);
        expect(summary.farthest).toBeLessThanOrEqual(frame.radius);
    });
});
