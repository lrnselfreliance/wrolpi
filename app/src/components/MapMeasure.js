import React, {useEffect, useMemo, useRef, useState} from "react";
import {Button} from "./ui";
import {elevationAt} from "./mapElevation";
import {
    cursorLabel,
    EMPTY_FEATURES,
    formatDistance,
    formatElevation,
    formatElevationChange,
    measureFeatures,
    measureSummary,
} from "./mapDistance";

// What the ids of the measurement's layers and sources start with: they are of the app, not of the map.
export const MEASURE_LAYER_PREFIX = "measure-";
const MEASURE_SOURCE = "measure-features";
const LINE_COLOR = "#e8590c";
const ofKind = kind => ["==", ["get", "kind"], kind];
const LABEL_LAYOUT = {
    "text-field": ["get", "label"],
    // A font the map has glyphs for; MapLibre's default is not one of them.
    "text-font": ["Noto Sans Regular"],
    "text-size": 12,
    // A measurement is read whatever of the map is under it.
    "text-allow-overlap": true,
    "text-ignore-placement": true,
};
const LABEL_PAINT = {"text-color": "#1a1a1a", "text-halo-color": "#ffffff", "text-halo-width": 2};
// The measurement's own layers, in the order they are drawn (all above the map's).
const MEASURE_LAYERS = [
    {
        id: "measure-line-casing", type: "line", source: MEASURE_SOURCE, filter: ofKind("leg"),
        layout: {"line-cap": "round", "line-join": "round"},
        paint: {"line-color": "#ffffff", "line-width": 5, "line-opacity": 0.9},
    },
    {
        id: "measure-line", type: "line", source: MEASURE_SOURCE, filter: ofKind("leg"),
        layout: {"line-cap": "round", "line-join": "round"},
        paint: {"line-color": LINE_COLOR, "line-width": 3},
    },
    {
        id: "measure-cursor-line", type: "line", source: MEASURE_SOURCE, filter: ofKind("cursor"),
        paint: {"line-color": LINE_COLOR, "line-width": 2, "line-dasharray": [2, 2]},
    },
    {
        id: "measure-points", type: "circle", source: MEASURE_SOURCE, filter: ofKind("point"),
        paint: {
            "circle-radius": 5, "circle-color": "#ffffff",
            "circle-stroke-color": LINE_COLOR, "circle-stroke-width": 3,
        },
    },
    {
        id: "measure-point-labels", type: "symbol", source: MEASURE_SOURCE, filter: ofKind("point"),
        layout: {...LABEL_LAYOUT, "text-size": 11, "text-anchor": "top", "text-offset": [0, 0.8]},
        paint: LABEL_PAINT,
    },
    {
        id: "measure-leg-labels", type: "symbol", source: MEASURE_SOURCE, filter: ofKind("label"),
        layout: LABEL_LAYOUT,
        paint: LABEL_PAINT,
    },
];

const pointKey = p => `${p.lon},${p.lat}`;

// Draws a measurement over the map: a line through `points` ([{lon, lat}], in the order they were
// chosen), how long each leg of it is, and how high each point is where a terrain file says.
//
// While `following`, the point not yet chosen is the one under the mouse: a dashed line goes to it
// from the last point, and a note under the cursor says how far that is.  A screen which is touched
// has no cursor, and only shows the points chosen.
//
// The measurement's lines and notes are layers of the map, which a change of its style removes; they
// are put back whenever the style has loaded.
//
// While `quiet`, something else has the map (a quadrangle is being chosen): the lines stay, but there
// is no panel to cover the other's, and the mouse is not followed.
//
// onUndo(): the last point is to be taken away.  onDone(): the cursor is to be let go of.
// onClear(): the measurement is to be forgotten.
export default function MapMeasure({
    map, points, scaleUnit, following = false, quiet = false, onUndo, onDone, onClear,
}) {
    following = following && !quiet;
    // How high the points asked of are: {"lon,lat": meters, or null where no terrain file says}.
    const [known, setKnown] = useState({});
    // The point under the mouse while following: {lon, lat, x, y (on the map, pixels)}.
    const [cursor, setCursor] = useState(null);
    const [cursorElevation, setCursorElevation] = useState(null);

    const elevations = useMemo(() => points.map(p => known[pointKey(p)] ?? null), [points, known]);
    const summary = useMemo(() => measureSummary(points, elevations), [points, elevations]);
    const shownCursor = following && points.length ? cursor : null;
    const features = useMemo(
        () => measureFeatures(points, elevations, scaleUnit, shownCursor),
        [points, elevations, scaleUnit, shownCursor]);
    const featuresRef = useRef(features);
    featuresRef.current = features;

    // How high each point is, asked once for each.
    const askedRef = useRef(new Set());
    useEffect(() => {
        let current = true;
        for (const p of points) {
            const key = pointKey(p);
            if (askedRef.current.has(key)) continue;
            askedRef.current.add(key);
            elevationAt(p.lon, p.lat).then(meters => current && setKnown(was => ({...was, [key]: meters})));
        }
        return () => {
            current = false;
            // An answer which was not waited for is asked for again.
            askedRef.current = new Set();
        };
    }, [points]);

    // The layers, kept on the map through its changes of style.
    useEffect(() => {
        if (!map) return;
        const addLayers = () => {
            if (!map.getSource(MEASURE_SOURCE)) {
                map.addSource(MEASURE_SOURCE, {type: "geojson", data: featuresRef.current});
            }
            for (const layer of MEASURE_LAYERS) {
                if (!map.getLayer(layer.id)) map.addLayer(layer);
            }
        };
        addLayers();
        map.on("style.load", addLayers);
        return () => {
            map.off("style.load", addLayers);
            try {
                for (const layer of [...MEASURE_LAYERS].reverse()) {
                    if (map.getLayer(layer.id)) map.removeLayer(layer.id);
                }
                if (map.getSource(MEASURE_SOURCE)) map.removeSource(MEASURE_SOURCE);
            } catch (e) {
                // The map itself is gone, and its layers with it.
            }
        };
    }, [map]);

    useEffect(() => {
        map?.getSource(MEASURE_SOURCE)?.setData(features || EMPTY_FEATURES);
    }, [map, features]);

    // The mouse, while it is followed.
    useEffect(() => {
        if (!map || !following) return;
        const move = e => setCursor({lon: e.lngLat.lng, lat: e.lngLat.lat, x: e.point.x, y: e.point.y});
        const leave = () => setCursor(null);
        map.on("mousemove", move);
        map.on("mouseout", leave);
        return () => {
            map.off("mousemove", move);
            map.off("mouseout", leave);
            setCursor(null);
        };
    }, [map, following]);

    // Escape lets go of the cursor.
    useEffect(() => {
        if (!following) return;
        const onKey = e => e.key === "Escape" && onDone?.();
        window.addEventListener("keydown", onKey);
        return () => window.removeEventListener("keydown", onKey);
    }, [following, onDone]);

    // How high the ground under the cursor is.  Only the answer for where the cursor is now is used;
    // until it is had, the cursor is as high as where it last was.
    useEffect(() => {
        if (!shownCursor) {
            setCursorElevation(null);
            return;
        }
        let current = true;
        elevationAt(shownCursor.lon, shownCursor.lat).then(meters => current && setCursorElevation(meters));
        return () => {
            current = false;
        };
    }, [shownCursor]);

    const cursorLines = shownCursor
        ? cursorLabel(points, elevations, shownCursor, cursorElevation, scaleUnit) : [];

    // Part of the app's interface over the map, like the layer control: plain, token-colored chrome.
    const panelStyle = {
        position: "absolute",
        bottom: "2.5rem",
        left: "50%",
        transform: "translateX(-50%)",
        zIndex: 1000,
        background: "var(--panel)",
        border: "1px solid var(--border)",
        color: "var(--text)",
        padding: "0.625rem 0.75rem",
        fontSize: "0.8125rem",
        width: "max-content",
        maxWidth: "calc(100% - 1.25rem)",
    };
    const first = elevations[0];
    const last = elevations[points.length - 1];

    return <>
        {cursorLines.length > 0 && <div
            data-testid="measure-cursor"
            style={{
                position: "absolute",
                left: shownCursor.x,
                top: shownCursor.y + 18,
                transform: "translateX(-50%)",
                zIndex: 1000,
                // The mouse goes through it to the map under it.
                pointerEvents: "none",
                background: "var(--panel)",
                border: "1px solid var(--border)",
                color: "var(--text)",
                borderRadius: "0.25rem",
                padding: "0.125rem 0.375rem",
                fontSize: "0.75rem",
                lineHeight: 1.3,
                textAlign: "center",
                whiteSpace: "nowrap",
            }}
        >
            {cursorLines.map((line, i) => <div key={i}>{line}</div>)}
        </div>}
        {!quiet && <div style={panelStyle} role="region" aria-label="Measure distance">
            <div style={{fontWeight: 600, paddingBottom: "0.25rem"}}>Measure distance</div>
            {points.length < 2
                ? <div data-testid="measure-hint">
                    Right-click (or long-press) the map and choose "Measure distance to here".
                </div>
                : <div>
                    <div data-testid="measure-total">
                        {formatDistance(summary.meters, scaleUnit)}
                        {summary.legs.length > 1 && ` in ${summary.legs.length} legs`}
                    </div>
                    {summary.change !== null && <div data-testid="measure-elevation" style={{color: "var(--muted)"}}>
                        Elevation {formatElevation(first, scaleUnit)} to {formatElevation(last, scaleUnit)}
                        {" ("}{formatElevationChange(summary.change, scaleUnit)}{")"}
                    </div>}
                </div>}
            <div style={{display: "flex", gap: "0.5rem", justifyContent: "flex-end", paddingTop: "0.5rem"}}>
                <Button role="cancel" size="xs" onClick={onUndo}>Undo</Button>
                {following && <Button size="xs" onClick={onDone}>Done</Button>}
                <Button role="cancel" size="xs" onClick={onClear}>Clear</Button>
            </div>
        </div>}
    </>;
}
