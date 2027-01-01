import {
    cursorLabel,
    distanceMeters,
    EMPTY_FEATURES,
    formatDistance,
    formatElevation,
    formatElevationChange,
    legCoordinates,
    measureFeatures,
    measureSummary,
    pointAlong,
} from './mapDistance';

const DENVER = {lon: -104.9903, lat: 39.7392};
const BOULDER = {lon: -105.2705, lat: 40.015};
const LONDON = {lon: -0.1276, lat: 51.5072};
const NEW_YORK = {lon: -74.006, lat: 40.7128};

describe('distanceMeters', () => {
    test('a degree of latitude is about 111.2 km', () => {
        expect(distanceMeters({lon: 0, lat: 0}, {lon: 0, lat: 1})).toBeCloseTo(111195, -1);
    });

    test('a degree of longitude is shorter away from the equator', () => {
        const atEquator = distanceMeters({lon: 0, lat: 0}, {lon: 1, lat: 0});
        const at60 = distanceMeters({lon: 0, lat: 60}, {lon: 1, lat: 60});
        expect(at60 / atEquator).toBeCloseTo(0.5, 3);
    });

    test('is the great-circle distance between two cities', () => {
        // London to New York is 5,570 km, within the half percent a sphere is off by.
        expect(distanceMeters(LONDON, NEW_YORK) / 1000).toBeGreaterThan(5540);
        expect(distanceMeters(LONDON, NEW_YORK) / 1000).toBeLessThan(5600);
    });

    test('is the short way across the antimeridian', () => {
        const meters = distanceMeters({lon: 179.5, lat: 0}, {lon: -179.5, lat: 0});
        expect(meters).toBeCloseTo(111195, -1);
        // A point written on the next copy of the world is the same point.
        expect(distanceMeters({lon: 179.5, lat: 0}, {lon: 180.5, lat: 0})).toBeCloseTo(meters, 3);
    });

    test('is nothing between a point and itself', () => {
        expect(distanceMeters(DENVER, DENVER)).toBe(0);
    });
});

describe('pointAlong', () => {
    test('is halfway in distance', () => {
        const middle = pointAlong(LONDON, NEW_YORK, 0.5);
        const whole = distanceMeters(LONDON, NEW_YORK);
        expect(distanceMeters(LONDON, middle)).toBeCloseTo(whole / 2, 0);
        expect(distanceMeters(middle, NEW_YORK)).toBeCloseTo(whole / 2, 0);
        // The great circle over the Atlantic goes north of both cities.
        expect(middle.lat).toBeGreaterThan(LONDON.lat);
    });

    test('of a point and itself is the point', () => {
        expect(pointAlong(DENVER, DENVER, 0.5)).toEqual(DENVER);
    });
});

describe('legCoordinates', () => {
    test('a short leg is a straight line', () => {
        expect(legCoordinates(DENVER, BOULDER)).toEqual([
            [DENVER.lon, DENVER.lat], [BOULDER.lon, BOULDER.lat],
        ]);
    });

    test('a long leg is drawn along the great circle, from one end to the other', () => {
        const line = legCoordinates(LONDON, NEW_YORK);
        expect(line.length).toBeGreaterThan(10);
        expect(line[0]).toEqual([LONDON.lon, LONDON.lat]);
        expect(line[line.length - 1][0]).toBeCloseTo(NEW_YORK.lon, 6);
        expect(line[line.length - 1][1]).toBeCloseTo(NEW_YORK.lat, 6);
        expect(Math.max(...line.map(c => c[1]))).toBeGreaterThan(LONDON.lat);
    });

    test('a leg across the antimeridian does not go around the world', () => {
        const tokyo = {lon: 139.69, lat: 35.68};
        const seattle = {lon: -122.33, lat: 47.61};
        const line = legCoordinates(tokyo, seattle);
        for (let i = 1; i < line.length; i++) {
            expect(Math.abs(line[i][0] - line[i - 1][0])).toBeLessThan(20);
        }
        // Seattle, on the copy of the world east of Tokyo.
        expect(line[line.length - 1][0]).toBeCloseTo(seattle.lon + 360, 6);

        const short = legCoordinates({lon: 179.9, lat: 0}, {lon: -179.9, lat: 0});
        expect(short[1][0]).toBeCloseTo(180.1, 6);
    });
});

describe('formatDistance', () => {
    test('metric', () => {
        expect(formatDistance(0, 'metric')).toBe('0 m');
        expect(formatDistance(849.6, 'metric')).toBe('850 m');
        expect(formatDistance(999.7, 'metric')).toBe('1.00 km');
        expect(formatDistance(2451, 'metric')).toBe('2.45 km');
        expect(formatDistance(24510, 'metric')).toBe('24.5 km');
        expect(formatDistance(1245100, 'metric')).toBe('1,245 km');
    });

    test('imperial', () => {
        expect(formatDistance(100, 'imperial')).toBe('328 ft');
        expect(formatDistance(1609.344, 'imperial')).toBe('1.00 mi');
        expect(formatDistance(400, 'imperial')).toBe('0.25 mi');
        expect(formatDistance(1609.344 * 2500, 'imperial')).toBe('2,500 mi');
    });

    test('nothing is said of what is not a distance', () => {
        expect(formatDistance(NaN, 'metric')).toBe('');
    });
});

describe('elevations', () => {
    test('are read in the unit of the map', () => {
        expect(formatElevation(1250.4, 'metric')).toBe('1,250 m');
        expect(formatElevation(1250.4, 'imperial')).toBe('4,102 ft');
        expect(formatElevation(-86, 'metric')).toBe('-86 m');
        expect(formatElevation(-0.2, 'metric')).toBe('0 m');
        expect(formatElevation(null, 'metric')).toBe('');
    });

    test('a change says which way it is', () => {
        expect(formatElevationChange(170.2, 'metric')).toBe('+170 m');
        expect(formatElevationChange(-35, 'metric')).toBe('-35 m');
        expect(formatElevationChange(-0.3, 'metric')).toBe('+0 m');
        expect(formatElevationChange(100, 'imperial')).toBe('+328 ft');
        expect(formatElevationChange(null, 'metric')).toBe('');
    });
});

describe('measureSummary', () => {
    test('adds the legs up, and the change is the last point over the first', () => {
        const points = [{lon: 0, lat: 0}, {lon: 0, lat: 1}, {lon: 0, lat: 3}];
        const summary = measureSummary(points, [100, 400, 250]);
        expect(summary.legs.map(l => Math.round(l.meters / 1000))).toEqual([111, 222]);
        expect(summary.legs.map(l => l.change)).toEqual([300, -150]);
        expect(summary.meters).toBeCloseTo(summary.legs[0].meters + summary.legs[1].meters, 6);
        expect(summary.change).toBe(150);
    });

    test('a change is not known where an elevation is not', () => {
        const points = [{lon: 0, lat: 0}, {lon: 0, lat: 1}, {lon: 0, lat: 2}];
        const summary = measureSummary(points, [100, null, 250]);
        expect(summary.legs.map(l => l.change)).toEqual([null, null]);
        expect(summary.change).toBe(150);
        expect(measureSummary(points).change).toBeNull();
    });

    test('one point is no distance', () => {
        expect(measureSummary([DENVER], [1600])).toEqual({legs: [], meters: 0, change: null});
    });
});

describe('measureFeatures', () => {
    const kinds = features => features.features.map(f => f.properties.kind);

    test('nothing is drawn of no points', () => {
        expect(measureFeatures([])).toBe(EMPTY_FEATURES);
    });

    test('a leg, its label, and the points', () => {
        const features = measureFeatures([DENVER, BOULDER], [1600, 1655], 'metric');
        expect(kinds(features)).toEqual(['leg', 'label', 'point', 'point']);
        const label = features.features[1];
        expect(label.properties.label).toBe('38.9 km\n+55 m');
        expect(features.features[2].properties.label).toBe('1,600 m');
        expect(features.features[3].geometry.coordinates).toEqual([BOULDER.lon, BOULDER.lat]);
    });

    test('labels are in the unit of the map, and say nothing of an elevation not known', () => {
        const features = measureFeatures([DENVER, BOULDER], [], 'imperial');
        expect(features.features[1].properties.label).toBe('24.2 mi');
        expect(features.features[2].properties.label).toBe('');
    });

    test('the cursor is the end of a dashed line from the last point', () => {
        const cursor = {lon: -105.5, lat: 40.2};
        const features = measureFeatures([DENVER, BOULDER], [], 'metric', cursor);
        const line = features.features[features.features.length - 1];
        expect(line.properties.kind).toBe('cursor');
        expect(line.geometry.coordinates).toEqual([[BOULDER.lon, BOULDER.lat], [cursor.lon, cursor.lat]]);
        // One point is enough for it.
        expect(kinds(measureFeatures([DENVER], [], 'metric', cursor))).toEqual(['point', 'cursor']);
    });

    test('a point is drawn where the line to it ends', () => {
        const features = measureFeatures([{lon: 179.9, lat: 0}, {lon: -179.9, lat: 0}]);
        const points = features.features.filter(f => f.properties.kind === 'point');
        expect(points[1].geometry.coordinates[0]).toBeCloseTo(180.1, 6);
    });
});

describe('cursorLabel', () => {
    const cursor = {lon: 0, lat: 2};

    test('says how far the cursor is from the last point', () => {
        expect(cursorLabel([{lon: 0, lat: 1}], [null], cursor, null, 'metric')).toEqual(['111 km']);
    });

    test('says how much higher or lower the cursor is, where that is known', () => {
        expect(cursorLabel([{lon: 0, lat: 1}], [500], cursor, 420, 'metric')).toEqual(['111 km', '-80 m']);
        expect(cursorLabel([{lon: 0, lat: 1}], [500], cursor, null, 'metric')).toEqual(['111 km']);
    });

    test('says how long the measurement would be, once it has a leg', () => {
        const points = [{lon: 0, lat: 0}, {lon: 0, lat: 1}];
        expect(cursorLabel(points, [], cursor, null, 'metric')).toEqual(['111 km', 'Total 222 km']);
    });

    test('says nothing without a point or a cursor', () => {
        expect(cursorLabel([], [], cursor, null, 'metric')).toEqual([]);
        expect(cursorLabel([{lon: 0, lat: 1}], [], null, null, 'metric')).toEqual([]);
    });
});
