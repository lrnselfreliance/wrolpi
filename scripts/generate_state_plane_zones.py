"""Generate the State Plane zone table (app/src/components/mapStatePlaneZones.js) and its test fixtures
(app/src/components/mapStatePlaneZones.fixtures.json) from the EPSG database.

Not run on a WROLPi: the table is committed.  Needs pyproj, which WROLPi does not depend on, so run it from a
throwaway virtualenv:

    python3 -m venv /tmp/projvenv && /tmp/projvenv/bin/pip install pyproj
    /tmp/projvenv/bin/python scripts/generate_state_plane_zones.py \\
        app/src/components/mapStatePlaneZones.js app/src/components/mapStatePlaneZones.fixtures.json
"""
import json
import re
import sys
import warnings

warnings.filterwarnings("ignore")
from pyproj import CRS, Transformer
from pyproj.database import query_crs_info
from pyproj.enums import PJType

ABBR = {"Alabama": "AL", "Alaska": "AK", "Arizona": "AZ", "Arkansas": "AR", "California": "CA", "Colorado": "CO",
        "Connecticut": "CT", "Delaware": "DE", "Florida": "FL", "Georgia": "GA", "Hawaii": "HI", "Idaho": "ID",
        "Illinois": "IL", "Indiana": "IN", "Iowa": "IA", "Kansas": "KS", "Kentucky": "KY", "Louisiana": "LA",
        "Maine": "ME", "Maryland": "MD", "Massachusetts": "MA", "Michigan": "MI", "Minnesota": "MN",
        "Mississippi": "MS", "Missouri": "MO", "Montana": "MT", "Nebraska": "NE", "Nevada": "NV",
        "New Hampshire": "NH", "New Jersey": "NJ", "New Mexico": "NM", "New York": "NY", "North Carolina": "NC",
        "North Dakota": "ND", "Ohio": "OH", "Oklahoma": "OK", "Oregon": "OR", "Pennsylvania": "PA",
        "Puerto Rico": "PR", "Rhode Island": "RI", "South Carolina": "SC", "South Dakota": "SD", "Tennessee": "TN",
        "Texas": "TX", "Utah": "UT", "Vermont": "VT", "Virginia": "VA", "Washington": "WA", "West Virginia": "WV",
        "Wisconsin": "WI", "Wyoming": "WY"}
SKIP = {32159}  # Wyoming Lambert is a statewide system, not an SPCS83 zone.

names = {int(i.code): (i.name, i.deprecated) for i in query_crs_info(auth_name="EPSG", pj_types=PJType.PROJECTED_CRS)}
codes = [c for c in list(range(26929, 26999)) + list(range(32100, 32162)) + [32199, 2205, 3088]
         if c in names and not names[c][1] and names[c][0].startswith("NAD83 / ") and c not in SKIP]
feet = {}
for c, (n, dep) in names.items():
    m = re.match(r"NAD83 / (.*) \((ftUS|ft)\)$", n)
    if m and not dep:
        feet.setdefault(m.group(1), set()).add(m.group(2))

PARAM_KEYS = {
    "Latitude of false origin": "lat0", "Latitude of natural origin": "lat0", "Latitude of projection centre": "lat0",
    "Longitude of false origin": "lon0", "Longitude of natural origin": "lon0", "Longitude of projection centre": "lon0",
    "Latitude of 1st standard parallel": "lat1", "Latitude of 2nd standard parallel": "lat2",
    "Scale factor at natural origin": "k0", "Scale factor at projection centre": "k0",
    "Easting at false origin": "x0", "False easting": "x0", "Northing at false origin": "y0", "False northing": "y0",
    "Azimuth at projection centre": "alpha", "Angle from Rectified to Skew Grid": "gamma",
}
METHODS = {"Lambert Conic Conformal (2SP)": "lcc", "Transverse Mercator": "tmerc",
           "Hotine Oblique Mercator (variant A)": "omerc"}

zones, fixtures = [], []
for c in sorted(codes, key=lambda c: names[c][0]):
    crs = CRS.from_epsg(c)
    name = names[c][0][len("NAD83 / "):]
    state = next(s for s in sorted(ABBR, key=len, reverse=True) if name.startswith(s))
    label = name[len(state):].strip()
    conv = crs.to_json_dict()["conversion"]
    params = {PARAM_KEYS[p["name"]]: p["value"] for p in conv["parameters"]}
    assert all((p["unit"] if isinstance(p["unit"], str) else p["unit"]["name"]) in ("degree", "metre", "unity") for p in conv["parameters"]), name
    f = feet.get(name, set())
    zone = {"epsg": c, "state": state, "abbr": ABBR[state], "zone": label, "proj": METHODS[conv["method"]["name"]],
            **params, "foot": "intl" if f == {"ft"} else "us"}
    zones.append(zone)
    # Fixture points: the center and two opposite corners (inset) of the zone's area of use.
    aou = crs.area_of_use
    to_xy = Transformer.from_crs(4269, c, always_xy=True)
    # An area of use across the antimeridian (Alaska zone 10) has its east edge west of its west edge.
    east = aou.east + 360 if aou.east < aou.west else aou.east
    for fx, fy in ((0.5, 0.5), (0.15, 0.15), (0.85, 0.85)):
        lon = aou.west + (east - aou.west) * fx
        lon = lon - 360 if lon > 180 else lon
        lat = aou.south + (aou.north - aou.south) * fy
        e, n = to_xy.transform(lon, lat)
        fixtures.append({"epsg": c, "lat": round(lat, 9), "lon": round(lon, 9), "e": round(e, 4), "n": round(n, 4)})

lines = ["// Generated from the EPSG database by scripts/generate_state_plane_zones.py; do not edit by hand.",
         "// NAD83 State Plane Coordinate System zones; lengths are meters, angles are degrees.",
         "// `foot` is the foot a zone's coordinates are given in when written in feet.",
         "export const STATE_PLANE_ZONES = ["]
for z in zones:
    lines.append("    " + json.dumps(z, separators=(", ", ": ")) + ",")
lines.append("];")
open(sys.argv[1], "w").write("\n".join(lines) + "\n")
json.dump(fixtures, open(sys.argv[2], "w"), separators=(",", ":"))
print(len(zones), "zones", len(fixtures), "fixtures")
