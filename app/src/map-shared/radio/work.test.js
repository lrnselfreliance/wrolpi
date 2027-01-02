import {coverageFrame, coverageRows, linkBudget} from './model.js';
import {ROWS_PER_TASK, runCoverage, serveRadio, taskRows} from './work.js';

const inputs = {
    terrain: null,
    origin: {lon: 0, lat: 0},
    frame: coverageFrame(20000, 20),
    budget: linkBudget({mhz: 146, watts: 5, feedLoss: 0, height: 10, gain: 3, otherHeight: 1.5, otherGain: 0,
        otherWatts: 5, sensitivity: -110}),
};

// A worker as pool.js sees it, which answers on the page as radio.worker.js does.
function pageWorker() {
    const scope = {postMessage: (data) => setTimeout(() => worker.onmessage?.({data}), 0)};
    const worker = {postMessage: (data) => scope.onmessage({data}), terminate: jest.fn()};
    serveRadio(scope);
    return worker;
}

test('the tasks cover every row once', () => {
    expect(taskRows(0, 20)).toEqual([0, ROWS_PER_TASK]);
    expect(taskRows(2, 20)).toEqual([2 * ROWS_PER_TASK, 20]);
});

test('workers give the grid the page gives', async () => {
    const whole = coverageRows(inputs, 0, inputs.frame.ny);
    const onProgress = jest.fn();
    const grid = await runCoverage(inputs, {count: 2, makeWorker: pageWorker, onProgress});
    expect(Array.from(grid.values)).toEqual(Array.from(whole));
    expect(grid.nx).toBe(20);
    expect(onProgress).toHaveBeenLastCalledWith(3, 3);
});

test('without workers the page calculates it', async () => {
    const whole = coverageRows(inputs, 0, inputs.frame.ny);
    const grid = await runCoverage(inputs, {count: 2, makeWorker: () => null});
    expect(Array.from(grid.values)).toEqual(Array.from(whole));
});

test('aborted, there is no grid', async () => {
    const controller = new AbortController();
    controller.abort();
    expect(await runCoverage(inputs, {count: 2, makeWorker: () => null, signal: controller.signal})).toBeNull();
    expect(await runCoverage(inputs, {count: 2, makeWorker: pageWorker, signal: controller.signal})).toBeNull();
});
