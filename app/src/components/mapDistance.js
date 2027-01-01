// Measuring on the map: how far apart points are, how much higher or lower one is than another, and
// what the map draws of a measurement.  No map and no React here: only what can be worked out.

// The mean radius of the Earth (IUGG), which a great-circle distance is worked out with.  The Earth
// is not a sphere: a distance is within about 0.5% of the true one.
const EARTH_RADIUS_METERS = 6371008.8;
const METERS_PER_MILE = 1609.344;
const FEET_PER_METER = 3.28084;
const RAD = Math.PI / 180;
// A leg longer than this is drawn as the curve it is on the map; a shorter one is straight enough.
const CURVE_OVER_METERS = 50_000;
const CURVE_STEP_METERS = 25_000;
const MOST_CURVE_STEPS = 128;

export const EMPTY_FEATURES = {type: "FeatureCollection", features: []};

// The great-circle distance (m) between two points ({lon, lat}, degrees).
export function distanceMeters(a, b) {
    const dLat = (b.lat - a.lat) * RAD;
    const dLon = (b.lon - a.lon) * RAD;
    const h = Math.sin(dLat / 2) ** 2
        + Math.cos(a.lat * RAD) * Math.cos(b.lat * RAD) * Math.sin(dLon / 2) ** 2;
    return 2 * EARTH_RADIUS_METERS * Math.asin(Math.min(1, Math.sqrt(h)));
}

// The longitude which is `lon`, as near to `near` as it can be written (190 rather than -170).  A
// line across the antimeridian is drawn across it, and not the long way around the world.
function lonNear(lon, near) {
    return lon + Math.round((near - lon) / 360) * 360;
}

// The point which is the share `t` (0 to 1) of the way along the great circle from `a` to `b`.
export function pointAlong(a, b, t) {
    const [lat1, lon1, lat2, lon2] = [a.lat * RAD, a.lon * RAD, b.lat * RAD, b.lon * RAD];
    const angle = distanceMeters(a, b) / EARTH_RADIUS_METERS;
    // Points which are the same, or opposite each other: there is no one great circle between them.
    if (angle < 1e-9 || Math.abs(Math.sin(angle)) < 1e-9) {
        return {lon: a.lon + (lonNear(b.lon, a.lon) - a.lon) * t, lat: a.lat + (b.lat - a.lat) * t};
    }
    const fa = Math.sin((1 - t) * angle) / Math.sin(angle);
    const fb = Math.sin(t * angle) / Math.sin(angle);
    const x = fa * Math.cos(lat1) * Math.cos(lon1) + fb * Math.cos(lat2) * Math.cos(lon2);
    const y = fa * Math.cos(lat1) * Math.sin(lon1) + fb * Math.cos(lat2) * Math.sin(lon2);
    const z = fa * Math.sin(lat1) + fb * Math.sin(lat2);
    return {
        lon: lonNear(Math.atan2(y, x) / RAD, a.lon),
        lat: Math.atan2(z, Math.sqrt(x * x + y * y)) / RAD,
    };
}

// The line drawn from `a` to `b`: [[lon, lat], ...], along the great circle which is measured.
export function legCoordinates(a, b) {
    const meters = distanceMeters(a, b);
    const end = {lon: lonNear(b.lon, a.lon), lat: b.lat};
    if (meters <= CURVE_OVER_METERS) return [[a.lon, a.lat], [end.lon, end.lat]];
    const steps = Math.min(MOST_CURVE_STEPS, Math.ceil(meters / CURVE_STEP_METERS));
    const coordinates = [[a.lon, a.lat]];
    for (let i = 1; i <= steps; i++) {
        const p = pointAlong(a, b, i / steps);
        // Each longitude near the one before it: the curve may cross the antimeridian on its way.
        coordinates.push([lonNear(p.lon, coordinates[i - 1][0]), p.lat]);
    }
    return coordinates;
}

const grouped = (n, digits = 0) =>
    n.toLocaleString("en-US", {minimumFractionDigits: digits, maximumFractionDigits: digits});

// A distance as it is read: "850 m", "2.45 km", "24.5 km", "1,245 km"; or "850 ft", "0.45 mi".
export function formatDistance(meters, scaleUnit) {
    if (!Number.isFinite(meters)) return "";
    const imperial = scaleUnit === "imperial";
    const small = imperial ? meters * FEET_PER_METER : meters;
    // As many of the small unit as this are read in the large one: 1,000 meters, and 1,000 feet.
    if (Math.round(small) < 1000) return `${Math.round(small)} ${imperial ? "ft" : "m"}`;
    const large = imperial ? meters / METERS_PER_MILE : meters / 1000;
    const digits = large < 10 ? 2 : large < 100 ? 1 : 0;
    return `${grouped(large, digits)} ${imperial ? "mi" : "km"}`;
}

// How high a point is, as it is read: "1,250 m" or "4,101 ft".
export function formatElevation(meters, scaleUnit) {
    if (!Number.isFinite(meters)) return "";
    const imperial = scaleUnit === "imperial";
    // No "-0": a point a hand's width under the sea is at sea level.
    const value = Math.round(imperial ? meters * FEET_PER_METER : meters) || 0;
    return `${grouped(value)} ${imperial ? "ft" : "m"}`;
}

// How much higher (+) or lower (-) the end is than the start: "+170 m", "-35 ft".  Plain characters:
// the map's own fonts draw this too.
export function formatElevationChange(meters, scaleUnit) {
    if (!Number.isFinite(meters)) return "";
    const imperial = scaleUnit === "imperial";
    const value = Math.round(imperial ? meters * FEET_PER_METER : meters) || 0;
    return `${value < 0 ? "-" : "+"}${grouped(Math.abs(value))} ${imperial ? "ft" : "m"}`;
}

// How much higher `to` (m) is than `from` (m), or null when either is not known.
export function elevationChange(from, to) {
    return Number.isFinite(from) && Number.isFinite(to) ? to - from : null;
}

// What is known of a measurement through `points` ([{lon, lat}]), whose elevations are `elevations`
// (m, or null where not known; one for each point):
// {legs: [{meters, change (m, or null)}], meters (all the legs), change (last point over the first)}.
export function measureSummary(points, elevations = []) {
    const legs = [];
    for (let i = 1; i < points.length; i++) {
        legs.push({
            meters: distanceMeters(points[i - 1], points[i]),
            change: elevationChange(elevations[i - 1], elevations[i]),
        });
    }
    return {
        legs,
        meters: legs.reduce((sum, leg) => sum + leg.meters, 0),
        change: points.length > 1 ? elevationChange(elevations[0], elevations[points.length - 1]) : null,
    };
}

// What is said of one leg: its length, and how much higher or lower its end is where that is known.
export function legLabel(leg, scaleUnit) {
    const distance = formatDistance(leg.meters, scaleUnit);
    return leg.change === null ? distance : `${distance}\n${formatElevationChange(leg.change, scaleUnit)}`;
}

// What the map draws of a measurement, as GeoJSON features told apart by `kind`:
//   "leg": the line between two points;
//   "point": a measured point, with `label` (how high it is) where that is known;
//   "label": the middle of a leg, with `label` (how long it is, and how much it climbs);
//   "cursor": the line from the last point to `cursor` ({lon, lat}), the point not yet chosen.
export function measureFeatures(points, elevations = [], scaleUnit = "metric", cursor = null) {
    if (!points.length) return EMPTY_FEATURES;
    const {legs} = measureSummary(points, elevations);
    const features = [];
    // Each point is drawn where its line ends: on the copy of the world the point before it is on.
    const placed = [points[0]];
    for (let i = 1; i < points.length; i++) {
        const coordinates = legCoordinates(placed[i - 1], points[i]);
        const [lon, lat] = coordinates[coordinates.length - 1];
        placed.push({lon, lat});
        features.push({type: "Feature", properties: {kind: "leg"}, geometry: {type: "LineString", coordinates}});
        const middle = pointAlong(placed[i - 1], points[i], 0.5);
        features.push({
            type: "Feature",
            properties: {kind: "label", label: legLabel(legs[i - 1], scaleUnit)},
            geometry: {type: "Point", coordinates: [middle.lon, middle.lat]},
        });
    }
    placed.forEach((p, i) => features.push({
        type: "Feature",
        properties: {kind: "point", label: formatElevation(elevations[i], scaleUnit)},
        geometry: {type: "Point", coordinates: [p.lon, p.lat]},
    }));
    if (cursor) {
        features.push({
            type: "Feature",
            properties: {kind: "cursor"},
            geometry: {type: "LineString", coordinates: legCoordinates(placed[placed.length - 1], cursor)},
        });
    }
    return {type: "FeatureCollection", features};
}

// What is said under the cursor of the point not yet chosen: how far it is from the last point, how
// much higher or lower it is (`cursorElevation` m, where known), and how long the measurement would
// be with it when it already has a leg.
export function cursorLabel(points, elevations, cursor, cursorElevation, scaleUnit) {
    if (!points.length || !cursor) return [];
    const last = points.length - 1;
    const meters = distanceMeters(points[last], cursor);
    const lines = [formatDistance(meters, scaleUnit)];
    const change = elevationChange(elevations[last], cursorElevation);
    if (change !== null) lines.push(formatElevationChange(change, scaleUnit));
    if (points.length > 1) {
        lines.push(`Total ${formatDistance(measureSummary(points).meters + meters, scaleUnit)}`);
    }
    return lines;
}
