import {
    computeDeltaH, freeSpaceLoss, fresnelIntegral, inverseComplementaryCumulativeDistributionFunction, itm, ITM_DEFAULTS,
    itmDetails, MODE_DIFFRACTION, MODE_LINE_OF_SIGHT, MODE_TROPOSCATTER, WARN_FREQUENCY, WARN_PATH_DISTANCE_TOO_SMALL_2,
    WARN_TX_TERMINAL_HEIGHT,
} from './itm.js';
import vectors from './itm.vectors.json';

// The vectors are the original's answers (radio-research/make_vectors.mjs): NTIA's own test
// vectors, and made-up paths through NTIA's C++.  Both print two decimals.
const ROUNDING = 0.0051;
const run = (v) => itm(Float64Array.from(v.heights), v.heights.length - 1, v.spacing, v.hTx, v.hRx, v.mhz, v.options);

describe('the translation gives what the original gives', () => {
    test('on NTIA\'s own test vectors', () => {
        expect(vectors.ntia).toHaveLength(5);
        for (const v of vectors.ntia) expect(Math.abs(run(v) - v.loss)).toBeLessThan(ROUNDING);
    });

    test('on paths of every kind: the loss, how the signal arrives, and the warnings', () => {
        expect(vectors.original.length).toBeGreaterThanOrEqual(80);
        for (const v of vectors.original) {
            const loss = run(v);
            expect(Math.abs(loss - v.loss)).toBeLessThan(ROUNDING);
            expect(itmDetails.mode).toBe(v.mode);
            expect(itmDetails.warnings).toBe(v.warnings);
        }
    });

    test('the vectors reach every way a signal arrives, every climate and mode of variability', () => {
        const seen = (key) => new Set(vectors.original.map(key));
        expect(seen((v) => v.mode)).toEqual(new Set([MODE_LINE_OF_SIGHT, MODE_DIFFRACTION, MODE_TROPOSCATTER]));
        expect(seen((v) => v.options.climate).size).toBe(7);
        expect(seen((v) => v.options.polarization).size).toBe(2);
        expect(seen((v) => v.options.mdvar).size).toBeGreaterThanOrEqual(6);
    });
});

describe('its parts', () => {
    test('free space is 32.45 dB at 1 km and 1 MHz', () => {
        expect(freeSpaceLoss(1000, 1)).toBeCloseTo(32.45, 6);
        expect(freeSpaceLoss(10000, 100)).toBeCloseTo(92.45, 6);
    });

    test('a knife edge on the ray loses 6 dB, and more above it', () => {
        expect(fresnelIntegral(0)).toBeCloseTo(6.02, 6);
        expect(fresnelIntegral(1)).toBeCloseTo(13.86, 2);
        expect(fresnelIntegral(16)).toBeCloseTo(12.953 + 10 * Math.log10(16), 6);
    });

    test('half the time is the median, and a tenth 1.28 deviations above it', () => {
        expect(inverseComplementaryCumulativeDistributionFunction(0.5)).toBeCloseTo(0, 3);
        expect(inverseComplementaryCumulativeDistributionFunction(0.1)).toBeCloseTo(1.2816, 2);
        expect(inverseComplementaryCumulativeDistributionFunction(0.9)).toBeCloseTo(-1.2816, 2);
    });

    test('flat ground has no irregularity, and a slope none either', () => {
        const flat = new Float64Array(101).fill(300);
        expect(computeDeltaH(flat, 100, 100, 0, 10000)).toBe(0);
        const slope = Float64Array.from({length: 101}, (_, i) => 5 * i);
        expect(computeDeltaH(slope, 100, 100, 0, 10000)).toBeCloseTo(0, 6);
        const rough = Float64Array.from({length: 101}, (_, i) => (i % 2) * 50);
        expect(computeDeltaH(rough, 100, 100, 0, 10000)).toBeGreaterThan(40);
    });
});

describe('what it says of a path', () => {
    const flat = (points, height = 0) => new Float64Array(points + 1).fill(height);

    test('a short path between high antennas loses about what free space does', () => {
        const loss = itm(flat(50), 50, 100, 30, 30, 146.52);
        expect(Math.abs(loss - freeSpaceLoss(5000, 146.52))).toBeLessThan(6);
        expect(itmDetails.mode).toBe(MODE_LINE_OF_SIGHT);
    });

    test('a ridge in the way loses more, and more yet at a higher frequency', () => {
        const ridge = flat(100);
        for (let i = 45; i <= 55; i++) ridge[i] = 400 - 40 * Math.abs(i - 50);
        const vhf = itm(ridge, 100, 200, 10, 2, 146.52);
        const uhf = itm(ridge, 100, 200, 10, 2, 906.875);
        expect(vhf).toBeGreaterThan(itm(flat(100), 100, 200, 10, 2, 146.52) + 5);
        expect(uhf - freeSpaceLoss(20000, 906.875)).toBeGreaterThan(vhf - freeSpaceLoss(20000, 146.52));
    });

    test('a path is as lossy one way as the other', () => {
        const ground = Float64Array.from({length: 81}, (_, i) => 200 + 150 * Math.sin(i / 7) + 2 * i);
        const back = Float64Array.from(ground).reverse();
        expect(itm(ground, 80, 250, 20, 2, 446)).toBeCloseTo(itm(back, 80, 250, 2, 20, 446), 6);
    });

    test('most of the time and places is worse than the median', () => {
        const ground = Float64Array.from({length: 201}, (_, i) => 300 + 80 * Math.sin(i / 9));
        const median = itm(ground, 200, 250, 10, 2, 146.52);
        const sure = itm(ground, 200, 250, 10, 2, 146.52, {...ITM_DEFAULTS, mdvar: 3, time: 95, location: 95, situation: 95});
        expect(sure).toBeGreaterThan(median + 5);
    });

    test('says when an input is near its limits, and gives no number past them', () => {
        expect(itm(flat(50), 50, 100, 0.6, 2, 30)).not.toBeNaN();
        expect(itmDetails.warnings & WARN_TX_TERMINAL_HEIGHT).toBeTruthy();
        expect(itmDetails.warnings & WARN_FREQUENCY).toBeTruthy();
        itm(flat(5), 5, 100, 2, 2, 146.52);
        expect(itmDetails.warnings & WARN_PATH_DISTANCE_TOO_SMALL_2).toBeTruthy();
        expect(itm(flat(50), 50, 100, 0.4, 2, 146.52)).toBeNaN();
        expect(itm(flat(50), 50, 100, 2, 4000, 146.52)).toBeNaN();
        expect(itm(flat(50), 50, 100, 2, 2, 19)).toBeNaN();
        expect(itm(flat(50), 50, 100, 2, 2, 146.52, {...ITM_DEFAULTS, climate: 8})).toBeNaN();
        expect(itm(flat(50), 50, 100, 2, 2, 146.52, {...ITM_DEFAULTS, time: 100})).toBeNaN();
    });
});
