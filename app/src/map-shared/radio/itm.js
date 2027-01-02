// The Irregular Terrain Model (ITM, Longley-Rice) of the Institute for Telecommunication Sciences,
// point to point: the loss of a radio path over a terrain profile, 20 MHz to 20 GHz.
//
// A translation to JavaScript of NTIA's reference implementation, version 1.4
// (https://github.com/NTIA/itm), function for function, changed only in how a profile is passed
// (the ground's heights, how many intervals, and how far apart, instead of one "pfl" array).
// The original was developed by employees of the National Telecommunications and Information
// Administration (NTIA), an agency of the United States Government, and is not subject to copyright
// protection within the United States (17 U.S.C. 105).  It is provided "as is", with no warranty.
// itm.test.js holds this translation to NTIA's own test vectors and to what the original gives.
//
// Shared by the app's map viewer and its workers: no imports from the app, no dependencies.
// The references in brackets are the original's.

const THIRD = 1.0 / 3.0;
const SQRT2 = Math.sqrt(2);
const A_0_METER = 6370e3;
const A_9000_METER = 9000e3;

export const POLARIZATION_HORIZONTAL = 0;
export const POLARIZATION_VERTICAL = 1;
export const CLIMATE_CONTINENTAL_TEMPERATE = 5;
// How ITM says the signal arrives.
export const MODE_LINE_OF_SIGHT = 1;
export const MODE_DIFFRACTION = 2;
export const MODE_TROPOSCATTER = 3;
// The modes of variability; +10 leaves out location variability, +20 direct situation variability.
const SINGLE_MESSAGE_MODE = 0;
const ACCIDENTAL_MODE = 1;
const MOBILE_MODE = 2;

// The warnings, as the original flags them.
export const WARN_TX_TERMINAL_HEIGHT = 0x0001;
export const WARN_RX_TERMINAL_HEIGHT = 0x0002;
export const WARN_FREQUENCY = 0x0004;
export const WARN_PATH_DISTANCE_TOO_BIG_1 = 0x0008;
export const WARN_PATH_DISTANCE_TOO_BIG_2 = 0x0010;
export const WARN_PATH_DISTANCE_TOO_SMALL_1 = 0x0020;
export const WARN_PATH_DISTANCE_TOO_SMALL_2 = 0x0040;
export const WARN_TX_HORIZON_ANGLE = 0x0080;
export const WARN_RX_HORIZON_ANGLE = 0x0100;
export const WARN_TX_HORIZON_DISTANCE_1 = 0x0200;
export const WARN_RX_HORIZON_DISTANCE_1 = 0x0400;
export const WARN_TX_HORIZON_DISTANCE_2 = 0x0800;
export const WARN_RX_HORIZON_DISTANCE_2 = 0x1000;
export const WARN_EXTREME_VARIABILITIES = 0x2000;
export const WARN_SURFACE_REFRACTIVITY = 0x4000;

// What ITM is asked besides the path: the median of time, location and situation, over average
// ground in a continental temperate climate, vertically polarized.
export const ITM_DEFAULTS = {
    climate: CLIMATE_CONTINENTAL_TEMPERATE, // 1 to 7
    n0: 301, // surface refractivity reduced to sea level, N-units
    polarization: POLARIZATION_VERTICAL,
    epsilon: 15, // relative permittivity of the ground
    sigma: 0.005, // conductivity of the ground, S/m
    mdvar: 12, // mobile mode, without location variability
    time: 50, // percent
    location: 50,
    situation: 50,
};

const dim = (x, y) => (x > y ? x - y : 0);
const log10 = Math.log10;

// The line fitted (least squares) to the ground `z` (`np` intervals `xi` apart) between `dStart` and
// `dEnd`: its heights at the two ends of the whole profile, into `fit`.
function linearLeastSquaresFit(z, np, xi, dStart, dEnd, fit) {
    let iStart = Math.trunc(dim(dStart / xi, 0.0));
    let iEnd = np - Math.trunc(dim(np, dEnd / xi));

    if (iEnd <= iStart) {
        iStart = Math.trunc(dim(iStart, 1.0));
        iEnd = np - Math.trunc(dim(np, iEnd + 1.0));
    }

    const xLength = iEnd - iStart;
    let midShiftedIndex = -0.5 * xLength;
    const midShiftedEnd = iEnd + midShiftedIndex;

    let sumY = 0.5 * (z[iStart] + z[iEnd]);
    let scaledSumY = 0.5 * (z[iStart] - z[iEnd]) * midShiftedIndex;

    for (let i = 2; i <= xLength; i++) {
        iStart++;
        midShiftedIndex++;
        sumY += z[iStart];
        scaledSumY += z[iStart] * midShiftedIndex;
    }

    sumY = sumY / xLength;
    scaledSumY = scaledSumY * 12.0 / ((xLength * xLength + 2.0) * xLength);

    fit[0] = sumY - scaledSumY * midShiftedEnd;
    fit[1] = sumY + scaledSumY * (np - midShiftedEnd);
}

const deltaHProfile = new Float64Array(247);
const deltaHDiffs = new Float64Array(247);
const deltaHFit = new Float64Array(2);

// The terrain irregularity parameter, delta h (m), of the ground between `dStart` and `dEnd`.
export function computeDeltaH(z, np, xi, dStart, dEnd) {
    const s = deltaHProfile;
    let xStart = dStart / xi; // index to start considering terrain points
    let xEnd = dEnd / xi; // index to stop considering terrain points

    // if there are less than 2 terrain points, delta h = 0
    if (xEnd - xStart < 2.0) return 0;

    let p10 = Math.trunc(0.1 * (xEnd - xStart + 8.0));
    p10 = Math.min(Math.max(4, p10), 25); // 10% index
    const n = 10 * p10 - 5;
    const p90 = n - p10; // 90% index

    const npS = n - 1;
    xEnd = (xEnd - xStart) / npS;
    let i = Math.trunc(xStart);
    xStart -= i + 1.0;

    for (let j = 0; j < n; j++) {
        while (xStart > 0.0 && (i + 1) < np) {
            xStart--;
            i++;
        }
        s[j] = z[i + 1] + (z[i + 1] - z[i]) * xStart;
        xStart += xEnd;
    }

    linearLeastSquaresFit(s, npS, 1.0, 0.0, npS, deltaHFit);
    let fitY1 = deltaHFit[0];
    const slope = (deltaHFit[1] - fitY1) / npS;

    // the difference between the fitted line and the ground
    const diffs = deltaHDiffs.subarray(0, n);
    for (let j = 0; j < n; j++) {
        diffs[j] = s[j] - fitY1;
        fitY1 += slope;
    }
    // Sorted from the least: the original takes the p10-th and p90-th from the greatest.
    diffs.sort();
    const q10 = diffs[n - p10];
    const q90 = diffs[n - 1 - p90];
    const deltaHD = q10 - q90;

    // [ERL 79-ITS 67, Eqn 3], inverted
    return deltaHD / (1.0 - 0.8 * Math.exp(-(dEnd - dStart) / 50e3));
}

// The horizons of antennas `h[0]` and `h[1]` high at the ends of the profile: the angles
// (`thetaHzn`) and distances (`dHzn`) of what each sees highest.
function findHorizons(z, np, xi, aE, h, thetaHzn, dHzn) {
    const d = np * xi;

    const zTx = z[0] + h[0];
    const zRx = z[np] + h[1];

    // the terminal horizon angles as if the terminals are line-of-sight [TN101, Eq 6.15]
    thetaHzn[0] = (zRx - zTx) / d - d / (2 * aE);
    thetaHzn[1] = -(zRx - zTx) / d - d / (2 * aE);

    dHzn[0] = d;
    dHzn[1] = d;

    let dTx = 0.0;
    let dRx = d;

    for (let i = 1; i < np; i++) {
        dTx = dTx + xi;
        dRx = dRx - xi;

        const thetaTx = (z[i] - zTx) / dTx - dTx / (2 * aE);
        const thetaRx = -(zRx - z[i]) / dRx - dRx / (2 * aE);

        if (thetaTx > thetaHzn[0]) {
            thetaHzn[0] = thetaTx;
            dHzn[0] = dTx;
        }
        if (thetaRx > thetaHzn[1]) {
            thetaHzn[1] = thetaRx;
            dHzn[1] = dRx;
        }
    }
}

const quickFit = new Float64Array(2);

// What ITM takes of a profile: the horizons, the effective heights of the antennas (`hE`), and the
// terrain irregularity (returned).
function quickPfl(z, np, xi, gammaE, h, thetaHzn, dHzn, hE) {
    const d = np * xi;
    const aE = 1 / gammaE; // effective earth radius

    findHorizons(z, np, xi, aE, h, thetaHzn, dHzn);

    // "consideration of terrain elevations should begin at a point about 15 times the tower height"
    //      - [Hufford, 1982] Page 25
    const dStart = Math.min(15.0 * h[0], 0.1 * dHzn[0]);
    const dEnd = d - Math.min(15.0 * h[1], 0.1 * dHzn[1]);

    const deltaH = computeDeltaH(z, np, xi, dStart, dEnd);

    if (dHzn[0] + dHzn[1] > 1.5 * d) {
        // The combined horizon distance is at least 50% larger than the total path distance
        //  -> so we are well within the line-of-sight range
        linearLeastSquaresFit(z, np, xi, dStart, dEnd, quickFit);

        hE[0] = h[0] + dim(z[0], quickFit[0]);
        hE[1] = h[1] + dim(z[np], quickFit[1]);

        for (let i = 0; i < 2; i++) {
            dHzn[i] = Math.sqrt(2.0 * hE[i] * aE) * Math.exp(-0.07 * Math.sqrt(deltaH / Math.max(hE[i], 5.0)));
        }

        const combinedHorizons = dHzn[0] + dHzn[1];
        if (combinedHorizons <= d) {
            const q = (d / combinedHorizons) ** 2;

            for (let i = 0; i < 2; i++) {
                hE[i] = hE[i] * q;
                dHzn[i] = Math.sqrt(2.0 * hE[i] * aE) * Math.exp(-0.07 * Math.sqrt(deltaH / Math.max(hE[i], 5.0)));
            }
        }

        for (let i = 0; i < 2; i++) {
            const q = Math.sqrt(2.0 * hE[i] * aE);
            thetaHzn[i] = (0.65 * deltaH * (q / dHzn[i] - 1.0) - 2.0 * hE[i]) / q;
        }
    } else {
        linearLeastSquaresFit(z, np, xi, dStart, 0.9 * dHzn[0], quickFit);
        hE[0] = h[0] + dim(z[0], quickFit[0]);

        linearLeastSquaresFit(z, np, xi, d - 0.9 * dHzn[1], dEnd, quickFit);
        hE[1] = h[1] + dim(z[np], quickFit[1]);
    }

    return deltaH;
}

export function freeSpaceLoss(dMeter, fMhz) {
    return 32.45 + 20.0 * log10(fMhz) + 20.0 * log10(dMeter / 1000.0);
}

// [ERL 79-ITS 67, Eqn 3], with distance in meters instead of kilometers
function terrainRoughness(dMeter, deltaH) {
    return deltaH * (1.0 - 0.8 * Math.exp(-dMeter / 50e3));
}

// "RMS deviation of terrain and terrain clutter within the limits of the first Fresnel zone in the
// dominant reflecting plane" [ERL 79-ITS 67, Eqn 3.6a]
function sigmaHFunction(deltaH) {
    return 0.78 * deltaH * Math.exp(-0.5 * deltaH ** 0.25);
}

// The loss (dB) of a knife edge; `v2` is v squared, so 5.76 compares v to 2.4.
export function fresnelIntegral(v2) {
    if (v2 < 5.76) return 6.02 + 9.11 * Math.sqrt(v2) - 1.27 * v2; // [TN101v2, Eqn III.24b]
    return 12.953 + 10 * log10(v2); // [TN101v2, Eqn III.24c]
}

function knifeEdgeDiffraction(dMeter, fMhz, aE, thetaLos, dHzn) {
    const dMl = dHzn[0] + dHzn[1]; // Maximum line-of-sight distance for actual path
    const thetaNlos = dMeter / aE - thetaLos; // Angular distance of diffraction region [Algorithm, Eqn 4.12]
    const dNlos = dMeter - dMl; // Diffraction distance, in meters

    // 1 / (4 pi) = 0.0795775 [TN101, Eqn I.7]
    const v1 = 0.0795775 * (fMhz / 47.7) * thetaNlos ** 2 * dHzn[0] * dNlos / (dNlos + dHzn[0]);
    const v2 = 0.0795775 * (fMhz / 47.7) * thetaNlos ** 2 * dHzn[1] * dNlos / (dNlos + dHzn[1]);

    return fresnelIntegral(v1) + fresnelIntegral(v2); // [TN101, Eqn I.1]
}

function heightFunction(xKm, K) {
    let w;
    let result;
    if (xKm < 200.0) {
        w = -Math.log(K);

        if (K < 1e-5 || xKm * w ** 3 > 5495.0) {
            result = -117.0;

            if (xKm > 1.0) result = 17.372 * Math.log(xKm) + result;
        } else {
            result = 2.5e-5 * xKm ** 2 / K - 8.686 * w - 15.0;
        }
    } else {
        result = 0.05751 * xKm - 4.343 * Math.log(xKm);

        if (xKm < 2000) {
            w = 0.0134 * xKm * Math.exp(-0.005 * xKm);
            result = (1.0 - w) * result + w * (17.372 * Math.log(xKm) - 117.0);
        }
    }

    return result;
}

const seA = new Float64Array(3);
const seD = new Float64Array(3);
const seK = new Float64Array(3);
const seB0 = new Float64Array(3);
const seX = new Float64Array(3);
const seC0 = new Float64Array(3);

// The loss (dB) of diffraction around a smooth earth, by Vogler's three-radii method; `zgAbs` is the
// magnitude of the ground's impedance.
function smoothEarthDiffraction(dMeter, fMhz, aE, thetaLos, dHzn, hE, zgAbs) {
    const thetaNlos = dMeter / aE - thetaLos; // [Algorithm, Eqn 4.12]
    const dMl = dHzn[0] + dHzn[1]; // Maximum line-of-sight distance for actual path

    // compute 3 radii
    seA[0] = (dMeter - dMl) / (dMeter / aE - thetaLos); // which is aE when thetaLos = dMl / aE
    seA[1] = 0.5 * dHzn[0] ** 2 / hE[0]; // [Vogler 1964, Eqn 3] re-arranged
    seA[2] = 0.5 * dHzn[1] ** 2 / hE[1];

    seD[0] = (seA[0] * thetaNlos) / 1000.0; // angular distance of the "diffraction path"
    seD[1] = dHzn[0] / 1000.0;
    seD[2] = dHzn[1] / 1000.0;

    for (let i = 0; i < 3; i++) {
        // C_0 = (4 / 3k) ^ (1 / 3) [Vogler 1964, Eqn 2]
        seC0[i] = ((4.0 / 3.0) * A_0_METER / seA[i]) ** THIRD;

        // [Vogler 1964, Eqn 6a / 7a]
        seK[i] = 0.017778 * seC0[i] * fMhz ** -THIRD / zgAbs;

        // [Vogler 1964, Fig 4]
        seB0[i] = 1.607 - seK[i];
    }

    // compute x__km for each radius [Vogler 1964, Eqn 2]
    seX[1] = seB0[1] * seC0[1] ** 2 * fMhz ** THIRD * seD[1];
    seX[2] = seB0[2] * seC0[2] ** 2 * fMhz ** THIRD * seD[2];
    seX[0] = seB0[0] * seC0[0] ** 2 * fMhz ** THIRD * seD[0] + seX[1] + seX[2];

    // compute height gain functions
    const f1 = heightFunction(seX[1], seK[1]);
    const f2 = heightFunction(seX[2], seK[2]);

    // compute distance function
    const gX = 0.05751 * seX[0] - 10.0 * log10(seX[0]); // [TN101, Eqn 8.4] & [Vogler 1964, Eqn 13]

    return gX - f1 - f2 - 20; // [Algorithm, Eqn 4.20] & [Vogler 1964]
}

function diffractionLoss(dMeter, dHzn, hE, zgAbs, aE, deltaH, h, thetaLos, dSml, fMhz) {
    const aK = knifeEdgeDiffraction(dMeter, fMhz, aE, thetaLos, dHzn);
    const aSe = smoothEarthDiffraction(dMeter, fMhz, aE, thetaLos, dHzn, hE, zgAbs);

    // Terrain clutter: the roughness term, using dSml, per [ERL 79-ITS 67, page 3-13]
    const deltaHDsml = terrainRoughness(dSml, deltaH);
    const sigmaHD = sigmaHFunction(deltaHDsml);

    // Clutter factor [ERL 79-ITS 67, Eqn 3.38c]
    const aFo = Math.min(15.0, 5 * log10(1.0 + 1e-5 * h[0] * h[1] * fMhz * sigmaHD));

    // Combined diffraction losses: the weighting factor
    const deltaHD = terrainRoughness(dMeter, deltaH);

    let q = h[0] * h[1];
    const qk = hE[0] * hE[1] - q;

    // For low antennas with known path parameters, C ~= 10 [ERL 79-ITS 67, page 3-8]
    // (point-to-point mode, which is all that is here)
    q += 10.0;

    const term1 = Math.sqrt(1.0 + qk / q); // square root term in [ERL 79-ITS 67, Eqn 3.23]

    const dMl = dHzn[0] + dHzn[1]; // Maximum line-of-sight distance for actual path
    q = (term1 + (-thetaLos * aE + dMl) / dMeter) * Math.min(deltaHD * fMhz / 47.7, 6283.2);

    // weighting factor [ERL 17-ITS 67, Eqn 3.23]
    const w = 25.1 / (25.1 + Math.sqrt(q));

    return w * aSe + (1.0 - w) * aK + aFo;
}

function lineOfSightLoss(dMeter, hE, zgRe, zgIm, deltaH, mD, aD0, dSml, fMhz) {
    const deltaHD = terrainRoughness(dMeter, deltaH);
    const sigmaHD = sigmaHFunction(deltaHD);

    // wavenumber, k
    const wn = fMhz / 47.7;

    // [Algorithm, Eqn 4.46]
    const sinPsi = (hE[0] + hE[1]) / Math.sqrt(dMeter ** 2 + (hE[0] + hE[1]) ** 2);

    // [Algorithm, Eqn 4.47]: R_e = (sin psi - Z_g) / (sin psi + Z_g) * exp(...)
    const numRe = sinPsi - zgRe, numIm = -zgIm;
    const denRe = sinPsi + zgRe, denIm = zgIm;
    const den = denRe * denRe + denIm * denIm;
    const scale = Math.exp(-Math.min(10.0, wn * sigmaHD * sinPsi));
    let rRe = (numRe * denRe + numIm * denIm) / den * scale;
    let rIm = (numIm * denRe - numRe * denIm) / den * scale;

    // q = Magnitude of R_e', [Algorithm, Eqn 4.48]
    const q = rRe ** 2 + rIm ** 2;
    if (q < 0.25 || q < sinPsi) {
        const more = Math.sqrt(sinPsi / q);
        rRe *= more;
        rIm *= more;
    }

    // phase difference between rays, [Algorithm, Eqn 4.49]
    let deltaPhi = wn * 2.0 * hE[0] * hE[1] / dMeter;

    // [Algorithm, Eqn 4.50]
    if (deltaPhi > Math.PI / 2.0) deltaPhi = Math.PI - (Math.PI / 2.0) ** 2 / deltaPhi;

    // Two-ray attenuation
    const sumRe = Math.cos(deltaPhi) + rRe, sumIm = -Math.sin(deltaPhi) + rIm;
    const aT = -10 * log10(sumRe ** 2 + sumIm ** 2);

    // Extended diffraction attenuation
    const aD = mD * dMeter + aD0;

    // weighting factor
    const w = 1 / (1 + fMhz * deltaH / Math.max(10e3, dSml));

    return w * aT + (1 - w) * aD;
}

// constants from [Algorithm, 6.9]
const F_A = [133.4, 104.6, 71.8];
const F_B = [0.332e-3, 0.212e-3, 0.157e-3];
const F_C = [-10, -2.5, 5];

function fFunction(td) {
    let i;
    if (td <= 10e3) i = 0; // <= 10 km
    else if (td <= 70e3) i = 1; // 10 km to 70 km
    else i = 2; // > 70 km

    return F_A[i] + F_B[i] * td + F_C[i] * log10(td); // [Algorithm, 6.9]
}

// values from [Algorithm, 6.13]
const H0_A = [25.0, 80.0, 177.0, 395.0, 705.0];
const H0_B = [24.0, 45.0, 68.0, 80.0, 105.0];

function h0Curve(j, r) {
    return 10 * log10(1 + H0_A[j] * (1 / r) ** 4 + H0_B[j] * (1.0 / r) ** 2);
}

function h0Function(r, etaS) {
    etaS = Math.min(Math.max(etaS, 1), 5); // range 1 <= eta_s <= 5
    const i = Math.trunc(etaS); // integer part of eta_s
    const q = etaS - i; // decimal part of eta_s
    let result = h0Curve(i - 1, r);
    if (q !== 0.0) result = (1.0 - q) * result + q * h0Curve(i, r); // interpolate with next curve
    return result;
}

// The frequency gain function of the troposcatter loss last calculated: the original hands it from
// one call to the next.
let troposcatterH0 = -1;

function troposcatterLoss(dMeter, thetaHzn, dHzn, hE, aE, nS, fMhz, thetaLos) {
    let h0;

    // wavenumber, k
    const wn = fMhz / 47.7;

    if (troposcatterH0 > 15.0) { // short-circuit calculations if already greater than 15 dB
        h0 = troposcatterH0;
    } else {
        let ad = dHzn[0] - dHzn[1];
        let rr = hE[1] / hE[0];

        if (ad < 0.0) { // ensure correct frame of reference
            ad = -ad;
            rr = 1.0 / rr;
        }

        const theta = thetaHzn[0] + thetaHzn[1] + dMeter / aE; // angular distance, in radians

        // [TN101, Eqn 9.4a]
        const r1 = 2.0 * wn * theta * hE[0];
        const r2 = 2.0 * wn * theta * hE[1];

        // "If both r_1 and r_2 are less than 0.2 the function A_scat is not defined (or is infinite)"
        // [Algorithm, page 11]
        if (r1 < 0.2 && r2 < 0.2) return 1001;

        let s = (dMeter - ad) / (dMeter + ad); // asymmetry parameter

        // "In all of this, we truncate the values of s and q at 0.1 and 10" [Algorithm, page 16]
        const q = Math.min(Math.max(0.1, rr / s), 10.0); // TN101, Eqn 9.5
        s = Math.max(0.1, s); // TN101, Eqn 9.5

        // height of cross-over, [Algorithm, 4.66] [TN101v1, 9.3b]
        const h0Meter = (dMeter - ad) * (dMeter + ad) * theta * 0.25 / dMeter;

        const Z0 = 1.7556e3; // Scale height, [Algorithm, 4.67]
        const Z1 = 8.0e3; // [Algorithm, 4.67]
        // Scattering efficiency factor, eta_s [TN101 Eqn 9.3a]
        const etaS = (h0Meter / Z0) * (1.0 + (0.031 - nS * 2.32e-3 + nS ** 2 * 5.67e-6)
            * Math.exp(-(Math.min(1.7, h0Meter / Z1) ** 6)));

        const h00 = (h0Function(r1, etaS) + h0Function(r2, etaS)) / 2; // First term in TN101v1, Eqn 9.5
        const deltaH0 = Math.min(h00, 6.0 * (0.6 - log10(Math.max(etaS, 1.0))) * log10(s) * log10(q));

        h0 = h00 + deltaH0; // TN101, Eqn 9.5
        h0 = Math.max(h0, 0.0); // "If Delta_H_0 would make H_0 negative, use H_0 = 0" [TN101v1, p9.4]

        if (etaS < 1.0) { // if <=1, interpolate with the special case of eta_s = 0
            h0 = etaS * h0 + (1.0 - etaS) * 10 * log10(((1.0 + SQRT2 / r1) * (1.0 + SQRT2 / r2)) ** 2
                * (r1 + r2) / (r1 + r2 + 2 * SQRT2));
        }

        // "If, at d_5, calculations show that H_0 will exceed 15 dB, they are replaced by the value it
        // has at d_6" [Algorithm, page 12]
        if (h0 > 15.0 && troposcatterH0 >= 0.0) h0 = troposcatterH0;
    }

    troposcatterH0 = h0;
    const th = dMeter / aE - thetaLos;

    const D0 = 40e3; // [Algorithm, 6.8]
    const H = 47.7; // [Algorithm, 4.63]

    // [Algorithm, 4.63]
    return fFunction(th * dMeter) + 10 * log10(wn * H * th ** 4) - 0.1 * (nS - 301.0) * Math.exp(-th * dMeter / D0) + h0;
}

const lrHorizonsSmooth = new Float64Array(2);

// What the reference attenuation came to: the attenuation over free space (dB), how the signal
// arrives, the warnings, and whether ITM could not say (an input past its limits).
const reference = {attenuation: 0, mode: 0, warnings: 0, failed: false};

function longleyRice(thetaHzn, fMhz, zgRe, zgIm, dHzn, hE, gammaE, nS, deltaH, h, dMeter) {
    const zgAbs = Math.hypot(zgRe, zgIm);
    // effective earth radius
    const aE = 1 / gammaE;

    // Terrestrial smooth earth horizon distance approximation
    const dHznS = lrHorizonsSmooth;
    for (let i = 0; i < 2; i++) dHznS[i] = Math.sqrt(2.0 * hE[i] * aE);

    // Maximum line-of-sight distance for smooth earth
    const dSml = dHznS[0] + dHznS[1];

    // Maximum line-of-sight distance for actual path
    const dMl = dHzn[0] + dHzn[1];

    // Angular distance of line-of-sight region
    const thetaLos = -Math.max(thetaHzn[0] + thetaHzn[1], -dMl / aE);

    // Check validity of small angle approximation
    if (Math.abs(thetaHzn[0]) > 200e-3) reference.warnings |= WARN_TX_HORIZON_ANGLE;
    if (Math.abs(thetaHzn[1]) > 200e-3) reference.warnings |= WARN_RX_HORIZON_ANGLE;

    // The actual horizon distance should not be less than 1/10 of the smooth earth horizon distance
    if (dHzn[0] < 0.1 * dHznS[0]) reference.warnings |= WARN_TX_HORIZON_DISTANCE_1;
    if (dHzn[1] < 0.1 * dHznS[1]) reference.warnings |= WARN_RX_HORIZON_DISTANCE_1;

    // nor more than 3 times it
    if (dHzn[0] > 3.0 * dHznS[0]) reference.warnings |= WARN_TX_HORIZON_DISTANCE_2;
    if (dHzn[1] > 3.0 * dHznS[1]) reference.warnings |= WARN_RX_HORIZON_DISTANCE_2;

    // Check the surface refractivity
    if (nS < 150 || nS > 400) return false;
    if (nS < 250) reference.warnings |= WARN_SURFACE_REFRACTIVITY; // 150 <= N_s < 250

    // Check effective earth size
    if (aE < 4000000 || aE > 13333333) return false;

    // Check ground impedance
    if (zgRe <= Math.abs(zgIm)) return false;

    // Select two distances far in the diffraction region
    const dStep = (aE ** 2 / fMhz) ** (1.0 / 3.0);
    const d3 = Math.max(dSml, dMl + 5.0 * dStep);
    const d4 = d3 + 10.0 * dStep;

    // Compute the diffraction loss at the two distances
    const a3 = diffractionLoss(d3, dHzn, hE, zgAbs, aE, deltaH, h, thetaLos, dSml, fMhz);
    const a4 = diffractionLoss(d4, dHzn, hE, zgAbs, aE, deltaH, h, thetaLos, dSml, fMhz);

    // Compute the slope and intercept of the diffraction line
    const mD = (a4 - a3) / (d4 - d3);
    const aD0 = a3 - mD * d3;

    const dMin = Math.abs(hE[0] - hE[1]) / 200e-3;

    if (dMeter < dMin) reference.warnings |= WARN_PATH_DISTANCE_TOO_SMALL_1;
    if (dMeter < 1e3) reference.warnings |= WARN_PATH_DISTANCE_TOO_SMALL_2;
    if (dMeter > 1000e3) reference.warnings |= WARN_PATH_DISTANCE_TOO_BIG_1;
    if (dMeter > 2000e3) reference.warnings |= WARN_PATH_DISTANCE_TOO_BIG_2;

    let aRef;
    // if the path distance is less than the maximum smooth earth line of sight distance...
    if (dMeter < dSml) {
        // Compute the diffraction loss at the maximum smooth earth line of sight distance
        const aSml = dSml * mD + aD0;

        // [ERL 79-ITS 67, Eqn 3.16a], in meters instead of km and with MIN() part below
        let d0 = 0.04 * fMhz * hE[0] * hE[1];
        let d1;

        if (aD0 >= 0.0) {
            d0 = Math.min(d0, 0.5 * dMl); // other part of [ERL 79-ITS 67, Eqn 3.16a]
            d1 = d0 + 0.25 * (dMl - d0); // [ERL 79-ITS 67, Eqn 3.16d]
        } else {
            d1 = Math.max(-aD0 / mD, 0.25 * dMl);
        }

        const a1 = lineOfSightLoss(d1, hE, zgRe, zgIm, deltaH, mD, aD0, dSml, fMhz);

        let flag = false;
        let kHat1 = 0;
        let kHat2 = 0;

        if (d0 < d1) {
            const a0 = lineOfSightLoss(d0, hE, zgRe, zgIm, deltaH, mD, aD0, dSml, fMhz);

            const q = Math.log(dSml / d0);

            // [ERL 79-ITS 67, Eqn 3.20]
            kHat2 = Math.max(0.0, ((dSml - d0) * (a1 - a0) - (d1 - d0) * (aSml - a0))
                / ((dSml - d0) * Math.log(d1 / d0) - (d1 - d0) * q));

            flag = aD0 > 0.0 || kHat2 > 0.0;

            if (flag) {
                // [ERL 79-ITS 67, Eqn 3.21]
                kHat1 = (aSml - a0 - kHat2 * q) / (dSml - d0);

                if (kHat1 < 0.0) {
                    kHat1 = 0.0;
                    kHat2 = dim(aSml, a0) / q;

                    if (kHat2 === 0.0) kHat1 = mD;
                }
            }
        }

        if (!flag) {
            kHat1 = dim(aSml, a1) / (dSml - d1);
            kHat2 = 0.0;

            if (kHat1 === 0.0) kHat1 = mD;
        }

        const aO = aSml - kHat1 * dSml - kHat2 * Math.log(dSml);

        // [ERL 79-ITS 67, Eqn 3.19]
        aRef = aO + kHat1 * dMeter + kHat2 * Math.log(dMeter);
        reference.mode = MODE_LINE_OF_SIGHT;
    } else { // this is a trans-horizon path
        // select two points far into the troposcatter region
        const d5 = dMl + 200e3;
        const d6 = dMl + 400e3;

        // Compute the troposcatter loss at the two distances
        troposcatterH0 = -1;
        const a6 = troposcatterLoss(d6, thetaHzn, dHzn, hE, aE, nS, fMhz, thetaLos);
        const a5 = troposcatterLoss(d5, thetaHzn, dHzn, hE, aE, nS, fMhz, thetaLos);

        let mS, aS0, dX;

        // if we got a reasonable prediction value back...
        if (a5 < 1000.0) {
            // Compute the slope of the troposcatter line
            mS = (a6 - a5) / 200e3;

            // Find the diffraction-troposcatter transition distance
            dX = Math.max(Math.max(dSml, dMl + 1.088 * dStep * Math.log(fMhz)), (a5 - aD0 - mS * d5) / (mD - mS));

            // Compute the intercept of the troposcatter line
            aS0 = (mD - mS) * dX + aD0;
        } else {
            // troposcatter gives no real results - so use diffraction line parameters for tropo line
            mS = mD;
            aS0 = aD0;
            dX = 10e6;
        }

        // Determine if its diffraction or troposcatter and compute the loss
        if (dMeter > dX) {
            aRef = mS * dMeter + aS0;
            reference.mode = MODE_TROPOSCATTER;
        } else {
            aRef = mD * dMeter + aD0;
            reference.mode = MODE_DIFFRACTION;
        }
    }

    // Don't allow a negative loss
    reference.attenuation = Math.max(aRef, 0.0);
    return true;
}

// The standard normal deviate exceeded with probability `q` [Abramowitz and Stegun, 26.2.23].
export function inverseComplementaryCumulativeDistributionFunction(q) {
    const C_0 = 2.515516;
    const C_1 = 0.802853;
    const C_2 = 0.010328;
    const D_1 = 1.432788;
    const D_2 = 0.189269;
    const D_3 = 0.001308;

    let x = q;
    if (q > 0.5) x = 1.0 - x;

    const tX = Math.sqrt(-2.0 * Math.log(x));

    const zetaX = ((C_2 * tX + C_1) * tX + C_0) / (((D_3 * tX + D_2) * tX + D_1) * tX + 1.0);

    let qQ = tX - zetaX;

    if (q > 0.5) qQ = -qQ;

    return qQ;
}

// Asymptotic values from TN101, Fig 10.13 -> approximate to TN101v2 Eqn III.69 & III.70 -> to
// describe the curves for each climate
const ALL_YEAR = [
    [-9.67, -0.62, 1.26, -9.21, -0.62, -0.39, 3.15],
    [12.7, 9.19, 15.5, 9.05, 9.19, 2.86, 857.9],
    [144.9e3, 228.9e3, 262.6e3, 84.1e3, 228.9e3, 141.7e3, 2222.e3],
    [190.3e3, 205.2e3, 185.2e3, 101.1e3, 205.2e3, 315.9e3, 164.8e3],
    [133.8e3, 143.6e3, 99.8e3, 98.6e3, 143.6e3, 167.4e3, 116.3e3],
];
const BSM1 = [2.13, 2.66, 6.11, 1.98, 2.68, 6.86, 8.51];
const BSM2 = [159.5, 7.67, 6.65, 13.11, 7.16, 10.38, 169.8];
const XSM1 = [762.2e3, 100.4e3, 138.2e3, 139.1e3, 93.7e3, 187.8e3, 609.8e3];
const XSM2 = [123.6e3, 172.5e3, 242.2e3, 132.7e3, 186.8e3, 169.6e3, 119.9e3];
const XSM3 = [94.5e3, 136.4e3, 178.6e3, 193.5e3, 133.5e3, 108.9e3, 106.6e3];
const BSP1 = [2.11, 6.87, 10.08, 3.68, 4.75, 8.58, 8.43];
const BSP2 = [102.3, 15.53, 9.60, 159.3, 8.12, 13.97, 8.19];
const XSP1 = [636.9e3, 138.7e3, 165.3e3, 464.4e3, 93.2e3, 216.0e3, 136.2e3];
const XSP2 = [134.8e3, 143.7e3, 225.7e3, 93.1e3, 135.9e3, 152.0e3, 188.5e3];
const XSP3 = [95.6e3, 98.6e3, 129.7e3, 94.2e3, 113.4e3, 122.7e3, 122.9e3];
const C_D = [1.224, 0.801, 1.380, 1.000, 1.224, 1.518, 1.518]; // [Algorithm, Table 5.1], C_d
const Z_D = [1.282, 2.161, 1.282, 20.0, 1.282, 1.282, 1.282]; // [Algorithm, Table 5.1], z_d
const BFM1 = [1.0, 1.0, 1.0, 1.0, 0.92, 1.0, 1.0];
const BFM2 = [0.0, 0.0, 0.0, 0.0, 0.25, 0.0, 0.0];
const BFM3 = [0.0, 0.0, 0.0, 0.0, 1.77, 0.0, 0.0];
const BFP1 = [1.0, 0.93, 1.0, 0.93, 0.93, 1.0, 1.0];
const BFP2 = [0.0, 0.31, 0.0, 0.19, 0.31, 0.0, 0.0];
const BFP3 = [0.0, 2.00, 0.0, 1.79, 2.00, 0.0, 0.0];

function curve(c1, c2, x1, x2, x3, dE) {
    return (c1 + c2 / (1.0 + ((dE - x2) / x3) ** 2)) * ((dE / x1) ** 2) / (1.0 + ((dE / x1) ** 2));
}

// The attenuation over free space (dB) exceeded as the variabilities ask, from the reference
// attenuation `aRef`.
function variability(time, location, situation, hE, deltaH, fMhz, dMeter, aRef, climate, mdvar) {
    let zT = inverseComplementaryCumulativeDistributionFunction(time / 100);
    let zL = inverseComplementaryCumulativeDistributionFunction(location / 100);
    const zS = inverseComplementaryCumulativeDistributionFunction(situation / 100);

    const c = climate - 1; // 0-based indexes

    const wn = fMhz / 47.7;

    // compute the effective distance [Algorithm, Eqn 5.3]
    const dEx = Math.sqrt(2 * A_9000_METER * hE[0]) + Math.sqrt(2 * A_9000_METER * hE[1]) + (575.7e12 / wn) ** THIRD;

    let dE;
    if (dMeter < dEx) dE = 130e3 * dMeter / dEx;
    else dE = 130e3 + dMeter - dEx;

    // situation variability: from 20 up, "Direct situation variability is to be eliminated as it
    // should when considering interference problems.  Note that there may still be a small residual
    // situation variability" [Hufford, 1982]
    let mode = mdvar;

    const plus20 = mode >= 20;
    if (plus20) mode -= 20;

    let sigmaS;
    if (plus20) sigmaS = 0.0;
    else sigmaS = 5.0 + 3.0 * Math.exp(-dE / 100e3); // [Algorithm, Eqn 5.10]

    const plus10 = mode >= 10;
    if (plus10) mode -= 10;

    const vMed = curve(ALL_YEAR[0][c], ALL_YEAR[1][c], ALL_YEAR[2][c], ALL_YEAR[3][c], ALL_YEAR[4][c], dE);

    if (mode === SINGLE_MESSAGE_MODE) {
        zT = zS;
        zL = zS;
    } else if (mode === ACCIDENTAL_MODE) {
        zL = zS;
    } else if (mode === MOBILE_MODE) {
        zL = zT;
    }
    // else Broadcast Mode (no additional operations)

    if (Math.abs(zT) > 3.10 || Math.abs(zL) > 3.10 || Math.abs(zS) > 3.10) reference.warnings |= WARN_EXTREME_VARIABILITIES;

    // location variability
    let sigmaL;
    if (plus10) {
        sigmaL = 0.0;
    } else {
        const deltaHD = terrainRoughness(dMeter, deltaH);
        sigmaL = 10.0 * wn * deltaHD / (wn * deltaHD + 13.0); // Context of [Algorithm, Eqn 5.9]
    }
    const yL = sigmaL * zL;

    // time variability
    const q = Math.log(0.133 * wn);
    const gMinus = BFM1[c] + BFM2[c] / ((BFM3[c] * q) ** 2 + 1.0);
    const gPlus = BFP1[c] + BFP2[c] / ((BFP3[c] * q) ** 2 + 1.0);

    const sigmaTMinus = curve(BSM1[c], BSM2[c], XSM1[c], XSM2[c], XSM3[c], dE) * gMinus;
    const sigmaTPlus = curve(BSP1[c], BSP2[c], XSP1[c], XSP2[c], XSP3[c], dE) * gPlus;

    const sigmaTD = C_D[c] * sigmaTPlus;
    const tgtd = (sigmaTPlus - sigmaTD) * Z_D[c];

    let sigmaT;
    if (zT < 0.0) sigmaT = sigmaTMinus;
    else if (zT <= Z_D[c]) sigmaT = sigmaTPlus;
    else sigmaT = sigmaTD + tgtd / zT;
    const yT = sigmaT * zT;

    // Part of [Algorithm, Eqn 5.11]
    const ySTemp = sigmaS ** 2 + yT ** 2 / (7.8 + zS ** 2) + yL ** 2 / (24.0 + zS ** 2);

    let yR, yS;
    if (mode === SINGLE_MESSAGE_MODE) {
        yR = 0.0;
        yS = Math.sqrt(sigmaT ** 2 + sigmaL ** 2 + ySTemp) * zS;
    } else if (mode === ACCIDENTAL_MODE) {
        yR = yT;
        yS = Math.sqrt(sigmaL ** 2 + ySTemp) * zS;
    } else if (mode === MOBILE_MODE) {
        yR = Math.sqrt(sigmaT ** 2 + sigmaL ** 2) * zT;
        yS = Math.sqrt(ySTemp) * zS;
    } else { // BROADCAST_MODE
        yR = yT + yL;
        yS = Math.sqrt(ySTemp) * zS;
    }

    let result = aRef - vMed - yR - yS;

    // [Algorithm, Eqn 52]
    if (result < 0.0) result = result * (29.0 - result) / (29.0 - 10.0 * result);

    return result;
}

// Whether ITM takes these at all (true), with a warning where one is near its limits.
function validateInputs(hTx, hRx, options, fMhz) {
    const {climate, time, location, situation, n0, polarization, epsilon, sigma, mdvar} = options;
    if (hTx < 1.0 || hTx > 1000.0) reference.warnings |= WARN_TX_TERMINAL_HEIGHT;
    if (!(hTx >= 0.5 && hTx <= 3000.0)) return false;

    if (hRx < 1.0 || hRx > 1000.0) reference.warnings |= WARN_RX_TERMINAL_HEIGHT;
    if (!(hRx >= 0.5 && hRx <= 3000.0)) return false;

    if (!Number.isInteger(climate) || climate < 1 || climate > 7) return false;

    if (!(n0 >= 250 && n0 <= 400)) return false;

    if (fMhz < 40.0 || fMhz > 10000.0) reference.warnings |= WARN_FREQUENCY;
    if (!(fMhz >= 20 && fMhz <= 20000)) return false;

    if (polarization !== POLARIZATION_HORIZONTAL && polarization !== POLARIZATION_VERTICAL) return false;

    if (!(epsilon >= 1)) return false;
    if (!(sigma > 0)) return false;

    if (!Number.isInteger(mdvar) || mdvar < 0 || (mdvar > 3 && mdvar < 10) || (mdvar > 13 && mdvar < 20)
        || (mdvar > 23 && mdvar < 30) || mdvar > 33) return false;

    if (!(situation > 0 && situation < 100)) return false;
    if (!(time > 0 && time < 100)) return false;
    if (!(location > 0 && location < 100)) return false;

    return true;
}

const p2pTheta = new Float64Array(2);
const p2pHorizons = new Float64Array(2);
const p2pEffective = new Float64Array(2);
const p2pHeights = new Float64Array(2);

// What itm() last found besides the loss: how the signal arrives (MODE_*), the warnings (WARN_*
// flags), the attenuation over free space before the variabilities (dB), the terrain irregularity
// (m), and the effective heights of the antennas (m).  Overwritten by the next call.
export const itmDetails = {mode: 0, warnings: 0, reference: 0, deltaH: 0, effectiveHeights: [0, 0]};

// The basic transmission loss (dB) of a path, point to point (the original's ITM_P2P_TLS): over
// the ground `heights` (m above sea level, `last` + 1 of them, `spacing` meters apart, the first
// under the transmitter and the last, `heights[last]`, under the receiver), between antennas `hTx`
// and `hRx` meters above that ground, at `mhz`.  NaN where ITM cannot say: an input past its limits
// (antennas 0.5 to 3,000 m high, 20 MHz to 20 GHz).
export function itm(heights, last, spacing, hTx, hRx, mhz, options = ITM_DEFAULTS) {
    reference.warnings = 0;
    reference.mode = 0;
    itmDetails.mode = 0;

    if (!validateInputs(hTx, hRx, options, mhz)) {
        itmDetails.warnings = reference.warnings;
        return NaN;
    }

    const np = last; // number of intervals in the profile

    // the average path height, ignoring first and last 10%
    const p10 = Math.trunc(0.1 * np);
    let hSys = 0; // Height of the system above mean sea level
    for (let i = p10; i <= np - p10; i++) hSys += heights[i];
    hSys = hSys / (np - 2 * p10 + 1);

    // gamma_a is the curvature of the actual earth, ~1 / 6370 km
    const gammaA = 157e-9;

    // scale the refractivity based on the elevation above mean sea level
    const nS = hSys === 0.0 ? options.n0 : options.n0 * Math.exp(-hSys / 9460.0); // [TN101, Eq 4.3]

    // gamma_e is the curvature of the effective earth [TN101, Eq 4.4], reworked
    const gammaE = gammaA * (1.0 - 0.04665 * Math.exp(nS / 179.3));

    // complex relative permittivity, and the ground impedance: sqrt(ep_r - 1) for horizontal
    // polarization, divided by ep_r for vertical
    const epRe = options.epsilon, epIm = 18000 * options.sigma / mhz;
    const rootOf = Math.hypot(epRe - 1.0, epIm);
    let zgRe = Math.sqrt((rootOf + (epRe - 1.0)) / 2);
    let zgIm = Math.sqrt((rootOf - (epRe - 1.0)) / 2);
    if (options.polarization === POLARIZATION_VERTICAL) {
        const den = epRe * epRe + epIm * epIm;
        const re = (zgRe * epRe + zgIm * epIm) / den;
        zgIm = (zgIm * epRe - zgRe * epIm) / den;
        zgRe = re;
    }

    p2pHeights[0] = hTx;
    p2pHeights[1] = hRx;
    const deltaH = quickPfl(heights, np, spacing, gammaE, p2pHeights, p2pTheta, p2pHorizons, p2pEffective);
    const d = np * spacing;

    const ok = longleyRice(p2pTheta, mhz, zgRe, zgIm, p2pHorizons, p2pEffective, gammaE, nS, deltaH, p2pHeights, d);
    if (!ok) {
        itmDetails.warnings = reference.warnings;
        return NaN;
    }

    const loss = variability(options.time, options.location, options.situation, p2pEffective, deltaH, mhz, d,
        reference.attenuation, options.climate, options.mdvar) + freeSpaceLoss(d, mhz);

    itmDetails.mode = reference.mode;
    itmDetails.warnings = reference.warnings;
    itmDetails.reference = reference.attenuation;
    itmDetails.deltaH = deltaH;
    itmDetails.effectiveHeights[0] = p2pEffective[0];
    itmDetails.effectiveHeights[1] = p2pEffective[1];
    return loss;
}
