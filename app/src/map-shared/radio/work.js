// The coverage of a transmitter, spread over workers (radio.worker.js), each given rows of the grid.
// No imports from the app.
import {coverageRows} from './model.js';
import {runPool} from '../fallout/pool.js';

// How many rows of the grid a task is: few enough that the progress moves.
export const ROWS_PER_TASK = 8;

// The rows ([from, to)) of task `k` of a grid `ny` rows high.
export function taskRows(k, ny) {
    return [k * ROWS_PER_TASK, Math.min((k + 1) * ROWS_PER_TASK, ny)];
}

// Answer pool.js's messages to a worker, `scope` (its self): 'start' is what coverageRows takes,
// each 'task' (`k`) is some of its rows.
export function serveRadio(scope) {
    let start = null;
    scope.onmessage = ({data}) => {
        if (data.type === 'start') {
            start = data;
            return;
        }
        if (data.type !== 'task' || !start) return;
        const {k} = data;
        try {
            const result = coverageRows(start, ...taskRows(k, start.frame.ny));
            scope.postMessage({type: 'done', k, done: 1, result}, [result.buffer]);
        } catch (e) {
            scope.postMessage({type: 'error', k, message: String(e?.stack || e)});
        }
    };
}

const pause = () => new Promise((resolve) => setTimeout(resolve, 0));

// The coverage grid ({...frame, values}) of `inputs` ({terrain, origin, frame, budget}), or null if
// `signal` is aborted.  By `count` workers from `makeWorker()`; on the page where there are none, or
// they fail.  `onProgress(done, total)` hears how far along it is.
export async function runCoverage(inputs, {count, makeWorker, signal, onProgress = () => null}) {
    const {frame} = inputs;
    const tasks = Math.ceil(frame.ny / ROWS_PER_TASK);
    let parts = null;
    try {
        parts = await runPool({tasks, start: inputs, total: tasks, count, makeWorker, signal, onProgress});
        if (!parts) return null;
    } catch (e) {
        // No workers here: the page does it, stopping between tasks so it can be cancelled.
        parts = [];
        for (let k = 0; k < tasks; k++) {
            if (signal?.aborted) return null;
            parts.push(coverageRows(inputs, ...taskRows(k, frame.ny)));
            onProgress(k + 1, tasks);
            await pause();
        }
        if (signal?.aborted) return null;
    }
    const values = new Uint8Array(frame.nx * frame.ny);
    parts.forEach((part, k) => values.set(part, k * ROWS_PER_TASK * frame.nx));
    return {...frame, values};
}
