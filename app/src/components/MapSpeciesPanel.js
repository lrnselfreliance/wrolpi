import React, {useCallback, useEffect, useRef, useState} from "react";
import {Link} from "react-router";
import {getSpecies, getSpeciesRange, searchSpecies} from "../api";
import {Button, Select, TextInput} from "./ui";

// The map's species view: what plants and animals have been seen around the middle of the map (or are named
// what was searched), from the downloaded iNaturalist packs; and a species' range, drawn as dots.

export const RANGE_SOURCES = {low: "species-range-low", high: "species-range-high"};
export const RANGE_LAYERS = {low: "species-range-low", high: "species-range-high"};
// Below this zoom the range is the 0.1° grid of every observation; from it, the 0.02° grid of the precise ones.
export const HIGH_ZOOM = 7;
// Map data, not app chrome: one strong color that reads on every basemap.
const DOT_COLOR = "#d9480f";
export const RADII = [10, 30, 100];
const DEFAULT_RADIUS = 30;
// The list follows the map: it is asked again this long after the map stops moving.
const MOVE_DELAY_MS = 400;
// The panel floats over the map (z-index 1002); its dropdowns open above it.
const DROPDOWN = {zIndex: 1100};

const number = (n) => (n || 0).toLocaleString();

// The circle layers of a range.  A species with no precise observation has no high grid: its low grid is drawn at
// every zoom.
export function rangeLayers(hasHigh) {
    const paint = {
        "circle-color": DOT_COLOR,
        "circle-opacity": 0.8,
        "circle-stroke-color": "#ffffff",
        "circle-stroke-width": 0.5,
        "circle-radius": ["interpolate", ["linear"], ["zoom"], 0, 1.5, 4, 2.5, 7, 4, 12, 6],
    };
    const low = {id: RANGE_LAYERS.low, type: "circle", source: RANGE_SOURCES.low, paint};
    if (!hasHigh) return [low];
    return [
        {...low, maxzoom: HIGH_ZOOM},
        {id: RANGE_LAYERS.high, type: "circle", source: RANGE_SOURCES.high, minzoom: HIGH_ZOOM, paint},
    ];
}

// "Zoom to range" leaves out this share of the dots on each side, so a few planted or misplaced outliers do not
// zoom the map out to a continent.  They are still drawn.
const OUTLIERS = 0.02;
const MIN_DOTS_TO_TRIM = 20;

// [[west, south], [east, north]] of a range's dots, without its outliers; null when it has none.
export function rangeBounds(features) {
    const points = (features || []).map((f) => f.geometry.coordinates);
    if (points.length === 0) return null;
    const lons = points.map((p) => p[0]).sort((a, b) => a - b);
    const lats = points.map((p) => p[1]).sort((a, b) => a - b);
    const trim = points.length >= MIN_DOTS_TO_TRIM ? Math.floor(points.length * OUTLIERS) : 0;
    const last = points.length - 1 - trim;
    return [[lons[trim], lats[trim]], [lons[last], lats[last]]];
}

function eraseRange(map) {
    try {
        Object.values(RANGE_LAYERS).forEach((id) => map.getLayer(id) && map.removeLayer(id));
        Object.values(RANGE_SOURCES).forEach((id) => map.getSource(id) && map.removeSource(id));
    } catch (e) {
        // The map is gone.
    }
}

function drawRange(map, range) {
    eraseRange(map);
    if (!range) return;
    const hasHigh = range.high?.features?.length > 0;
    map.addSource(RANGE_SOURCES.low, {type: "geojson", data: range.low});
    if (hasHigh) map.addSource(RANGE_SOURCES.high, {type: "geojson", data: range.high});
    rangeLayers(hasHigh).forEach((layer) => map.addLayer(layer));
}

// How many times a species was seen near the middle of the map.
export function NearBadge({species}) {
    if (species.near_count === null || species.near_count === undefined) return null;
    const near = species.near_count > 0;
    return <span style={{
        fontSize: "0.6875rem", padding: "0 0.375rem", borderRadius: "0.25rem", whiteSpace: "nowrap",
        background: near ? "var(--primary)" : "transparent", color: near ? "var(--btn-text)" : "var(--muted)",
        border: near ? "none" : "1px solid var(--border)",
    }}>{near ? `${number(species.near_count)} nearby` : "Not nearby"}</span>;
}

function SpeciesName({species}) {
    return <>
        <div style={{fontWeight: 600}}>{species.common_name || species.name}</div>
        {species.common_name && <div style={{fontStyle: "italic", color: "var(--muted)", fontSize: "0.75rem"}}>
            {species.name}
        </div>}
    </>;
}

function SpeciesRow({species, onSelect}) {
    const near = species.near_count === null || species.near_count === undefined || species.near_count > 0;
    return <button
        type="button"
        onClick={() => onSelect(species)}
        aria-label={species.common_name || species.name}
        style={{
            display: "flex", width: "100%", justifyContent: "space-between", alignItems: "center", gap: "0.5rem",
            padding: "0.375rem 0.25rem", border: "none", borderBottom: "1px solid var(--table-line)",
            background: "transparent", color: "inherit", textAlign: "left", cursor: "pointer", font: "inherit",
            opacity: near ? 1 : 0.6,
        }}
    >
        <div style={{minWidth: 0}}><SpeciesName species={species}/></div>
        <div style={{textAlign: "right", flexShrink: 0}}>
            <NearBadge species={species}/>
            <div style={{color: "var(--muted)", fontSize: "0.6875rem"}}>{species.group}</div>
        </div>
    </button>;
}

// Where to read about a species: its Wikipedia article, a search, or a suggestion to download Wikipedia.
export function WikipediaLink({wikipedia, name}) {
    if (wikipedia === undefined) return null;
    if (wikipedia === null) {
        return <div style={{color: "var(--muted)", fontSize: "0.75rem"}}>
            <Link to="/zim/manage">Download Wikipedia</Link> to read about {name}.
        </div>;
    }
    if (wikipedia.zim_id) {
        return <a href={wikipedia.url} target="_blank" rel="noopener noreferrer">Read in Wikipedia</a>;
    }
    return <Link to={wikipedia.url}>Search for {name}</Link>;
}

function SpeciesDetails({map, species, onBack, panelRef}) {
    const [details, setDetails] = useState(undefined);
    const [range, setRange] = useState(null);
    const rangeRef = useRef(null);

    useEffect(() => {
        let current = true;
        (async () => {
            const [found, low, high] = await Promise.all([
                getSpecies(species.taxon_id),
                getSpeciesRange(species.taxon_id, "low"),
                getSpeciesRange(species.taxon_id, "high"),
            ]);
            if (!current) return;
            setDetails(found || null);
            setRange(low ? {low, high} : null);
        })();
        return () => {
            current = false;
        };
    }, [species.taxon_id]);

    // The range is a layer of the map's style, which a change of style removes: it is put back when the style has
    // loaded, and erased when the species is put away.
    useEffect(() => {
        rangeRef.current = range;
        if (map && range) drawRange(map, range);
    }, [map, range]);
    useEffect(() => {
        if (!map) return;
        const restore = () => drawRange(map, rangeRef.current);
        map.on("style.load", restore);
        return () => {
            map.off("style.load", restore);
            eraseRange(map);
        };
    }, [map]);

    const bbox = details?.bbox || species.bbox;
    const bounds = rangeBounds(range?.low?.features) || (bbox && [[bbox[0], bbox[1]], [bbox[2], bbox[3]]]);
    const zoomToRange = () => {
        if (!bounds) return;
        // Not behind the panel: beside it on a wide map, above it on a narrow one.
        const padding = {top: 40, right: 60, bottom: 40, left: 40};
        const panel = panelRef?.current?.getBoundingClientRect();
        const canvas = map.getContainer?.()?.getBoundingClientRect();
        if (panel && canvas) {
            if (canvas.width > panel.width * 2) {
                padding.left = panel.width + 40;
            } else {
                padding.bottom = Math.min(panel.height + 40, canvas.height / 2);
            }
        }
        map.fitBounds(bounds, {padding, maxZoom: 12});
    };
    const dots = range ? (range.low?.features?.length || 0) : null;

    return <div style={{display: "flex", flexDirection: "column", gap: "0.5rem"}}>
        <div><Button size="xs" icon="arrow left" onClick={onBack}>Back</Button></div>
        <SpeciesName species={species}/>
        <div style={{display: "flex", gap: "0.5rem", alignItems: "center", flexWrap: "wrap"}}>
            <span>{species.group}</span>
            <NearBadge species={species}/>
        </div>
        <div style={{color: "var(--muted)", fontSize: "0.75rem"}}>
            Seen {number(details?.obs_count ?? species.obs_count)} times
            {details?.regions?.length ? ` in ${details.regions.join(", ")}` : ""}.
            {dots !== null && ` ${number(dots)} places on the map.`}
        </div>
        <div style={{display: "flex", gap: "0.5rem", alignItems: "center", flexWrap: "wrap"}}>
            <Button size="xs" icon="expand arrows alternate" disabled={!bounds} onClick={zoomToRange}>Zoom to range</Button>
            <WikipediaLink wikipedia={details === undefined ? undefined : (details?.wikipedia ?? null)}
                           name={species.name}/>
        </div>
        <div style={{color: "var(--muted)", fontSize: "0.6875rem"}}>
            Dots are approximate; iNaturalist blurs some locations on purpose.
        </div>
    </div>;
}

export default function MapSpeciesPanel({map, onClose}) {
    const [q, setQ] = useState("");
    const [group, setGroup] = useState(null);
    const [radius, setRadius] = useState(DEFAULT_RADIUS);
    // null while the first search is pending.
    const [result, setResult] = useState(null);
    const [selected, setSelected] = useState(null);
    const generation = useRef(0);
    const panelRef = useRef(null);

    const search = useCallback(async () => {
        if (!map) return;
        const gen = ++generation.current;
        const center = map.getCenter();
        const found = await searchSpecies({
            q: q.trim(), group, radius_km: radius,
            lat: center.lat.toFixed(4), lon: center.wrap().lng.toFixed(4),
        });
        if (gen === generation.current) setResult(found || {species: [], packs: null, groups: []});
    }, [map, q, group, radius]);

    // Asked again when the search changes (typing waits a moment), and when the map stops moving.
    useEffect(() => {
        const timer = setTimeout(search, MOVE_DELAY_MS);
        return () => clearTimeout(timer);
    }, [search]);
    useEffect(() => {
        if (!map) return;
        let timer;
        const moved = () => {
            clearTimeout(timer);
            timer = setTimeout(search, MOVE_DELAY_MS);
        };
        map.on("moveend", moved);
        return () => {
            clearTimeout(timer);
            map.off("moveend", moved);
        };
    }, [map, search]);

    const groups = [{value: "", label: "All groups"},
        ...(result?.groups || []).map((g) => ({value: String(g.code), label: g.name}))];
    const species = result?.species || [];

    let body;
    if (selected) {
        body = <SpeciesDetails map={map} species={selected} onBack={() => setSelected(null)} panelRef={panelRef}/>;
    } else if (result === null) {
        body = <div style={{color: "var(--muted)"}}>Searching…</div>;
    } else if (result.packs === 0) {
        body = <div>
            No species have been downloaded. Subscribe to a region's species on the{" "}
            <Link to="/map/manage">Manage</Link> page.
        </div>;
    } else {
        body = <>
            <div style={{display: "flex", flexDirection: "column", gap: "0.375rem"}}>
                <TextInput size="xs" placeholder="Search by name" aria-label="Search species" value={q}
                           onChange={(e) => setQ(e.currentTarget.value)}/>
                <div style={{display: "flex", gap: "0.375rem"}}>
                    <Select size="xs" data={groups} value={group === null ? "" : String(group)}
                            onChange={(value) => setGroup(value ? Number(value) : null)} allowDeselect={false}
                            comboboxProps={DROPDOWN} aria-label="Group" style={{flex: 1}}/>
                    <Select size="xs" data={RADII.map((r) => ({value: String(r), label: `Within ${r} km`}))}
                            value={String(radius)} onChange={(value) => setRadius(Number(value))}
                            allowDeselect={false} comboboxProps={DROPDOWN} aria-label="Radius" style={{flex: 1}}/>
                </div>
            </div>
            <div style={{marginTop: "0.5rem"}}>
                {species.length === 0
                    ? <div style={{color: "var(--muted)"}}>
                        {q.trim() ? "No species have that name" : "No species have been seen here"} in the regions
                        downloaded on the <Link to="/map/manage">Manage</Link> page.
                    </div>
                    : species.map((s) => <SpeciesRow key={s.taxon_id} species={s} onSelect={setSelected}/>)}
            </div>
        </>;
    }

    return <div ref={panelRef} role="dialog" aria-label="Species" style={{
        position: "absolute", left: "0.75rem", bottom: "2.5rem", zIndex: 1002,
        // Half the screen at most, so the range stays in sight above it; never under the map's buttons on the right.
        width: "20rem", maxWidth: "calc(100% - 4.5rem)", maxHeight: "min(calc(100% - 7rem), 50vh)", overflowY: "auto",
        background: "var(--panel)", border: "1px solid var(--border)", color: "var(--text)", padding: "0.75rem",
        fontSize: "0.8125rem",
    }}>
        <div style={{display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.5rem"}}>
            <strong>Species near the middle of the map</strong>
            <Button size="xs" icon="close" aria-label="Close species" onClick={onClose}/>
        </div>
        {body}
        <div style={{color: "var(--muted)", fontSize: "0.6875rem", marginTop: "0.75rem"}}>
            Observations: iNaturalist contributors, research grade.
        </div>
    </div>;
}
