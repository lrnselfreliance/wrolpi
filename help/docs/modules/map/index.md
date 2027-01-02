# Map

The Map module displays offline vector maps using MapLibre GL JS and PMTiles files. Maps are rendered
in the browser using your device's GPU, providing fast and smooth navigation with layer control.

The module is powered by [Protomaps](https://protomaps.com/) — an open-source system for
self-hosting vector maps from a single PMTiles file.

## More About the Map

| Page | What it covers |
|------|----------------|
| [Map Files](files.md) | Getting map files, subscriptions, the Manage tab, and how file names are handled. |
| [Terrain](terrain.md) | Hillshade and contour lines. |
| [Overlays](overlays.md) | Drawing your own data over the map: power lines, trails, imagery, and their styles and icons. |
| [Exporting a Map as a PDF](export.md) | Printing a 1:24,000 topographic sheet, or carrying it on a phone. |
| [Fallout Simulator](fallout.md) | Where the fallout of nuclear bursts would land, hour by hour, and the weather forecast it uses. |
| [Species](species.md) | The plants and animals seen near a place, and each one's range as dots on the map. |
| [Radio Coverage](radio.md) | Where a transmitter would be heard over the terrain, and where a station could answer it. |
| [ATAK and iTAK](atak.md) | The ATAK tab: adding your map to ATAK or iTAK, taking an area offline, and the tile service. |

## Map Tab

The Map tab displays an interactive map with the following controls:

- **Layer Control** (top-left) — Toggle visibility of map layers: roads, water, buildings,
  land cover, boundaries, labels, [hillshade, contours](terrain.md), and more. Your choices are saved
  between sessions. [Overlays](overlays.md) are listed here too.
- **GPS Location** (top-right) — Request your device's GPS position and center the map on it.
- **Zoom & Navigation** (top-right) — Zoom in/out, rotate, and tilt the map.
- **Fullscreen** (top-right) — Expand the map to fill the entire screen.
- **Export** (top-right, the printer) — Make a PDF of a 1:24,000 topographic sheet. See
  [Exporting a Map as a PDF](export.md).
- **Nuclear** (top-right, ☢) — Simulate the fallout of nuclear bursts. See
  [Fallout Simulator](fallout.md).
- **Species** (top-right, 🌿) — The plants and animals seen near the middle of the map, and where each
  has been seen. See [Species](species.md).
- **Radio** (top-right, 📡) — Where a transmitter you place would be heard, and where a station could
  answer it. See [Radio Coverage](radio.md).
- **Scale Bar** (bottom-left) — Distance scale. Click to toggle between metric and imperial.
- **Dark/Light Mode** — The map automatically matches your WROLPi theme.

### Context Menu

Right-click (or long-press on mobile) anywhere on the map to open the context menu:

- **Copy Coordinates** — Copy the latitude and longitude to your clipboard.
- **Export PNG** — Save a screenshot of the current map view as a PNG file.
  The filename includes the GPS coordinates of the center of the map.
- **Export a 1:24,000 map** — Start a [PDF export](export.md) with the quadrangle
  you clicked already chosen.
- **Add Pin Here** — Place a named pin at that location. In nuclear mode this is **Add Target Here**,
  which adds a [fallout target](fallout.md#targets).
- **Measure distance from here** — Start [measuring a distance](#measuring-distances) at that location.

### Measuring Distances

Measure how far apart places are, in a straight line:

1. Right-click (or long-press on mobile) where the measurement starts and choose
   **Measure distance from here**. A pin's popup also has a **Measure distance** button, which
   measures from (or to) the pin itself.
2. Right-click (or long-press) somewhere else and choose **Measure distance to here**. A line is
   drawn between the two points, labeled with its length.
3. Repeat to add more points. Each leg is labeled with its own length, and the panel at the bottom
   of the map shows the total.

![Measuring a distance, with the elevation of each point](map-measure-distance.png)

With a mouse, a dashed line follows the cursor from the last point, and a note under the cursor
shows how far away it is. Click **Done** (or press Escape) to stop following the cursor and keep
the measurement on the map. **Undo** removes the last point, and **Clear** (or **Clear measurement**
in the context menu) removes the measurement.

Distances are shown in the map's units: switch between **Metric** and **Imperial** under **Layers**.
A distance is measured along the curve of the Earth (a great circle), so a long line appears curved
on the map. It is not the distance along roads or trails.

#### Elevation

When you have downloaded a terrain map, each measured point shows its elevation, each leg shows how
much higher (`+`) or lower (`-`) its end is than its start, and the panel shows the change from the
first point to the last.

Elevations are only as detailed as your terrain map. The standard terrain map has one sample every
few hundred meters, so a narrow summit or ravine may be missed, and the change shown is between the
points only: it is not the total climb along the way.

A measurement is not saved: it is gone when you leave the map.

### Sharing Coordinates

The URL updates as you navigate the map, encoding the current position and zoom level:

```
https://your-wrolpi/map?lat=45.5231&lon=-122.6765&z=12
```

Share this URL to link someone directly to a specific location and zoom level.

### Search

Type in the search box at the top center of the map to find places by name.

- **Place search** — Type a city, town, park, or region name. Results appear in a dropdown
  showing the place name, administrative region (e.g., "Oregon"), and population.
- **Coordinate search** — Type or paste coordinates to navigate directly to that location.
  The map shows them, and puts them in its URL, as decimal degrees (`40.357369,-111.900099`), and
  zooms in as far as their precision allows. These are understood:

    | System | Example |
    |---|---|
    | Decimal degrees | `40.3573686, -111.9000992` or `40.3573686 N 111.9000992 W` |
    | Degrees, decimal minutes | `40° 21.442' N, 111° 54.006' W` or `N40 21.442 W111 54.006` |
    | Degrees, minutes, seconds | `40° 21′ 26.53″ N, 111° 54′ 00.36″ W` or `40 21 26.53 -111 54 0.36` |
    | UTM | `12T 423569 4467811` or `UTM zone 12 N 4,467,811.639 m, E 423,569.319 m` |
    | MGRS / USNG | `12TVK2356967811` or `12T VK 23569 67811` |
    | State Plane (NAD83) | `Utah Central N 2,224,785.632 m, E 466,014.905 m` (feet: add `ft`) |
    | Plus Code | `85GC934X+WX` (full codes only) |
    | Links | `geo:40.3574,-111.9001`, Google Maps and OpenStreetMap links |

  State Plane needs the zone's name (`Texas North Central`, `California zone 3` or `CA III`).
  Coordinates in feet are in the foot the state uses (international or US survey) unless they
  say `usft` or `ift`.
- **Proximity bias** — Results are sorted by proximity to your current map view, so nearby
  places appear first.
- **Prefix matching** — Typing partial names works (e.g., "Port" finds "Portland").
- **Fuzzy fallback** — If no exact match is found, a broader substring search is attempted.

Click a result to fly to that location with a marker and popup. Press Escape to close the
dropdown.

> Search data is extracted from the same PMTiles map files you already have. No additional
> downloads are needed. When search indexes include Wikidata enrichment, results show
> administrative regions (state/province) to help distinguish places with the same name.

## Pins Tab

Map pins let you mark and name important locations. Pins are stored in `map_pins.yaml`
in your media directory and persist across restarts.

### Adding Pins

- Right-click (or long-press on mobile) on the map and select **Add Pin**
- Enter a name and optional description

### Managing Pins

The Pins tab shows a table of all your pins with:

- **Filter** — Type to search pins by name
- **Navigate** — Click the location icon to fly the map to that pin
- **Edit** — Change the pin's name or description
- **Delete** — Remove the pin

### Nuclear Targets

The targets saved by the [fallout simulator](fallout.md) are listed in their own table below your
pins, with each target's weapon, coordinates, and when it was saved. Click the coordinates to fly the
map there, or delete a target. They are kept in `map_nuclear.yaml`, apart from your pins.

## ATAK Tab

The ATAK tab adds your map to ATAK (Android) and iTAK (iPhone), and shows what the tile service is
doing. See [ATAK and iTAK](atak.md).

## Manage Tab

The Manage tab lists your map files and your map subscriptions (see [Map Files](files.md)), and the
weather forecast the [fallout simulator](fallout.md#the-weather-subscription) uses.

## Global Search

Map places also appear in WROLPi's global search. When you search from the navigation bar:

- The **Map** tab shows the number of matching map places alongside Files, Zims, and Other
- Clicking the Map tab displays results as cards with mini map previews showing each location
- Click a card to navigate to that location on the map page
- Results are paginated (12 per page) with the same region and population information

## Standalone Map Viewer

WROLPi also serves the map by itself on port `:8084` (`https://your-wrolpi:8084`), which keeps working
when the main app is unavailable. It shows the same map files, [overlays](overlays.md), styles and icons, with its own layer panel. Its
choices are remembered separately from the main map's. It can not [export a PDF](export.md).
