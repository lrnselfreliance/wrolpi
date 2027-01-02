import {
    boundsAround, coarsestSpacing, coverageFrame, coverageRows, coverageSummary, freeSpaceLoss, groundOf, linkBudget, linkClass,
    LOWEST_ANTENNA, LOWEST_MHZ, NONE, pathLoss, radioHorizon, RELIABILITIES, reliabilityOptions, STRONG, terrainSpacing, THEY_HEAR, WEAK,
    YOU_HEAR,
} from './model.js';
import {itm} from './itm.js';

const flat = (points, height = 0) => new Float32Array(points + 1).fill(height);

describe('the loss of a path', () => {
    test('free space is 32.45 dB at 1 km and 1 MHz, and 20 dB more per tenfold', () => {
        expect(freeSpaceLoss(1000, 1)).toBeCloseTo(32.45, 2);
        expect(freeSpaceLoss(10000, 100)).toBeCloseTo(92.45, 2);
        expect(freeSpaceLoss(0, 100)).toBe(0);
    });

    test('the radio horizon of a 100 m mast and a person is about 46 km', () => {
        // 4.12 km * (sqrt(100) + sqrt(1.5)).
        expect(radioHorizon(100, 1.5) / 1000).toBeCloseTo(46.2, 0);
    });

    test('is what the Irregular Terrain Model gives', () => {
        const heights = flat(100, 300);
        heights[50] = 500;
        expect(pathLoss(heights, 100, 200, 10, 2, 146.52)).toBe(itm(heights, 100, 200, 10, 2, 146.52));
    });

    test('grows with distance, and a ridge in the way adds to it', () => {
        const near = pathLoss(flat(50), 50, 100, 2, 2, 146.52);
        const far = pathLoss(flat(200), 200, 100, 2, 2, 146.52);
        expect(far).toBeGreaterThan(near + 15);
        const ridge = flat(200);
        for (let i = 95; i <= 105; i++) ridge[i] = 300;
        expect(pathLoss(ridge, 200, 100, 2, 2, 146.52)).toBeGreaterThan(far + 5);
    });

    test('an antenna on a hill reaches the plain with far less loss than from the plain', () => {
        const hill = flat(200);
        for (let i = 0; i < 5; i++) hill[i] = 500 - 100 * i;
        expect(pathLoss(hill, 200, 100, 2, 2, 146.52)).toBeLessThan(pathLoss(flat(200), 200, 100, 2, 2, 146.52) - 20);
    });

    test('is never much less than free space, whatever the ground', () => {
        const valley = flat(100);
        valley[0] = 2000;
        valley[100] = 2000;
        expect(pathLoss(valley, 100, 100, 30, 30, 446)).toBeGreaterThan(freeSpaceLoss(10000, 446) - 6.001);
    });

    test('takes the nearest the model allows of an antenna or a frequency past its limits', () => {
        const heights = flat(50);
        expect(pathLoss(heights, 50, 100, 0, 2, 146.52)).toBe(pathLoss(heights, 50, 100, LOWEST_ANTENNA, 2, 146.52));
        expect(pathLoss(heights, 50, 100, 2, 2, 5)).toBe(pathLoss(heights, 50, 100, 2, 2, LOWEST_MHZ));
        expect(Number.isFinite(pathLoss(heights, 50, 100, 0, 0, 1))).toBe(true);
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

describe('reliability', () => {
    const ground = Float64Array.from({length: 201}, (_, i) => 300 + 80 * Math.sin(i / 9));
    const loss = (percent) => pathLoss(ground, 200, 100, 10, 2, 146.52, reliabilityOptions(percent));

    test('the median is what the model gives when nothing is asked', () => {
        // To a thousandth of a dB: the model's own median is of a deviate it only approximates as zero.
        expect(loss(50)).toBeCloseTo(pathLoss(ground, 200, 100, 10, 2, 146.52), 3);
        expect(loss()).toBe(loss(50));
    });

    test('a surer link is a path taken to lose more, each step more than the last', () => {
        const losses = RELIABILITIES.map(loss);
        for (let i = 1; i < losses.length; i++) expect(losses[i]).toBeGreaterThan(losses[i - 1]);
        expect(loss(90) - loss(50)).toBeGreaterThan(3);
        expect(loss(99) - loss(50)).toBeLessThan(40);
    });

    test('a link asked to be surer reaches fewer places', () => {
        const frame = coverageFrame(20000, 30);
        const covered = (reliability) => coverageSummary({...frame, values: coverageRows(
            {terrain: null, origin: {lon: 0, lat: 0}, frame, budget: linkBudget({...LINK, reliability})}, 0, frame.ny)});
        const median = covered(50), sure = covered(95);
        expect(sure.shares[NONE]).toBeGreaterThan(median.shares[NONE]);
        expect(sure.farthest).toBeLessThan(median.farthest);
        // Without a reliability the link is the median.
        expect(covered(undefined).shares).toEqual(median.shares);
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

    test('its samples are nearer each other east to west away from the equator', () => {
        expect(terrainSpacing(terrain, 0)).toBeCloseTo(1113.2, 1);
        expect(terrainSpacing(terrain, 60)).toBeCloseTo(556.6, 1);
        expect(coarsestSpacing(terrain)).toBeCloseTo(1113.2, 1);
        expect(terrainSpacing(null, 60)).toBe(Infinity);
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

    test('no path east steps over a wall one sample wide, far from the equator', () => {
        // At 60 degrees the samples are 56 m apart east to west and 111 m north to south.  A profile
        // whose points were 111 m apart would step over a wall 56 m wide on some paths east, and
        // those places would be reached through it.
        const nx = 801, step = 0.001, lat = 60;
        const blank = () => ({west: -0.4, south: lat - 0.4, step, nx, ny: nx, values: new Float32Array(nx * nx)});
        const walled = blank();
        // 5 km east of the transmitter, one sample wide, 600 m high, north to south.
        const column = Math.round((0.4 + 5000 / (111320 * 0.5)) / step);
        for (let j = 0; j < nx; j++) walled.values[j * nx + column] = 600;
        const origin60 = {lon: 0, lat};
        const behind = coverageRows({terrain: walled, origin: origin60, frame, budget}, 0, frame.ny);
        const open = coverageRows({terrain: blank(), origin: origin60, frame, budget}, 0, frame.ny);
        // The cells 6.5 km east: reached over open ground, and none of them through the wall.
        const east = (values) => Array.from({length: frame.ny}, (_, j) => values[j * frame.nx + 26]);
        expect(east(open).filter((v) => v >= WEAK).length).toBeGreaterThan(10);
        expect(east(behind).every((v) => v === NONE)).toBe(true);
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
