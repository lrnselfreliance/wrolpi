import React from 'react';
import {act, fireEvent, screen, waitFor} from '@testing-library/react';
import {renderUI} from '../test-utils';
import MapMeasure, {MEASURE_LAYER_PREFIX} from './MapMeasure';
import {elevationAt} from './mapElevation';

jest.mock('./mapElevation', () => ({elevationAt: jest.fn(async () => null)}));

// As much of a MapLibre map as the measurement uses.
class FakeMap {
    constructor() {
        this.sources = {};
        this.layers = [];
        this.handlers = {};
    }

    on(event, handler) {
        (this.handlers[event] = this.handlers[event] || []).push(handler);
    }

    off(event, handler) {
        this.handlers[event] = (this.handlers[event] || []).filter(i => i !== handler);
    }

    fire(event, data) {
        for (const handler of [...(this.handlers[event] || [])]) handler(data);
    }

    addSource(id, source) {
        this.sources[id] = {data: source.data, setData(data) { this.data = data; }};
    }

    getSource(id) {
        return this.sources[id];
    }

    removeSource(id) {
        delete this.sources[id];
    }

    addLayer(layer) {
        this.layers.push(layer);
    }

    getLayer(id) {
        return this.layers.find(i => i.id === id);
    }

    removeLayer(id) {
        this.layers = this.layers.filter(i => i.id !== id);
    }

    // What a style change does: every layer and source is gone, then the new style has loaded.
    changeStyle() {
        this.sources = {};
        this.layers = [];
        this.fire('style.load');
    }
}

const DENVER = {lon: -104.9903, lat: 39.7392};
const BOULDER = {lon: -105.2705, lat: 40.015};
const drawn = map => map.getSource('measure-features').data.features;
const kinds = map => drawn(map).map(f => f.properties.kind);
const moveMouse = (map, lng, lat, x = 100, y = 50) =>
    act(() => map.fire('mousemove', {lngLat: {lng, lat}, point: {x, y}}));

// Shown, with the elevations it asked for answered.
const show = async (element) => {
    let shown;
    await act(async () => {
        shown = renderUI(element);
    });
    return shown;
};

beforeEach(() => {
    elevationAt.mockReset();
    elevationAt.mockImplementation(async () => null);
});

describe('MapMeasure', () => {
    test('draws the legs, and says how long the measurement is', async () => {
        const map = new FakeMap();
        await show(<MapMeasure map={map} points={[DENVER, BOULDER]} scaleUnit="metric"/>);
        expect(screen.getByTestId('measure-total')).toHaveTextContent('38.9 km');
        expect(kinds(map)).toEqual(['leg', 'label', 'point', 'point']);
        expect(drawn(map)[1].properties.label).toBe('38.9 km');
        expect(map.layers.length).toBeGreaterThan(0);
        expect(map.layers.every(l => l.id.startsWith(MEASURE_LAYER_PREFIX))).toBe(true);
        await waitFor(() => expect(elevationAt).toHaveBeenCalledTimes(2));
    });

    test('is in the unit of the map', async () => {
        const map = new FakeMap();
        const points = [DENVER, BOULDER];
        const {unmount} = await show(<MapMeasure map={map} points={points} scaleUnit="imperial"/>);
        expect(screen.getByTestId('measure-total')).toHaveTextContent('24.2 mi');
        expect(drawn(map)[1].properties.label).toBe('24.2 mi');
        unmount();
        await show(<MapMeasure map={map} points={points} scaleUnit="metric"/>);
        expect(screen.getByTestId('measure-total')).toHaveTextContent('38.9 km');
        expect(drawn(map)[1].properties.label).toBe('38.9 km');
    });

    test('counts the legs of a measurement through several points', async () => {
        const map = new FakeMap();
        const points = [{lon: 0, lat: 0}, {lon: 0, lat: 1}, {lon: 0, lat: 3}];
        await show(<MapMeasure map={map} points={points} scaleUnit="metric"/>);
        expect(screen.getByTestId('measure-total')).toHaveTextContent('334 km in 2 legs');
        expect(drawn(map).filter(f => f.properties.kind === 'label').map(f => f.properties.label))
            .toEqual(['111 km', '222 km']);
    });

    test('says how to go on when there is one point', async () => {
        const map = new FakeMap();
        await show(<MapMeasure map={map} points={[DENVER]} scaleUnit="metric"/>);
        expect(screen.getByTestId('measure-hint')).toHaveTextContent('Measure distance to here');
        expect(screen.queryByTestId('measure-total')).not.toBeInTheDocument();
        expect(kinds(map)).toEqual(['point']);
    });

    test('says how high the points are, and how much the measurement climbs, where terrain says', async () => {
        elevationAt.mockImplementation(async (lon) => (lon === DENVER.lon ? 1600 : 1655));
        const map = new FakeMap();
        await show(<MapMeasure map={map} points={[DENVER, BOULDER]} scaleUnit="metric"/>);
        expect(await screen.findByTestId('measure-elevation'))
            .toHaveTextContent('Elevation 1,600 m to 1,655 m (+55 m)');
        expect(drawn(map)[1].properties.label).toBe('38.9 km\n+55 m');
        expect(drawn(map)[2].properties.label).toBe('1,600 m');
    });

    test('says nothing of elevation without terrain', async () => {
        const map = new FakeMap();
        await show(<MapMeasure map={map} points={[DENVER, BOULDER]} scaleUnit="metric"/>);
        await waitFor(() => expect(elevationAt).toHaveBeenCalledTimes(2));
        await act(async () => {});
        expect(screen.queryByTestId('measure-elevation')).not.toBeInTheDocument();
        expect(drawn(map)[1].properties.label).toBe('38.9 km');
    });

    test('follows the mouse: a dashed line, and the distance under the cursor', async () => {
        elevationAt.mockImplementation(async (lon) => (lon === DENVER.lon ? 1600 : 1700));
        const map = new FakeMap();
        await show(<MapMeasure map={map} points={[DENVER]} scaleUnit="metric" following/>);
        expect(screen.queryByTestId('measure-cursor')).not.toBeInTheDocument();
        moveMouse(map, BOULDER.lon, BOULDER.lat, 120, 80);
        const note = screen.getByTestId('measure-cursor');
        expect(note).toHaveTextContent('38.9 km');
        expect(note.style.left).toBe('120px');
        expect(kinds(map)).toEqual(['point', 'cursor']);
        // How much higher the ground under the cursor is, once it is read.
        await waitFor(() => expect(screen.getByTestId('measure-cursor')).toHaveTextContent('+100 m'));
        // The mouse left the map.
        act(() => map.fire('mouseout'));
        expect(screen.queryByTestId('measure-cursor')).not.toBeInTheDocument();
        expect(kinds(map)).toEqual(['point']);
    });

    test('the cursor says how long the whole measurement would be', async () => {
        const map = new FakeMap();
        const points = [{lon: 0, lat: 0}, {lon: 0, lat: 1}];
        await show(<MapMeasure map={map} points={points} scaleUnit="metric" following/>);
        moveMouse(map, 0, 2);
        expect(screen.getByTestId('measure-cursor')).toHaveTextContent('111 kmTotal 222 km');
    });

    test('does not follow the mouse unless it is told to', async () => {
        const map = new FakeMap();
        await show(<MapMeasure map={map} points={[DENVER]} scaleUnit="metric"/>);
        moveMouse(map, BOULDER.lon, BOULDER.lat);
        expect(screen.queryByTestId('measure-cursor')).not.toBeInTheDocument();
        expect(kinds(map)).toEqual(['point']);
        expect(screen.queryByRole('button', {name: 'Done'})).not.toBeInTheDocument();
    });

    test('is only its lines while something else has the map: no panel, and no cursor followed', async () => {
        const map = new FakeMap();
        const onDone = jest.fn();
        await show(<MapMeasure map={map} points={[DENVER, BOULDER]} scaleUnit="metric" following quiet
                               onDone={onDone}/>);
        expect(screen.queryByRole('region', {name: 'Measure distance'})).not.toBeInTheDocument();
        moveMouse(map, -105.5, 40.2);
        expect(screen.queryByTestId('measure-cursor')).not.toBeInTheDocument();
        expect(kinds(map)).toEqual(['leg', 'label', 'point', 'point']);
        // Escape is the other thing's to hear.
        fireEvent.keyDown(window, {key: 'Escape'});
        expect(onDone).not.toHaveBeenCalled();
    });

    test('Undo, Done, Clear and Escape tell the map', async () => {
        const map = new FakeMap();
        const [onUndo, onDone, onClear] = [jest.fn(), jest.fn(), jest.fn()];
        await show(<MapMeasure map={map} points={[DENVER, BOULDER]} scaleUnit="metric" following
                             onUndo={onUndo} onDone={onDone} onClear={onClear}/>);
        fireEvent.click(screen.getByRole('button', {name: 'Undo'}));
        expect(onUndo).toHaveBeenCalledTimes(1);
        fireEvent.click(screen.getByRole('button', {name: 'Done'}));
        expect(onDone).toHaveBeenCalledTimes(1);
        fireEvent.keyDown(window, {key: 'Escape'});
        expect(onDone).toHaveBeenCalledTimes(2);
        fireEvent.click(screen.getByRole('button', {name: 'Clear'}));
        expect(onClear).toHaveBeenCalledTimes(1);
    });

    test('is put back when the style of the map changes', async () => {
        const map = new FakeMap();
        await show(<MapMeasure map={map} points={[DENVER, BOULDER]} scaleUnit="metric"/>);
        act(() => map.changeStyle());
        expect(map.layers.length).toBeGreaterThan(0);
        expect(kinds(map)).toEqual(['leg', 'label', 'point', 'point']);
    });

    test('takes its layers with it', async () => {
        const map = new FakeMap();
        const {unmount} = await show(<MapMeasure map={map} points={[DENVER, BOULDER]} scaleUnit="metric"/>);
        unmount();
        expect(map.layers).toEqual([]);
        expect(map.sources).toEqual({});
        expect(map.handlers['style.load']).toEqual([]);
    });
});
