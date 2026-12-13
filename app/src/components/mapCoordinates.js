// Reads a location typed or pasted in any common coordinate system, and gives it as a latitude and longitude
// in decimal degrees (WGS 84, which the map is in).  Understood:
//
//   Decimal degrees           40.3573686, -111.9000992   40.3573686 N 111.9000992 W   N40.35737 W111.90010
//   Degrees, decimal minutes  40° 21.442' N, 111° 54.006' W   N40 21.442 W111 54.006
//   Degrees, minutes, seconds 40° 21′ 26.52687″ N, 111° 54′ 00.35707″ W   40 21 26.5 -111 54 0.4
//   UTM                       12T 423569 4467811   12N 423569.319 4467811.639
//                             UTM zone 12 N 4,467,811.639 m, E 423,569.319 m
//   MGRS / USNG               12TVK2356967811   12T VK 23569 67811
//   State Plane (NAD83)       Utah Central N 2,224,785.632 m, E 466,014.905 m   UT Central 1528917 7299270 ft
//   Plus Code (full)          85GC934X+WX
//   geo: URI, map links       geo:40.3574,-111.9001   …/@40.3574,-111.9001,15z   /map?lat=40.3574&lon=-111.9001
//
// Datum shifts between NAD83 and WGS 84 (about a meter) are ignored: nobody can see them on a map.

import {STATE_PLANE_ZONES} from "./mapStatePlaneZones";

const DEG = Math.PI / 180;
const WGS84 = {a: 6378137, f: 1 / 298.257223563};
const GRS80 = {a: 6378137, f: 1 / 298.257222101};
const US_SURVEY_FOOT = 1200 / 3937;
const INTERNATIONAL_FOOT = 0.3048;

// The zoom a location is shown at, from how finely it was given: a whole degree is a region, a meter is a
// street.
function zoomForMeters(meters) {
    if (meters >= 100_000) return 6;
    if (meters >= 10_000) return 7;
    if (meters >= 1_000) return 10;
    if (meters >= 100) return 13;
    if (meters >= 10) return 16;
    return 18;
}

const decimals = (text) => (String(text).split(".")[1] || "").length;

const inRange = (lat, lon) => Number.isFinite(lat) && Number.isFinite(lon)
    && lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180;

const result = (lat, lon, zoom, format) => inRange(lat, lon) ? {lat, lon, zoom, format} : null;

// A longitude east of 180° is west of it: a zone across the antimeridian reaches past it.
const wrapLongitude = (lon) => lon > 180 ? lon - 360 : lon < -180 ? lon + 360 : lon;

// Rounds to six decimal places (about 10 cm): the precision of a location in a URL.
const round6 = (value) => {
    const rounded = Math.round(value * 1e6) / 1e6;
    return Object.is(rounded, -0) ? 0 : rounded;
};

// "40.357369,-111.900099": a location as it is written in a map URL.
export function formatLatLon(lat, lon) {
    return `${round6(lat)},${round6(lon)}`;
}

// Text with the typographic marks people paste replaced by the ASCII ones this reads.
function normalize(text) {
    return text
        .replace(/[−‒–—‐‑﹣－]/g, "-")  // Minus signs and dashes.
        .replace(/[º˚⁰]/g, "°")                                // Ordinal, ring and superscript 0.
        .replace(/''|[″“”ʺ〃]/g, '"')                 // Double primes and quotes.
        .replace(/[′‘’ʹ´`]/g, "'")                   // Primes and apostrophes.
        .replace(/[   ]/g, " ")
        .trim();
}

// --- Ellipsoidal projections, inverse only: grid coordinates in meters to degrees. ---

function eccentricity({f}) {
    const e2 = f * (2 - f);
    return {e: Math.sqrt(e2), e2};
}

// Transverse Mercator by Krüger's series, accurate to about a millimeter within 3,000 km of the central meridian.
function transverseMercatorInverse(easting, northing, {lat0, lon0, k0, x0, y0}, ellipsoid) {
    const {a, f} = ellipsoid;
    const n = f / (2 - f);
    const n2 = n * n, n3 = n2 * n;
    const A = a / (1 + n) * (1 + n2 / 4 + n2 * n2 / 64);
    const alpha = [n / 2 - 2 * n2 / 3 + 5 * n3 / 16, 13 * n2 / 48 - 3 * n3 / 5, 61 * n3 / 240];
    const beta = [n / 2 - 2 * n2 / 3 + 37 * n3 / 96, n2 / 48 + n3 / 15, 17 * n3 / 480];
    const delta = [2 * n - 2 * n2 / 3 - 2 * n3, 7 * n2 / 3 - 8 * n3 / 5, 56 * n3 / 15];

    // The distance along the central meridian from the equator to the latitude of origin.
    const c = 2 * Math.sqrt(n) / (1 + n);
    const phi0 = lat0 * DEG;
    const t0 = Math.sinh(Math.atanh(Math.sin(phi0)) - c * Math.atanh(c * Math.sin(phi0)));
    let xi0 = Math.atan(t0);
    xi0 += alpha.reduce((sum, al, j) => sum + al * Math.sin(2 * (j + 1) * Math.atan(t0)), 0);

    const xi = (northing - y0) / (k0 * A) + xi0;
    const eta = (easting - x0) / (k0 * A);
    let xiP = xi, etaP = eta;
    beta.forEach((b, j) => {
        const k = 2 * (j + 1);
        xiP -= b * Math.sin(k * xi) * Math.cosh(k * eta);
        etaP -= b * Math.cos(k * xi) * Math.sinh(k * eta);
    });
    const chi = Math.asin(Math.sin(xiP) / Math.cosh(etaP));
    const phi = delta.reduce((sum, d, j) => sum + d * Math.sin(2 * (j + 1) * chi), chi);
    const lambda = lon0 * DEG + Math.atan2(Math.sinh(etaP), Math.cos(xiP));
    return {lat: phi / DEG, lon: lambda / DEG};
}

// The latitude whose isometric "t" is `t` (EPSG Guidance Note 7-2), by iteration.
function latitudeFromT(t, e) {
    let phi = Math.PI / 2 - 2 * Math.atan(t);
    for (let i = 0; i < 15; i++) {
        const es = e * Math.sin(phi);
        const next = Math.PI / 2 - 2 * Math.atan(t * Math.pow((1 - es) / (1 + es), e / 2));
        if (Math.abs(next - phi) < 1e-12) return next;
        phi = next;
    }
    return phi;
}

const isometricT = (phi, e) => {
    const es = e * Math.sin(phi);
    return Math.tan(Math.PI / 4 - phi / 2) / Math.pow((1 - es) / (1 + es), e / 2);
};

// Lambert Conic Conformal with two standard parallels (EPSG 9802).
function lambertConicInverse(easting, northing, {lat0, lon0, lat1, lat2, x0, y0}, ellipsoid) {
    const {a} = ellipsoid;
    const {e, e2} = eccentricity(ellipsoid);
    const m = (phi) => Math.cos(phi) / Math.sqrt(1 - e2 * Math.sin(phi) ** 2);
    const [phi1, phi2] = [lat1 * DEG, lat2 * DEG];
    const [m1, m2] = [m(phi1), m(phi2)];
    const [t1, t2, tF] = [isometricT(phi1, e), isometricT(phi2, e), isometricT(lat0 * DEG, e)];
    const n = phi1 === phi2 ? Math.sin(phi1) : (Math.log(m1) - Math.log(m2)) / (Math.log(t1) - Math.log(t2));
    const F = m1 / (n * Math.pow(t1, n));
    const rF = a * F * Math.pow(tF, n);

    const x = easting - x0;
    const y = rF - (northing - y0);
    const sign = Math.sign(n);
    const r = sign * Math.sqrt(x * x + y * y);
    const t = Math.pow(r / (a * F), 1 / n);
    const theta = Math.atan2(sign * x, sign * y);
    return {lat: latitudeFromT(t, e) / DEG, lon: theta / n / DEG + lon0};
}

// Hotine Oblique Mercator, variant A (EPSG 9812): only Alaska zone 1 uses it.
function obliqueMercatorInverse(easting, northing, {lat0, lon0, alpha, gamma, k0, x0, y0}, ellipsoid) {
    const {a} = ellipsoid;
    const {e, e2} = eccentricity(ellipsoid);
    const phiC = lat0 * DEG, alphaC = alpha * DEG, gammaC = gamma * DEG;
    const sinC = Math.sin(phiC), cosC = Math.cos(phiC);
    const B = Math.sqrt(1 + e2 * cosC ** 4 / (1 - e2));
    const A = a * B * k0 * Math.sqrt(1 - e2) / (1 - e2 * sinC * sinC);
    const t0 = isometricT(phiC, e);
    const D = Math.max(1, B * Math.sqrt(1 - e2) / (cosC * Math.sqrt(1 - e2 * sinC * sinC)));
    const F = D + Math.sqrt(D * D - 1) * Math.sign(phiC);
    const H = F * Math.pow(t0, B);
    const G = (F - 1 / F) / 2;
    const gamma0 = Math.asin(Math.sin(alphaC) / D);
    const lambda0 = lon0 * DEG - Math.asin(G * Math.tan(gamma0)) / B;

    const dx = easting - x0, dy = northing - y0;
    const v = dx * Math.cos(gammaC) - dy * Math.sin(gammaC);
    const u = dy * Math.cos(gammaC) + dx * Math.sin(gammaC);
    const Q = Math.exp(-B * v / A);
    const S = (Q - 1 / Q) / 2, T = (Q + 1 / Q) / 2, V = Math.sin(B * u / A);
    const U = (V * Math.cos(gamma0) + S * Math.sin(gamma0)) / T;
    const t = Math.pow(H / Math.sqrt((1 + U) / (1 - U)), 1 / B);
    const chi = Math.PI / 2 - 2 * Math.atan(t);
    const e4 = e2 * e2, e6 = e4 * e2, e8 = e6 * e2;
    const phi = chi
        + Math.sin(2 * chi) * (e2 / 2 + 5 * e4 / 24 + e6 / 12 + 13 * e8 / 360)
        + Math.sin(4 * chi) * (7 * e4 / 48 + 29 * e6 / 240 + 811 * e8 / 11520)
        + Math.sin(6 * chi) * (7 * e6 / 120 + 81 * e8 / 1120)
        + Math.sin(8 * chi) * (4279 * e8 / 161280);
    const lambda = lambda0 - Math.atan2(S * Math.cos(gamma0) - V * Math.sin(gamma0), Math.cos(B * u / A)) / B;
    return {lat: phi / DEG, lon: lambda / DEG};
}

const PROJECTIONS = {tmerc: transverseMercatorInverse, lcc: lambertConicInverse, omerc: obliqueMercatorInverse};

// Degrees of a point given in a State Plane zone, in meters.
export function statePlaneToLatLon(zone, easting, northing) {
    const {lat, lon} = PROJECTIONS[zone.proj](easting, northing, zone, GRS80);
    return {lat, lon: wrapLongitude(lon)};
}

// Degrees of a point given in UTM, in meters.
export function utmToLatLon(zone, south, easting, northing) {
    const {lat, lon} = transverseMercatorInverse(easting, northing, {
        lat0: 0, lon0: zone * 6 - 183, k0: 0.9996, x0: 500000, y0: south ? 10000000 : 0,
    }, WGS84);
    return {lat, lon: wrapLongitude(lon)};
}

// --- Degrees: decimal, degrees and decimal minutes, degrees minutes seconds. ---

// One coordinate, made of a degree, perhaps minutes and seconds, and perhaps a hemisphere.
function readAngle(tokens) {
    let hemisphere = null;
    const parts = [];
    tokens.forEach((token, i) => {
        if (token.kind === "hemisphere") {
            // A hemisphere is at the start or the end of a coordinate, never between its parts.
            if (hemisphere || (i !== 0 && i !== tokens.length - 1)) hemisphere = "invalid";
            else hemisphere = token.value;
        } else if (token.kind === "number") {
            parts.push(token);
        }
    });
    if (hemisphere === "invalid" || parts.length < 1 || parts.length > 3) return null;

    // Only the degrees carry a sign, and only the last part has a fraction.
    if (parts.slice(1).some(p => /^[+-]/.test(p.text))) return null;
    if (parts.slice(0, -1).some(p => p.text.includes("."))) return null;
    const [degrees, minutes = 0, seconds = 0] = parts.map(p => Math.abs(parseFloat(p.text)));
    if (minutes >= 60 || seconds >= 60) return null;

    const negative = parts[0].text.startsWith("-") || hemisphere === "S" || hemisphere === "W";
    const value = (degrees + minutes / 60 + seconds / 3600) * (negative ? -1 : 1);
    // How finely it was given, in degrees.
    const last = parts[parts.length - 1];
    const resolution = Math.pow(10, -decimals(last.text)) / [1, 60, 3600][parts.length - 1];
    return {value, hemisphere, resolution, dms: parts.length > 1};
}

const ANGLE_TOKEN = /\s+|([NSEW])|([+-]?\d+(?:\.\d+)?|[+-]?\.\d+)|([°'"])|(,|;)|(:)/iy;

function tokenizeAngles(text) {
    const tokens = [];
    ANGLE_TOKEN.lastIndex = 0;
    while (ANGLE_TOKEN.lastIndex < text.length) {
        const start = ANGLE_TOKEN.lastIndex;
        const match = ANGLE_TOKEN.exec(text);
        if (!match || ANGLE_TOKEN.lastIndex === start) return null;
        if (match[1]) tokens.push({kind: "hemisphere", value: match[1].toUpperCase()});
        else if (match[2]) tokens.push({kind: "number", text: match[2]});
        else if (match[3]) tokens.push({kind: "symbol", value: match[3]});
        else if (match[4]) tokens.push({kind: "comma"});
    }
    return tokens;
}

// Splits the tokens of a pair of coordinates into the tokens of each.
function splitAngles(tokens) {
    const commas = tokens.filter(t => t.kind === "comma").length;
    if (commas === 1) {
        const at = tokens.findIndex(t => t.kind === "comma");
        return [tokens.slice(0, at), tokens.slice(at + 1)];
    }
    if (commas > 1) return null;

    // Split at the hemispheres: "N 40 21 W 111 54" or "40 21 N 111 54 W".
    const hemispheres = tokens.map((t, i) => t.kind === "hemisphere" ? i : -1).filter(i => i >= 0);
    if (hemispheres.length === 2) {
        if (hemispheres[0] === 0) return [tokens.slice(0, hemispheres[1]), tokens.slice(hemispheres[1])];
        if (hemispheres[1] === tokens.length - 1) {
            return [tokens.slice(0, hemispheres[0] + 1), tokens.slice(hemispheres[0] + 1)];
        }
        return null;
    }
    if (hemispheres.length) return null;

    // Split before the second degree mark: "40° 21' 111° 54'".
    const degreeMarks = tokens.map((t, i) => t.kind === "symbol" && t.value === "°" ? i : -1).filter(i => i >= 0);
    if (degreeMarks.length === 2) {
        const at = degreeMarks[1] - 1;
        if (tokens[at]?.kind !== "number") return null;
        return [tokens.slice(0, at), tokens.slice(at)];
    }

    // Otherwise each coordinate has half of the numbers: "40 21 26 -111 54 0".
    const numbers = tokens.map((t, i) => t.kind === "number" ? i : -1).filter(i => i >= 0);
    if (![2, 4, 6].includes(numbers.length)) return null;
    const at = numbers[numbers.length / 2];
    return [tokens.slice(0, at), tokens.slice(at)];
}

function parseDegrees(text) {
    // Labels people paste: "Lat: 40.35, Long: -111.9".
    const unlabeled = text.replace(/\b(latitude|longitude|lat|lon|long|lng)\b\s*[:=]?/gi, " ").trim();
    const tokens = tokenizeAngles(unlabeled);
    if (!tokens) return null;
    const split = splitAngles(tokens);
    if (!split) return null;
    let [first, second] = split.map(readAngle);
    if (!first || !second) return null;

    // A latitude and a longitude, in either order when their hemispheres say which is which.
    const isLat = (angle) => angle.hemisphere === "N" || angle.hemisphere === "S";
    const isLon = (angle) => angle.hemisphere === "E" || angle.hemisphere === "W";
    if (isLon(first) || isLat(second)) [first, second] = [second, first];
    if (isLon(first) || isLat(second)) return null;

    const resolution = Math.min(first.resolution, second.resolution);
    const format = first.dms || second.dms ? "dms" : "decimal";
    return result(first.value, second.value, zoomForMeters(resolution * 111_000), format);
}

// --- Grid coordinates: an easting and a northing, labeled or not, in meters or feet. ---

// "2,224,785.632" is one number; so is "466014.905".  A comma not between groups of three digits separates.
const GRID_TOKEN = /\s+|([+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\d,]\d)|[+-]?\d+(?:\.\d+)?)|([a-z]+)|([,;:=])/iy;

const UNIT_WORDS = [
    [/\b(?:us\s*survey\s*(?:feet|foot|ft)|u\.?s\.?\s*(?:feet|foot|ft)|ftus|usft|sft)\b/gi, " usft "],
    [/\b(?:international\s*(?:feet|foot|ft)|intl?\.?\s*(?:feet|foot|ft)|ift)\b/gi, " ift "],
    [/\b(?:feet|foot)\b/gi, " ft "],
    [/\b(?:meters?|metres?)\b/gi, " m "],
];

const GRID_WORDS = {
    n: {axis: "n"}, northing: {axis: "n"}, y: {axis: "n"}, mn: {axis: "n", unit: "m"},
    e: {axis: "e"}, easting: {axis: "e"}, x: {axis: "e"}, me: {axis: "e", unit: "m"},
    m: {unit: "m"}, ft: {unit: "ft"}, usft: {unit: "usft"}, ift: {unit: "ift"},
};

// An easting and a northing: {easting, northing, unit, decimals}, or null.
function parseGridPair(text) {
    let rest = text;
    UNIT_WORDS.forEach(([pattern, word]) => rest = rest.replace(pattern, word));
    const tokens = [];
    GRID_TOKEN.lastIndex = 0;
    while (GRID_TOKEN.lastIndex < rest.length) {
        const start = GRID_TOKEN.lastIndex;
        const match = GRID_TOKEN.exec(rest);
        if (!match || GRID_TOKEN.lastIndex === start) return null;
        if (match[1]) tokens.push({kind: "number", text: match[1].replace(/,/g, "")});
        else if (match[2]) {
            const word = GRID_WORDS[match[2].toLowerCase()];
            if (!word) return null;
            tokens.push({kind: "word", ...word});
        }
    }

    const numbers = tokens.filter(t => t.kind === "number");
    if (numbers.length !== 2) return null;
    const units = new Set(tokens.filter(t => t.unit).map(t => t.unit));
    if (units.size > 1) return null;

    // A label is written before its number ("N 4467811") or after it ("4467811 m N"), the same way for both.
    const labelsFirst = Boolean(tokens[0].axis);
    const axes = numbers.map(number => {
        const step = labelsFirst ? -1 : 1;
        let at = tokens.indexOf(number) + step;
        // A unit may stand between a number and its label.
        while (tokens[at]?.kind === "word" && !tokens[at].axis) at += step;
        return tokens[at]?.axis || null;
    });
    // Every label belongs to a number.
    if (tokens.filter(t => t.axis).length !== axes.filter(Boolean).length) return null;

    let [first, second] = numbers.map(n => parseFloat(n.text));
    if (axes[0] && axes[0] === axes[1]) return null;
    // An unlabeled pair is an easting then a northing.
    if (axes[0] === "n" || axes[1] === "e") [first, second] = [second, first];
    return {
        easting: first, northing: second, unit: [...units][0] || "m", labeled: Boolean(axes[0] || axes[1]),
        decimals: Math.max(...numbers.map(n => decimals(n.text))),
    };
}

const UTM_BANDS = "CDEFGHJKLMNPQRSTUVWX";

// The latitudes a UTM/MGRS latitude band covers.
function bandLatitudes(band) {
    const index = UTM_BANDS.indexOf(band);
    if (index < 0) return null;
    const south = -80 + index * 8;
    return [south, band === "X" ? 84 : south + 8];
}

const within = (lat, [south, north], slack = 0.5) => lat >= south - slack && lat <= north + slack;

function parseUtm(text) {
    const match = text.match(/^(?:utm\s*)?(?:zone\s*)?(\d{1,2})\s*([a-z])?(?![a-z])\s*(.*)$/i);
    if (!match) return null;
    const keyword = /^\s*(utm|zone)/i.test(text);
    const zone = parseInt(match[1], 10);
    if (zone < 1 || zone > 60) return null;
    const letter = match[2]?.toUpperCase();

    const fromPair = (pair, south) => {
        if (!pair || pair.unit !== "m") return null;
        let {easting, northing} = pair;
        // A UTM easting is under a million meters: an unlabeled northing in the millions first is out of order.
        if (!pair.labeled && easting > 1_000_000 && northing < 1_000_000) [easting, northing] = [northing, easting];
        if (easting < 100_000 || easting > 900_000 || northing < 0 || northing > 10_000_000) return null;
        return utmToLatLon(zone, south, easting, northing);
    };
    const zoom = (pair) => zoomForMeters(Math.pow(10, -pair.decimals));

    // The letter after the zone may be the label of a northing: "zone 12 N 4467811 m, E 423569 m".  A zone
    // with no band is in the northern hemisphere unless it says otherwise.
    if (keyword || !letter) {
        const pair = parseGridPair(letter ? `${letter} ${match[3]}` : match[3]);
        if (keyword && pair) {
            const point = fromPair(pair, false);
            if (point) return result(point.lat, point.lon, zoom(pair), "utm");
        }
        if (!letter) return null;
    }

    const pair = parseGridPair(match[3]);
    if (!pair) return null;
    // A latitude band ("12T"), which also says the hemisphere.  "S" is a band in the north: a point which is
    // not in it was given in the southern hemisphere.
    const band = bandLatitudes(letter);
    if (!band) return null;
    let point = fromPair(pair, letter < "N");
    if (point && letter === "S" && !within(point.lat, band, 1)) point = fromPair(pair, true);
    if (!point) return null;
    return result(point.lat, point.lon, zoom(pair), "utm");
}

// --- MGRS / USNG. ---

const MGRS_COLUMNS = ["ABCDEFGH", "JKLMNPQR", "STUVWXYZ"];
const MGRS_ROWS = "ABCDEFGHJKLMNPQRSTUV";

function parseMgrs(text) {
    const match = text.replace(/^(mgrs|usng)\s*:?\s*/i, "")
        .match(/^(\d{1,2})\s*([C-HJ-NP-X])\s*([A-HJ-NP-Z])([A-HJ-NP-V])\s*(\d*)\s*(\d*)$/i);
    if (!match) return null;
    const zone = parseInt(match[1], 10);
    const band = match[2].toUpperCase();
    const column = match[3].toUpperCase(), row = match[4].toUpperCase();
    let digits = match[5] + match[6];
    // Separate eastings and northings have the same number of digits.
    if (match[6] && match[5].length !== match[6].length) return null;
    if (digits.length % 2 || digits.length > 10 || zone < 1 || zone > 60) return null;

    // The 100 km square: its column letters repeat every three zones, its row letters every 2,000 km
    // (offset by five letters in even zones).
    const set = (zone - 1) % 3;
    const columnIndex = MGRS_COLUMNS[set].indexOf(column);
    if (columnIndex < 0) return null;
    const rowIndex = (MGRS_ROWS.indexOf(row) - (zone % 2 === 0 ? 5 : 0) + 20) % 20;
    const precision = digits.length / 2;
    const scale = Math.pow(10, 5 - precision);
    // The middle of the square the digits name.
    const offset = precision ? scale / 2 : 50_000;
    const easting = (columnIndex + 1) * 100_000 + (precision ? parseInt(digits.slice(0, precision), 10) * scale : 0)
        + offset;
    const northingIn2000km = rowIndex * 100_000 + (precision ? parseInt(digits.slice(precision), 10) * scale : 0)
        + offset;

    // Which 2,000 km the row is in: the one that puts the point in its latitude band.
    const latitudes = bandLatitudes(band);
    const south = band < "N";
    for (let k = 0; k < 5; k++) {
        const point = utmToLatLon(zone, south, easting, northingIn2000km + k * 2_000_000);
        if (within(point.lat, latitudes)) return result(point.lat, point.lon, zoomForMeters(scale), "mgrs");
    }
    return null;
}

// --- State Plane. ---

const ROMAN = ["", "i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x"];

// The names a zone is known by, each as lowercase words: "utah central", "ut central", "california iii".
function zoneNames(zone) {
    const states = [zone.state, zone.abbr];
    if (zone.abbr === "PR") states.push("Puerto Rico and Virgin Islands", "Virgin Islands", "VI");
    let labels = [zone.zone];
    const numbered = zone.zone.match(/^zone (\d+)$/i);
    if (numbered) {
        const number = parseInt(numbered[1], 10);
        labels = [numbered[1], ROMAN[number]];
    } else if (zone.abbr === "PR") {
        labels = [""];
    } else if (zone.zone === "Single Zone") {
        labels = ["Single Zone", "Single"];
    }
    const names = [];
    states.forEach(state => labels.forEach(label => names.push(`${state} ${label}`.toLowerCase().trim())));
    return names;
}

let zoneIndex = null;

// Every zone name, longest first, so "Texas North Central" is found before "Texas North".
function zonesByName() {
    if (!zoneIndex) {
        zoneIndex = STATE_PLANE_ZONES
            .flatMap(zone => zoneNames(zone).map(name => ({name, zone})))
            .sort((a, b) => b.name.length - a.name.length);
    }
    return zoneIndex;
}

function parseStatePlane(text) {
    // "Utah State Plane, Central zone" and "NAD83 Utah Central (ftUS)" both name Utah Central.
    const words = text.toLowerCase()
        .replace(/\bnad\s*-?\s*83(?:\s*\(\s*[\w\s]+\))?/g, " ")
        .replace(/\b(?:state\s*plane|spcs?(?:\s*83)?|coordinates?|zone|grid)\b/g, " ")
        .replace(/[()]/g, " ")
        .replace(/(?<!\d),|,(?!\d)/g, " ")
        .replace(/\s+/g, " ")
        .trim();
    const found = zonesByName().find(({name}) => words.startsWith(name) && !/[a-z]/.test(words[name.length] || ""));
    if (!found) return null;

    const pair = parseGridPair(words.slice(found.name.length));
    if (!pair) return null;
    const {zone} = found;
    const footLength = (foot) => foot === "intl" ? INTERNATIONAL_FOOT : US_SURVEY_FOOT;
    const meters = {m: 1, usft: US_SURVEY_FOOT, ift: INTERNATIONAL_FOOT, ft: footLength(zone.foot)}[pair.unit];
    const point = statePlaneToLatLon(zone, pair.easting * meters, pair.northing * meters);
    return result(point.lat, point.lon, zoomForMeters(Math.pow(10, -pair.decimals) * meters), "state_plane");
}

// --- Plus Codes (Open Location Code), full codes only: a short code needs a nearby place to finish it. ---

const PLUS_ALPHABET = "23456789CFGHJMPQRVWX";

function parsePlusCode(text) {
    const match = text.toUpperCase().match(/^([23456789CFGHJMPQRVWX]{8})\+([23456789CFGHJMPQRVWX]{0,7})$/);
    if (!match || match[2].length === 1) return null;
    const code = match[1] + match[2];
    // The first two characters may not point off the map.
    if (PLUS_ALPHABET.indexOf(code[0]) > 8 || PLUS_ALPHABET.indexOf(code[1]) > 17) return null;

    let south = -90, west = -180, height = 400, width = 400;
    const pairs = code.slice(0, 10);
    for (let i = 0; i < pairs.length; i += 2) {
        height /= 20;
        width /= 20;
        south += PLUS_ALPHABET.indexOf(pairs[i]) * height;
        west += PLUS_ALPHABET.indexOf(pairs[i + 1]) * width;
    }
    // After ten characters, each one picks a cell in a grid of 4 rows by 5 columns.
    for (const character of code.slice(10)) {
        const index = PLUS_ALPHABET.indexOf(character);
        height /= 5;
        width /= 4;
        south += Math.floor(index / 4) * height;
        west += (index % 4) * width;
    }
    return result(south + height / 2, west + width / 2, zoomForMeters(height * 111_000), "plus_code");
}

// --- geo: URIs and links from map websites. ---

const NUMBER = "[+-]?\\d+(?:\\.\\d+)?";

function parseLink(text) {
    const pair = (lat, lon, format) => {
        const zoom = zoomForMeters(Math.pow(10, -Math.max(decimals(lat), decimals(lon))) * 111_000);
        return result(parseFloat(lat), parseFloat(lon), zoom, format);
    };
    let match = text.match(new RegExp(`^geo:\\s*(${NUMBER})\\s*,\\s*(${NUMBER})(?:,${NUMBER})?(?:[;?].*)?$`, "i"));
    if (match) return pair(match[1], match[2], "geo_uri");

    if (!/^(https?:\/\/|\/map\b)/i.test(text)) return null;
    // OpenStreetMap's marker ("?mlat=&mlon=") is the place; its "#map=" is only where the view was.
    let lat = text.match(new RegExp(`[?&]mlat=(${NUMBER})`, "i"));
    let lon = text.match(new RegExp(`[?&]mlon=(${NUMBER})`, "i"));
    if (lat && lon) return pair(lat[1], lon[1], "link");
    const patterns = [
        // Google Maps: ".../@40.3574,-111.9001,15z".
        new RegExp(`@(${NUMBER}),(${NUMBER})`),
        // "?q=40.3574,-111.9001", "?ll=", "?center=", "?query=".
        new RegExp(`[?&](?:q|ll|center|query|daddr|destination)=(${NUMBER})(?:,|%2C)\\s*(${NUMBER})`, "i"),
        // OpenStreetMap: "#map=15/40.3574/-111.9001".
        new RegExp(`#map=\\d+(?:\\.\\d+)?/(${NUMBER})/(${NUMBER})`),
    ];
    for (const pattern of patterns) {
        match = text.match(pattern);
        if (match) return pair(match[1], match[2], "link");
    }
    // This map's own links: "/map?lat=40.3574&lon=-111.9001".
    lat = text.match(new RegExp(`[?&#]lat=(${NUMBER})`, "i"));
    lon = text.match(new RegExp(`[?&#](?:lon|lng)=(${NUMBER})`, "i"));
    if (lat && lon) return pair(lat[1], lon[1], "link");
    return null;
}

// The location `text` gives, as {lat, lon, zoom, format}, or null when it is not a location.  `zoom` is how far
// in to show it, from how precisely it was given.
export function parseCoordinates(text) {
    if (typeof text !== "string") return null;
    const normalized = normalize(text);
    if (!normalized || !/\d/.test(normalized)) return null;
    return parseLink(normalized)
        || parsePlusCode(normalized)
        || parseMgrs(normalized)
        || parseDegrees(normalized)
        || parseUtm(normalized)
        || parseStatePlane(normalized);
}
