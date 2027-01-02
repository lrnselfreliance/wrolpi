import React, {useEffect, useMemo, useRef, useState} from "react";
import maplibregl from "maplibre-gl";
import {Button, NumberInput, Progress, Select} from "./ui";
import {gridCorners, gridImage} from "./FalloutPanel";
import {loadTerrainGrid} from "./falloutTerrain";
import {
    boundsAround, coarsestSpacing, coverageFrame, coverageSummary, HIGHEST_MHZ, linkBudget, LOWEST_MHZ, MEDIAN,
    radioHorizon, RELIABILITIES, STRONG, THEY_HEAR, WEAK, YOU_HEAR,
} from "../map-shared/radio/model.js";
import {runCoverage} from "../map-shared/radio/work.js";
import {makeRadioWorker} from "../map-shared/radio/radioWorker.js";
import {workerCount} from "../map-shared/fallout/pool.js";

// The map's radio coverage view: where a transmitter placed on the map is heard, and where a
// station can answer it, over the terrain the user has downloaded (map-shared/radio/model.js).

const SOURCE = "radio-coverage";
const LAYER = "radio-coverage";
// The panel floats over the map (z-index 1002); its dropdowns open above it.
const DROPDOWN = {zIndex: 1100};
const FEET_PER_METER = 3.28084;
const METERS_PER_MILE = 1609.344;
// How many cells across the coverage is calculated on.
export const CELLS = 400;
// The terrain is read finer than fallout needs: a ridge decides what is heard behind it.  And as it
// is below sea level: a signal crosses dry land there as anywhere.
const TERRAIN = {deepestZoom: 12, maxTiles: 64, samples: 1600, belowSeaLevel: true};
// The coverage follows what is typed this long after the typing stops.
const TYPING_DELAY_MS = 400;

// What a place gets, as drawn, from the most.  Map data, not app chrome: colors which read on
// every basemap.
export const COVERAGE_BANDS = [
    {rate: STRONG, color: [47, 158, 68], label: "Two-way, strong", meaning: "both hear each other with room to spare"},
    {rate: WEAK, color: [250, 204, 21], label: "Two-way, weak", meaning: "both hear each other, barely"},
    {rate: YOU_HEAR, color: [132, 94, 247], label: "You hear them", meaning: "they do not hear you"},
    {rate: THEY_HEAR, color: [245, 130, 32], label: "They hear you", meaning: "you do not hear their answer"},
];

// Where radios are commonly used: a name, and a frequency (MHz) in it.
export const BANDS = [
    {name: "6 m amateur", mhz: 52.525},
    {name: "2 m amateur", mhz: 146.52},
    {name: "MURS", mhz: 151.94},
    {name: "Marine VHF", mhz: 156.8},
    {name: "1.25 m amateur", mhz: 223.5},
    {name: "70 cm amateur", mhz: 446},
    {name: "FRS / GMRS", mhz: 462.5625},
    {name: "868 MHz (LoRa, Europe)", mhz: 869.525},
    {name: "915 MHz (LoRa, Americas)", mhz: 906.875},
    {name: "2.4 GHz", mhz: 2437},
];
const BAND_CHOICES = BANDS.map((b) => ({value: String(b.mhz), label: `${b.name}, ${b.mhz} MHz`}));

// Antennas as they are commonly put up: how high (m, or ft where feet are used), and their gain (dBi).
export const ANTENNAS = {
    handheld: {label: "Handheld", meters: 2, feet: 6, gain: 0},
    vehicle: {label: "Vehicle", meters: 2, feet: 6, gain: 3},
    base: {label: "Base station", meters: 10, feet: 30, gain: 6},
    tower: {label: "Tower", meters: 30, feet: 100, gain: 6},
};
const CUSTOM = "custom";
const ANTENNA_CHOICES = [
    ...Object.entries(ANTENNAS).map(([value, a]) => ({value, label: a.label})),
    {value: CUSTOM, label: "My own"},
];

// How far around the transmitter is calculated (km).
const RADII = [5, 10, 25, 50, 100, 150];
const RADIUS_CHOICES = RADII.map((km) => ({
    value: String(km), label: `${km} km (${Math.round(km * 1000 / METERS_PER_MILE)} mi)`,
}));

// How sure the link is to be: the median is what the model gives of itself.
const RELIABILITY_CHOICES = RELIABILITIES.map((percent) => ({
    value: String(percent),
    label: percent === MEDIAN ? `${percent}% of the time and places (the median)` : `${percent}% of the time and places`,
}));

const isNumber = (v) => typeof v === "number" && Number.isFinite(v);

// `meters` as the user reads distances.
export function formatDistance(meters, imperial) {
    const value = imperial ? meters / METERS_PER_MILE : meters / 1000;
    return `${value >= 10 ? Math.round(value) : value.toFixed(1)} ${imperial ? "mi" : "km"}`;
}

// A height is kept as it was typed: {value, imperial (whether it is feet)}.  The model takes it in
// meters whatever unit the map shows, so changing the map's unit changes no height.
export function heightMeters(entry) {
    if (!isNumber(entry.value)) return entry.value;
    return entry.imperial ? entry.value / FEET_PER_METER : entry.value;
}

// A height as shown in feet (`imperial`) or meters: what was typed in the unit it was typed in, and
// to a tenth in the other.
export function heightShown(entry, imperial) {
    if (entry.imperial === imperial || !isNumber(entry.value)) return entry.value;
    return Math.round((imperial ? entry.value * FEET_PER_METER : entry.value / FEET_PER_METER) * 10) / 10;
}

// What the model takes (model.js's linkBudget) from what was typed, heights in meters; null while
// any of it is missing or cannot be.
export function linkOf({mhz, watts, feedLoss, height, gain, otherHeight, otherGain, otherWatts, sensitivity, reliability}) {
    const all = [mhz, watts, feedLoss, height, gain, otherHeight, otherGain, otherWatts, sensitivity];
    if (!all.every(isNumber)) return null;
    if (mhz < LOWEST_MHZ || mhz > HIGHEST_MHZ || watts <= 0 || otherWatts <= 0 || height < 0 || otherHeight < 0 || feedLoss < 0) return null;
    return {
        mhz, watts, feedLoss, gain, otherGain, otherWatts, sensitivity, height, otherHeight,
        reliability: Number(reliability) || MEDIAN,
    };
}

// An antenna: one commonly put up, or the user's own height and gain.
function Antenna({name, imperial, antenna, onAntenna, height, onHeight, gain, onGain}) {
    const choose = (key) => {
        if (!key) return;
        onAntenna(key);
        const known = ANTENNAS[key];
        if (!known) return;
        onHeight({value: imperial ? known.feet : known.meters, imperial});
        onGain(known.gain);
    };
    return <>
        <Select label={`${name} antenna`} size="xs" data={ANTENNA_CHOICES} value={antenna} onChange={choose}
                allowDeselect={false} comboboxProps={DROPDOWN}/>
        <div style={{display: "flex", gap: "0.5rem"}}>
            <NumberInput label={`Height (${imperial ? "ft" : "m"})`} size="xs" min={0} max={imperial ? 3000 : 1000}
                         value={heightShown(height, imperial)} aria-label={`${name} antenna height`}
                         onChange={(v) => {
                             onHeight({value: v, imperial});
                             onAntenna(CUSTOM);
                         }}/>
            <NumberInput label="Gain (dBi)" size="xs" min={-20} max={40} value={gain}
                         aria-label={`${name} antenna gain`}
                         onChange={(v) => {
                             onGain(v);
                             onAntenna(CUSTOM);
                         }}/>
        </div>
    </>;
}

const HEADING = {fontWeight: 600, marginTop: "0.625rem", marginBottom: "0.125rem"};
const MUTED = {color: "var(--muted)", fontSize: "0.75rem"};

export default function RadioPanel({map, scaleUnit, placing, onPlacing, onClose}) {
    const imperial = scaleUnit === "imperial";
    const manHigh = imperial ? ANTENNAS.handheld.feet : ANTENNAS.handheld.meters;
    // Where the transmitter is: {lon, lat}.
    const [transmitter, setTransmitter] = useState(null);
    const [mhz, setMhz] = useState(146.52);
    const [watts, setWatts] = useState(5);
    const [feedLoss, setFeedLoss] = useState(0);
    const [antenna, setAntenna] = useState("handheld");
    const [height, setHeight] = useState({value: manHigh, imperial});
    const [gain, setGain] = useState(ANTENNAS.handheld.gain);
    const [otherAntenna, setOtherAntenna] = useState("handheld");
    const [otherHeight, setOtherHeight] = useState({value: manHigh, imperial});
    const [otherGain, setOtherGain] = useState(ANTENNAS.handheld.gain);
    const [otherWatts, setOtherWatts] = useState(5);
    const [sensitivity, setSensitivity] = useState(-110);
    const [radius, setRadius] = useState("25");
    const [reliability, setReliability] = useState(String(MEDIAN));
    const [progress, setProgress] = useState(null);
    const [busy, setBusy] = useState(false);
    const [failed, setFailed] = useState(false);
    // What was calculated: {summary, terrain ({spacing, coverage} or null without terrain), radius}.
    const [result, setResult] = useState(null);
    // The image on the map: {url, coordinates}.
    const drawn = useRef(null);
    const marker = useRef(null);
    const placingNow = useRef(placing);

    const link = useMemo(
        () => linkOf({
            mhz, watts, feedLoss, gain, otherGain, otherWatts, sensitivity, reliability,
            height: heightMeters(height), otherHeight: heightMeters(otherHeight),
        }),
        [mhz, watts, feedLoss, height, gain, otherHeight, otherGain, otherWatts, sensitivity, reliability]);

    // The layer is of the map's style, which a change of style removes: it is put back when the
    // style has loaded.
    function draw() {
        // Not while the transmitter is being placed: the map under the coverage is what is aimed at.
        if (!map || !drawn.current || placingNow.current) return;
        const source = map.getSource(SOURCE);
        if (source) {
            source.updateImage(drawn.current);
        } else {
            map.addSource(SOURCE, {type: "image", ...drawn.current});
            map.addLayer({id: LAYER, type: "raster", source: SOURCE, paint: {"raster-opacity": 0.55, "raster-resampling": "nearest"}});
        }
    }

    function erase() {
        try {
            if (map.getLayer(LAYER)) map.removeLayer(LAYER);
            if (map.getSource(SOURCE)) map.removeSource(SOURCE);
        } catch (e) {
            // The map is gone.
        }
    }

    useEffect(() => {
        if (!map) return;
        const restore = () => draw();
        map.on("style.load", restore);
        return () => {
            map.off("style.load", restore);
            erase();
            marker.current?.remove();
            marker.current = null;
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [map]);

    // Placing the transmitter: the coverage leaves the map, so what is under it can be seen, and a
    // click on the map is where the transmitter is; Escape stops.  The coverage is back when the
    // placing is over: the old one if nothing was placed.
    useEffect(() => {
        placingNow.current = placing;
        if (!map) return;
        if (!placing) {
            draw();
            return;
        }
        erase();
        const onClick = (e) => {
            // The coverage of the old place is not shown at the new one.
            drawn.current = null;
            setResult(null);
            setTransmitter({lon: e.lngLat.lng, lat: e.lngLat.lat});
            onPlacing?.(false);
        };
        const onKey = (e) => e.key === "Escape" && onPlacing?.(false);
        map.on("click", onClick);
        document.addEventListener("keydown", onKey);
        return () => {
            map.off("click", onClick);
            document.removeEventListener("keydown", onKey);
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [map, placing, onPlacing]);

    // The transmitter's marker, which can be dragged to move it.
    useEffect(() => {
        if (!map || !transmitter) return;
        if (!marker.current) {
            marker.current = new maplibregl.Marker({draggable: true, color: "#d9480f"});
            marker.current.on("dragend", () => {
                const at = marker.current.getLngLat();
                setTransmitter({lon: at.lng, lat: at.lat});
            });
            marker.current.setLngLat([transmitter.lon, transmitter.lat]).addTo(map);
        } else {
            marker.current.setLngLat([transmitter.lon, transmitter.lat]);
        }
    }, [map, transmitter]);

    // The coverage, calculated again whenever what it comes from changes.
    useEffect(() => {
        // Nothing is being calculated until a run starts: one cut short leaves no "Calculating" behind.
        setBusy(false);
        setProgress(null);
        if (!map || !transmitter || !link) return;
        const controller = new AbortController();
        const {signal} = controller;
        const timer = setTimeout(async () => {
            setBusy(true);
            setFailed(false);
            setProgress(null);
            try {
                const meters = Number(radius) * 1000;
                const origin = transmitter;
                let loaded = null;
                try {
                    loaded = await loadTerrainGrid(boundsAround(origin.lon, origin.lat, meters), origin.lon, origin.lat, TERRAIN);
                } catch (e) {
                    // Without the terrain files the ground is flat, and the panel says so.
                }
                if (signal.aborted) return;
                const terrain = loaded?.grid || null;
                const grid = await runCoverage(
                    {terrain, origin, frame: coverageFrame(meters, CELLS), budget: linkBudget(link)},
                    {
                        count: workerCount(navigator), makeWorker: makeRadioWorker, signal,
                        onProgress: (done, total) => setProgress({done, total}),
                    });
                if (!grid || signal.aborted) return;
                drawn.current = {
                    url: gridImage(grid, origin.lat, COVERAGE_BANDS),
                    coordinates: gridCorners(grid, origin.lon, origin.lat),
                };
                draw();
                setResult({
                    summary: coverageSummary(grid),
                    // The terrain is no finer than the file's own elevations, nor than the grid read of them.
                    terrain: terrain && {
                        spacing: Math.max(loaded.pixelMeters || 0, coarsestSpacing(terrain)), coverage: loaded.coverage,
                    },
                    radius: meters,
                    reliability: link.reliability,
                });
            } catch (e) {
                if (!signal.aborted) setFailed(true);
            } finally {
                if (!signal.aborted) setBusy(false);
            }
        }, TYPING_DELAY_MS);
        return () => {
            clearTimeout(timer);
            controller.abort();
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [map, transmitter, link, radius]);

    const band = BAND_CHOICES.find((b) => Number(b.value) === mhz)?.value || null;
    const twoWay = result ? result.summary.shares[STRONG] + result.summary.shares[WEAK] : 0;

    return <div role="dialog" aria-label="Radio coverage" style={{
        position: "absolute", left: "0.75rem", bottom: "2.5rem", zIndex: 1002,
        // Never under the map's buttons on the right.
        width: "20rem", maxWidth: "calc(100% - 4.5rem)", maxHeight: "min(calc(100% - 7rem), 60vh)", overflowY: "auto",
        background: "var(--panel)", border: "1px solid var(--border)", color: "var(--text)", padding: "0.75rem",
        fontSize: "0.8125rem",
    }}>
        <div style={{display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.5rem"}}>
            <strong>Radio coverage</strong>
            <Button size="xs" icon="close" aria-label="Close radio coverage" onClick={onClose}/>
        </div>

        <div style={{display: "flex", gap: "0.5rem", alignItems: "center", justifyContent: "space-between"}}>
            <div>
                {placing
                    ? "Click the map where the transmitter is."
                    : transmitter
                        ? `Transmitter at ${transmitter.lat.toFixed(4)}, ${transmitter.lon.toFixed(4)}. Drag it to move it.`
                        : "No transmitter yet."}
            </div>
            <div style={{flexShrink: 0}}>
                <Button size="xs" role={placing ? "cancel" : "primary"} onClick={() => onPlacing?.(!placing)}>
                    {placing ? "Cancel" : transmitter ? "Move" : "Place"}
                </Button>
            </div>
        </div>

        <div style={HEADING}>Your station</div>
        <Select label="Band" size="xs" data={BAND_CHOICES} value={band} placeholder="A frequency of my own"
                onChange={(v) => v && setMhz(Number(v))} comboboxProps={DROPDOWN}/>
        <div style={{display: "flex", gap: "0.5rem"}}>
            <NumberInput label="Frequency (MHz)" size="xs" min={LOWEST_MHZ} max={HIGHEST_MHZ} value={mhz} onChange={setMhz}/>
            <NumberInput label="Power (W)" size="xs" min={0.001} max={100000} value={watts} onChange={setWatts}/>
        </div>
        <Antenna name="Your" imperial={imperial} antenna={antenna} onAntenna={setAntenna}
                 height={height} onHeight={setHeight} gain={gain} onGain={setGain}/>
        <NumberInput label="Feedline loss (dB)" size="xs" min={0} max={60} value={feedLoss} onChange={setFeedLoss}/>

        <div style={HEADING}>The other station</div>
        <Antenna name="Their" imperial={imperial} antenna={otherAntenna} onAntenna={setOtherAntenna}
                 height={otherHeight} onHeight={setOtherHeight} gain={otherGain} onGain={setOtherGain}/>
        <div style={{display: "flex", gap: "0.5rem"}}>
            <NumberInput label="Their power (W)" size="xs" min={0.001} max={100000} value={otherWatts}
                         onChange={setOtherWatts}/>
            <NumberInput label="Sensitivity (dBm)" size="xs" min={-150} max={-40} value={sensitivity}
                         onChange={setSensitivity}/>
        </div>
        <div style={MUTED}>
            Sensitivity is the weakest signal a receiver makes out: more negative hears further. FM voice radios are
            near -110 to -120 dBm, LoRa near -120 to -135 dBm.
        </div>
        <Select label="Reliability" size="xs" data={RELIABILITY_CHOICES} value={reliability}
                onChange={(v) => v && setReliability(v)} allowDeselect={false} comboboxProps={DROPDOWN}/>
        <div style={MUTED}>
            How sure the link is to be. A radio signal fades and returns: higher counts only the places which
            stay covered through more of it, so the coverage is smaller.
        </div>
        <Select label="Calculate this far around" size="xs" data={RADIUS_CHOICES} value={radius}
                onChange={(v) => v && setRadius(v)} allowDeselect={false} comboboxProps={DROPDOWN}/>

        {!link && <div role="alert" style={{color: "var(--danger)", marginTop: "0.5rem"}}>
            Fill in every number to see the coverage. The frequency is from {LOWEST_MHZ} to {HIGHEST_MHZ.toLocaleString()} MHz.
        </div>}
        {failed && <div role="alert" style={{color: "var(--danger)", marginTop: "0.5rem"}}>
            The coverage could not be calculated.
        </div>}
        {busy && <div style={{marginTop: "0.5rem"}}>
            {progress && progress.total > 0
                ? <Progress percent={100 * progress.done / progress.total} label="Calculating"/>
                : <Progress indeterminate showPercent={false} label="Reading the terrain…"/>}
        </div>}

        {result && <div style={{marginTop: "0.625rem"}}>
            {COVERAGE_BANDS.map((b) => <div key={b.rate} style={{display: "flex", gap: "0.5rem", alignItems: "baseline"}}>
                <span aria-hidden="true" style={{
                    width: "0.75rem", height: "0.75rem", flexShrink: 0, alignSelf: "center",
                    background: `rgb(${b.color.join(",")})`, border: "1px solid var(--border)",
                }}/>
                <span><strong>{b.label}</strong>: {b.meaning}</span>
            </div>)}
            <div style={{marginTop: "0.5rem"}}>
                Two-way {result.reliability}% of the time over <strong>{Math.round(twoWay * 100)}%</strong> of
                the {formatDistance(result.radius, imperial)} around the transmitter
                {result.summary.farthest > 0 && <>, as far as <strong>{formatDistance(result.summary.farthest, imperial)}</strong></>}.
            </div>
            {link && <div style={MUTED}>
                Over flat ground these antennas see each
                other {formatDistance(radioHorizon(link.height, link.otherHeight), imperial)} away.
            </div>}
            {result.terrain
                ? <div style={MUTED}>
                    Terrain: a sample every {Math.round(result.terrain.spacing)} m
                    {result.terrain.coverage < 0.99 && `, which covers ${Math.round(result.terrain.coverage * 100)}% of this area (the rest is taken as flat)`}.
                </div>
                : <div role="alert" style={{color: "var(--danger)", fontSize: "0.75rem"}}>
                    No terrain is downloaded for this place: the ground is taken as flat, so hills which block or
                    help the signal are missed. Download Terrain on the map's Manage tab.
                </div>}
        </div>}

        <div style={{...MUTED, fontSize: "0.6875rem", marginTop: "0.75rem"}}>
            An estimate by the Longley-Rice model (NTIA's ITM): terrain and the curve of the earth are counted;
            buildings, trees, repeaters and skywave are not.
        </div>
    </div>;
}
