#!/usr/bin/env python3
"""Make the table of the NAD83 State Plane zones which the map's search reads coordinates in
(app/src/components/mapStatePlaneZones.js), and the points its tests check every zone with
(app/src/components/mapStatePlaneZones.fixtures.json).

Both are from the EPSG database, read with pyproj, which WROLPi does not need otherwise, so it is run by hand
from a throwaway virtualenv:

    python3 -m venv /tmp/projvenv && /tmp/projvenv/bin/pip install pyproj
    /tmp/projvenv/bin/python wrolpi/scripts/build_state_plane_zones.py

The test points are converted by PROJ, so the tests compare WROLPi's own projections to it.
"""
import json
import pathlib
import re
import warnings

from pyproj import CRS, Transformer
from pyproj.database import query_crs_info
from pyproj.enums import PJType

COMPONENTS = pathlib.Path(__file__).resolve().parents[2] / 'app/src/components'
TABLE = COMPONENTS / 'mapStatePlaneZones.js'
FIXTURES = COMPONENTS / 'mapStatePlaneZones.fixtures.json'

ABBREVIATIONS = {
    'Alabama': 'AL', 'Alaska': 'AK', 'Arizona': 'AZ', 'Arkansas': 'AR', 'California': 'CA', 'Colorado': 'CO',
    'Connecticut': 'CT', 'Delaware': 'DE', 'Florida': 'FL', 'Georgia': 'GA', 'Hawaii': 'HI', 'Idaho': 'ID',
    'Illinois': 'IL', 'Indiana': 'IN', 'Iowa': 'IA', 'Kansas': 'KS', 'Kentucky': 'KY', 'Louisiana': 'LA',
    'Maine': 'ME', 'Maryland': 'MD', 'Massachusetts': 'MA', 'Michigan': 'MI', 'Minnesota': 'MN',
    'Mississippi': 'MS', 'Missouri': 'MO', 'Montana': 'MT', 'Nebraska': 'NE', 'Nevada': 'NV',
    'New Hampshire': 'NH', 'New Jersey': 'NJ', 'New Mexico': 'NM', 'New York': 'NY', 'North Carolina': 'NC',
    'North Dakota': 'ND', 'Ohio': 'OH', 'Oklahoma': 'OK', 'Oregon': 'OR', 'Pennsylvania': 'PA',
    'Puerto Rico': 'PR', 'Rhode Island': 'RI', 'South Carolina': 'SC', 'South Dakota': 'SD', 'Tennessee': 'TN',
    'Texas': 'TX', 'Utah': 'UT', 'Vermont': 'VT', 'Virginia': 'VA', 'Washington': 'WA', 'West Virginia': 'WV',
    'Wisconsin': 'WI', 'Wyoming': 'WY',
}
# The EPSG codes of the zones in meters.  Among them, Wyoming Lambert is a statewide system, not a zone.
ZONE_CODES = set(range(26929, 26999)) | set(range(32100, 32162)) | {32199, 2205, 3088}
NOT_ZONES = {32159}

PARAMETERS = {
    'Latitude of false origin': 'lat0', 'Latitude of natural origin': 'lat0', 'Latitude of projection centre': 'lat0',
    'Longitude of false origin': 'lon0', 'Longitude of natural origin': 'lon0',
    'Longitude of projection centre': 'lon0',
    'Latitude of 1st standard parallel': 'lat1', 'Latitude of 2nd standard parallel': 'lat2',
    'Scale factor at natural origin': 'k0', 'Scale factor at projection centre': 'k0',
    'Easting at false origin': 'x0', 'False easting': 'x0', 'Northing at false origin': 'y0', 'False northing': 'y0',
    'Azimuth at projection centre': 'alpha', 'Angle from Rectified to Skew Grid': 'gamma',
}
METHODS = {
    'Lambert Conic Conformal (2SP)': 'lcc',
    'Transverse Mercator': 'tmerc',
    'Hotine Oblique Mercator (variant A)': 'omerc',
}
# Where in a zone's area of use its test points are: the middle, and two opposite corners (inset).
TEST_POINTS = ((0.5, 0.5), (0.15, 0.15), (0.85, 0.85))


def read_crs_names() -> dict:
    """The name of every current projected CRS in the EPSG database, by code."""
    return {int(i.code): i.name for i in query_crs_info(auth_name='EPSG', pj_types=PJType.PROJECTED_CRS)
            if not i.deprecated}


def feet_by_zone(names: dict) -> dict:
    """The feet each zone is also defined in: 'ft' (international) and/or 'ftUS' (US survey)."""
    feet = {}
    for name in names.values():
        if match := re.match(r'NAD83 / (.*) \((ftUS|ft)\)$', name):
            feet.setdefault(match.group(1), set()).add(match.group(2))
    return feet


def unit_name(parameter: dict) -> str:
    unit = parameter['unit']
    return unit if isinstance(unit, str) else unit['name']


def build_zone(code: int, name: str, feet: set) -> dict:
    crs = CRS.from_epsg(code)
    state = next(s for s in sorted(ABBREVIATIONS, key=len, reverse=True) if name.startswith(s))
    conversion = crs.to_json_dict()['conversion']
    # The table is in degrees and meters, which WROLPi's projections take.
    if any(unit_name(p) not in ('degree', 'metre', 'unity') for p in conversion['parameters']):
        raise ValueError(f'{name} has a parameter in an unexpected unit')
    return {
        'epsg': code, 'state': state, 'abbr': ABBREVIATIONS[state], 'zone': name[len(state):].strip(),
        'proj': METHODS[conversion['method']['name']],
        **{PARAMETERS[p['name']]: p['value'] for p in conversion['parameters']},
        # A state which defines its zones only in international feet uses that foot; the others, the US survey foot.
        'foot': 'intl' if feet == {'ft'} else 'us',
    }


def build_test_points(code: int) -> list:
    crs = CRS.from_epsg(code)
    area = crs.area_of_use
    to_grid = Transformer.from_crs(4269, code, always_xy=True)
    # An area of use across the antimeridian (Alaska zone 10) has its east edge west of its west edge.
    east = area.east + 360 if area.east < area.west else area.east
    points = []
    for across, up in TEST_POINTS:
        lon = area.west + (east - area.west) * across
        lon = lon - 360 if lon > 180 else lon
        lat = area.south + (area.north - area.south) * up
        e, n = to_grid.transform(lon, lat)
        points.append({'epsg': code, 'lat': round(lat, 9), 'lon': round(lon, 9), 'e': round(e, 4), 'n': round(n, 4)})
    return points


def write_table(zones: list):
    lines = [
        '// Generated from the EPSG database by wrolpi/scripts/build_state_plane_zones.py; do not edit by hand.',
        '// NAD83 State Plane Coordinate System zones; lengths are meters, angles are degrees.',
        "// `foot` is the foot a zone's coordinates are given in when written in feet.",
        'export const STATE_PLANE_ZONES = [',
        *(f'    {json.dumps(zone, separators=(", ", ": "))},' for zone in zones),
        '];',
    ]
    TABLE.write_text('\n'.join(lines) + '\n')


def main():
    # pyproj warns that some CRS lose information as PROJ strings; this reads its JSON, which loses none.
    warnings.filterwarnings('ignore')
    names = read_crs_names()
    feet = feet_by_zone(names)
    codes = sorted((code for code in ZONE_CODES - NOT_ZONES
                    if code in names and names[code].startswith('NAD83 / ')), key=lambda code: names[code])

    zones, points = [], []
    for code in codes:
        name = names[code][len('NAD83 / '):]
        zones.append(build_zone(code, name, feet.get(name, set())))
        points.extend(build_test_points(code))

    write_table(zones)
    FIXTURES.write_text(json.dumps(points, separators=(',', ':')))
    print(f'{len(zones)} zones, {len(points)} test points')


if __name__ == '__main__':
    main()
