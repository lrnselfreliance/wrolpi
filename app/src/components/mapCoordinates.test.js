import {formatLatLon, parseCoordinates} from './mapCoordinates';
import {STATE_PLANE_ZONES} from './mapStatePlaneZones';
import STATE_PLANE_FIXTURES from './mapStatePlaneZones.fixtures.json';

// One meter is about 0.000009 degrees of latitude.
const METER = 0.00001;

const expectAt = (text, lat, lon, tolerance = METER / 10) => {
    const parsed = parseCoordinates(text);
    expect(parsed).not.toBeNull();
    expect(Math.abs(parsed.lat - lat)).toBeLessThan(tolerance);
    expect(Math.abs(parsed.lon - lon)).toBeLessThan(tolerance);
    return parsed;
};

// A survey mark near Lehi, Utah, written in every way it was published.
const MARK = {lat: 40.3573686, lon: -111.9000992};

describe('decimal degrees', () => {
    test.each([
        '40.3573686, -111.9000992',
        '40.3573686,-111.9000992',
        '40.3573686 -111.9000992',
        '40.3573686, −111.9000992',
        '40.3573686 N, 111.9000992 W',
        '40.3573686N 111.9000992W',
        'N40.3573686 W111.9000992',
        'N 40.3573686, W 111.9000992',
        '40.3573686° N, 111.9000992° W',
        '111.9000992 W, 40.3573686 N',
        'Lat: 40.3573686, Lon: -111.9000992',
        '  40.3573686 ,  -111.9000992  ',
    ])('%s', (text) => {
        expectAt(text, MARK.lat, MARK.lon, 1e-9);
    });

    test('in the southern and eastern hemispheres', () => {
        expectAt('33.8568 S, 151.2153 E', -33.8568, 151.2153, 1e-9);
        expectAt('-33.8568, 151.2153', -33.8568, 151.2153, 1e-9);
    });

    test('are shown closer the more precisely they are given', () => {
        expect(parseCoordinates('40, -111').zoom).toBe(6);
        expect(parseCoordinates('40.36, -111.90').zoom).toBe(10);
        expect(parseCoordinates('40.3574, -111.9001').zoom).toBe(16);
        expect(parseCoordinates('40.3573686, -111.9000992').zoom).toBe(18);
    });
});

describe('degrees and minutes, and degrees minutes seconds', () => {
    test.each([
        ['40° 21′ 26.52687″ N, 111° 54′ 00.35707″ W', 1e-7],
        ['40° 21\' 26.52687" N 111° 54\' 00.35707" W', 1e-7],
        ['40°21\'26.52687"N 111°54\'00.35707"W', 1e-7],
        ['40° 21’ 26.52687” N, 111° 54’ 00.35707” W', 1e-7],
        ['40° 21\' 26.52687\'\' N, 111° 54\' 00.35707\'\' W', 1e-7],
        ['N 40 21 26.52687 W 111 54 00.35707', 1e-7],
        ['40 21 26.52687 -111 54 00.35707', 1e-7],
        ['40° 21\' 26.52687" -111° 54\' 00.35707"', 1e-7],
        ['N40 21.44211 W111 54.00595', 2e-7],
        ['40° 21.44211\' N, 111° 54.00595\' W', 2e-7],
        ['40 21.44211, -111 54.00595', 2e-7],
    ])('%s', (text, tolerance) => {
        expectAt(text, MARK.lat, MARK.lon, tolerance);
    });

    test('a whole second is shown about as closely as a ten meter UTM coordinate', () => {
        expect(parseCoordinates('40 21 26 N 111 54 0 W').zoom).toBe(16);
        expect(parseCoordinates('40 21 N 111 54 W').zoom).toBe(10);
    });

    test.each([
        '40 61 0 N 111 54 0 W',       // Sixty minutes.
        '40 21 60 N 111 54 0 W',      // Sixty seconds.
        '40.5 21 N 111 54 W',         // A fraction of a degree, then minutes.
        '40 -21 N 111 54 W',          // Negative minutes.
        '40 N 41 S',                  // Two latitudes.
        '40 21 26 N 40 W 111',        // A hemisphere in the middle of a coordinate.
        '40 21 26 -111 54',           // Odd numbers, no way to split them.
    ])('not %s', (text) => {
        expect(parseCoordinates(text)).toBeNull();
    });
});

describe('UTM', () => {
    test.each([
        '12T 423569.319 4467811.639',
        '12T 423569 4467811',
        '12 T 423569 4467811',
        '12N 423569.319 4467811.639',
        'UTM zone 12 N 4,467,811.639 m, E 423,569.319 m',
        'UTM zone 12, N 4,467,811.639 m, E 423,569.319 m',
        'UTM 12 423569.319 4467811.639',
        '12T 423569mE 4467811mN',
        '12T 423569 m E 4467811 m N',
        '12T E 423569 N 4467811',
        '12T 4467811.639 423569.319',
        '12T 423,569.319 4,467,811.639',
    ])('%s', (text) => {
        expectAt(text, MARK.lat, MARK.lon, 2 * METER);
    });

    // Reference points from PROJ, around the world.
    test.each([
        ['56H 334900.57 6252288.753', -33.8568, 151.2153],
        ['27W 454138.377 7113689.869', 64.1466, -21.9426],
        ['19F 544805.097 3927029.885', -54.8019, -68.303],
        ['48N 372268.795 142645.981', 1.2903, 103.8519],
        ['17M 778265.778 9944681.96', -0.5, -78.5],
        ['30U 699567.54 5709427.563', 51.5007, -0.1246],
        ['33X 514278.715 8683355.469', 78.2232, 15.6267],
    ])('%s', (text, lat, lon) => {
        expectAt(text, lat, lon, METER / 10);
    });

    test('band S is in the north, unless the point is not in it', () => {
        // Tokyo is in band S.
        expectAt('54S 386437.603 3946808.155', 35.6586, 139.7454, METER / 10);
        // Sydney given with "S" for south.
        expectAt('56S 334900.57 6252288.753', -33.8568, 151.2153, METER / 10);
    });

    test.each([
        '61T 423569 4467811',          // No zone 61.
        '12T 423569',                  // No northing.
        '12T 1423569 4467811',         // Off the zone.
        '12I 423569 4467811',          // No band I.
        '12 423569 4467811',           // A zone with no band needs "UTM".
        '12T 423569 ft 4467811 ft',    // UTM is in meters.
        '12T N 423569 N 4467811',      // Two northings.
    ])('not %s', (text) => {
        expect(parseCoordinates(text)).toBeNull();
    });
});

describe('MGRS', () => {
    test.each([
        ['12TVK2356967811', 40.3573686, -111.9000992],
        ['12T VK 23569 67811', 40.3573686, -111.9000992],
        ['12tvk 23569 67811', 40.3573686, -111.9000992],
        ['MGRS 12TVK2356967811', 40.3573686, -111.9000992],
        ['56HLH3490052288', -33.8568, 151.2153],
        ['27WVM5413813689', 64.1466, -21.9426],
        ['19FEV4480527029', -54.8019, -68.303],
        ['48NUG7226842645', 1.2903, 103.8519],
        ['54SUE8643746808', 35.6586, 139.7454],
        ['33XWG1427883355', 78.2232, 15.6267],
        ['17MQV7826544681', -0.5, -78.5],
        ['30UXC9956709427', 51.5007, -0.1246],
        // The Washington Monument, the example in the USNG standard.
        ['18S UJ 23487 06483', 38.8895, -77.0352],
    ])('%s', (text, lat, lon) => {
        expectAt(text, lat, lon, 2 * METER);
    });

    test('a coarser reference is the middle of its square, shown further out', () => {
        const fine = parseCoordinates('12TVK2356967811');
        const tenMeters = expectAt('12TVK23566781', fine.lat, fine.lon, 10 * METER);
        const kilometer = expectAt('12TVK2367', fine.lat, fine.lon, 1000 * METER);
        expect([fine.zoom, tenMeters.zoom, kilometer.zoom]).toEqual([18, 16, 10]);
    });

    test.each([
        '12TVK235696781',     // Odd digits.
        '12TVK 2356 67811',   // Uneven easting and northing.
        '12TAK2356967811',    // Column A is not used in zone 12.
        '12TVW2356967811',    // Row W does not exist.
    ])('not %s', (text) => {
        expect(parseCoordinates(text)).toBeNull();
    });
});

describe('State Plane', () => {
    test.each([
        'Utah Central N 2,224,785.632 m, E 466,014.905 m',
        'Utah State Plane, Central zone N 2,224,785.632 m, E 466,014.905 m',
        'NAD83(2011) Utah Central 466014.905 2224785.632',
        'UT Central 466014.905 2224785.632',
        'utah central 466014.905m E 2224785.632m N',
        'Utah Central 1528917.234 7299150.861 ftUS',
        'Utah Central 1528917.234 7299150.861 US survey feet',
        'Utah Central 1528917.234 7299150.861 ft',
    ])('%s', (text) => {
        const parsed = expectAt(text, MARK.lat, MARK.lon, 2 * METER);
        expect(parsed.format).toBe('state_plane');
    });

    test('feet are international feet in states which use them', () => {
        // Arizona Central's origin, offset 10,000 feet east.
        const international = parseCoordinates('Arizona Central 710000 0 ft');
        const survey = parseCoordinates('Arizona Central 710000 0 usft');
        expect(international.lon).not.toBeCloseTo(survey.lon, 7);
        expectAt('Arizona Central 710000 0 ift', international.lat, international.lon, 1e-9);
    });

    test('a longer zone name wins over the name it starts with', () => {
        const northCentral = parseCoordinates('Texas North Central 600000 2000000');
        expectAt('Texas North Central 600000 2000000', 31.6666667, -98.5, METER);
        expect(northCentral.format).toBe('state_plane');
    });

    test('every zone, at points PROJ placed in it', () => {
        const byEpsg = Object.fromEntries(STATE_PLANE_ZONES.map(zone => [zone.epsg, zone]));
        expect(STATE_PLANE_FIXTURES.length).toBe(STATE_PLANE_ZONES.length * 3);
        STATE_PLANE_FIXTURES.forEach(({epsg, lat, lon, e, n}) => {
            const zone = byEpsg[epsg];
            const name = zone.abbr === 'PR' ? 'Puerto Rico' : `${zone.state} ${zone.zone}`;
            const parsed = parseCoordinates(`${name} ${e} ${n}`);
            if (!parsed || Math.abs(parsed.lat - lat) > METER / 10 || Math.abs(parsed.lon - lon) > METER / 10) {
                throw new Error(`${name} ${e} ${n}: expected ${lat},${lon} got ${JSON.stringify(parsed)}`);
            }
        });
    });

    test.each([
        'Utah 466014.905 2224785.632',          // Utah has three zones.
        'Utah Centralia 466014.905 2224785.632',
        'Utah Central 466014.905',
        'Utah Central 466014.905 2224785.632 ft m',
    ])('not %s', (text) => {
        expect(parseCoordinates(text)).toBeNull();
    });
});

describe('Plus Codes', () => {
    test.each([
        ['85GC934X+WX', 40.3573686, -111.9000992, 0.00025],
        ['85gc934x+wxr', 40.3573686, -111.9000992, 0.00005],
        ['4RRH46V8+74', -33.8568, 151.2153, 0.00025],
        ['67F3GG22+22', -0.5, -78.5, 0.00025],
        ['9C3XGV2G+75J', 51.5007, -0.1246, 0.00005],
    ])('%s', (text, lat, lon, tolerance) => {
        expectAt(text, lat, lon, tolerance);
    });

    test.each([
        '934X+WX',        // A short code needs a place to finish it.
        '85GC934X+W',     // One character after the plus.
        'X5GC934X+WX',    // Off the map.
    ])('not %s', (text) => {
        expect(parseCoordinates(text)).toBeNull();
    });
});

describe('links', () => {
    test.each([
        'geo:40.3573686,-111.9000992',
        'geo:40.3573686,-111.9000992,1372;u=5',
        'https://www.google.com/maps/@40.3573686,-111.9000992,15z',
        'https://www.google.com/maps?q=40.3573686,-111.9000992',
        'https://www.openstreetmap.org/#map=15/40.3573686/-111.9000992',
        'https://www.openstreetmap.org/?mlat=40.3573686&mlon=-111.9000992#map=15/40.35/-111.90',
        '/map?lat=40.3573686&lon=-111.9000992&z=14',
    ])('%s', (text) => {
        expectAt(text, MARK.lat, MARK.lon, 1e-9);
    });
});

describe('not coordinates', () => {
    test.each([
        '', '   ', 'Salt Lake City', 'Main St', 'pizza near 84043', '84043', '2024', 'N', 'NE 5th',
        '91, 0', '0, 181', 'I-15 exit 282', 'Hwy 89 N', null, undefined, 42,
    ])('%s', (text) => {
        expect(parseCoordinates(text)).toBeNull();
    });
});

describe('formatLatLon', () => {
    test('is six decimal places at most, with no spaces', () => {
        expect(formatLatLon(40.35736857154, -111.90009919)).toBe('40.357369,-111.900099');
        expect(formatLatLon(44.3, -111.4)).toBe('44.3,-111.4');
        expect(formatLatLon(-0.0000001, 0)).toBe('0,0');
    });
});
