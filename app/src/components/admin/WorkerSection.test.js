import React from 'react';
import {fireEvent, screen, waitFor, within} from '@testing-library/react';
import {renderWithProviders} from '../../test-utils';
import {describeEngine, describeQueue, WorkerSection} from './WorkerSection';
import {downloadWorkerModel, getWorkerStatus, saveSettings} from '../../api';

jest.mock('../../api', () => ({
    downloadWorkerModel: jest.fn(),
    getWorkerStatus: jest.fn(),
    saveSettings: jest.fn(),
}));

// The ui index re-exports `toast` from here.
jest.mock('../ui/toast', () => ({...jest.requireActual('../ui/toast'), toast: jest.fn()}));

const URL = 'http://192.0.2.5:8090';
const gpu = {name: 'NVIDIA GeForce GTX 980 Ti', driver: '550.163.01', memory_mib: 6144, compute_capability: '5.2'};
const ready = {
    ready: true,
    engine: {device: 'cuda', stack: 'legacy', compute_type: 'float32', reason: null, gpu},
    recommended_model: 'large-v3-turbo',
    models: {small: true, 'large-v3-turbo': false},
    running: 'abc', queued: 2,
};
const onCpu = {
    ...ready, running: null, queued: 0, recommended_model: 'small',
    engine: {device: 'cpu', stack: 'current', compute_type: 'int8', reason: 'No NVIDIA GPU was found.', gpu: null},
};

const renderSection = (settings = {}, context = {}) => renderWithProviders(
    <WorkerSection/>, {settings: {settings, fetchSettings: jest.fn(), ...context}});

describe('WorkerSection', () => {
    beforeEach(() => {
        jest.clearAllMocks();
        getWorkerStatus.mockResolvedValue({url: URL, status: ready, error: null});
        saveSettings.mockResolvedValue({ok: true});
    });

    test('helpers describe the engine and the queue', () => {
        expect(describeEngine(ready.engine)).toEqual('NVIDIA GeForce GTX 980 Ti (6 GB)');
        expect(describeEngine(onCpu.engine)).toEqual('CPU (slow)');
        expect(describeEngine(null)).toBeNull();
        expect(describeQueue(ready)).toEqual('1 running, 2 waiting');
        expect(describeQueue(onCpu)).toEqual('Idle');
    });

    test('with no Worker saved, nothing is asked of one', async () => {
        renderSection();
        expect(screen.getByLabelText('Worker URL')).toHaveValue('');
        expect(screen.getByRole('button', {name: 'Save'})).toBeDisabled();
        expect(screen.queryByText('Whisper models')).not.toBeInTheDocument();
        expect(getWorkerStatus).not.toHaveBeenCalled();
    });

    test('saves the URL, then reads the settings again', async () => {
        const fetchSettings = jest.fn();
        renderSection({}, {fetchSettings});
        fireEvent.change(screen.getByLabelText('Worker URL'), {target: {value: ` ${URL} `}});
        fireEvent.click(screen.getByRole('button', {name: 'Save'}));
        await waitFor(() => expect(saveSettings).toHaveBeenCalledWith({worker_url: URL}));
        await waitFor(() => expect(fetchSettings).toHaveBeenCalledTimes(1));
    });

    test('a refused URL is not read back', async () => {
        saveSettings.mockResolvedValue({ok: false});
        const fetchSettings = jest.fn();
        renderSection({}, {fetchSettings});
        fireEvent.change(screen.getByLabelText('Worker URL'), {target: {value: 'worker'}});
        fireEvent.click(screen.getByRole('button', {name: 'Save'}));
        await waitFor(() => expect(saveSettings).toHaveBeenCalled());
        await waitFor(() => expect(screen.getByRole('button', {name: 'Save'})).not.toBeDisabled());
        expect(fetchSettings).not.toHaveBeenCalled();
    });

    test('the URL can be cleared', async () => {
        renderSection({worker_url: URL});
        fireEvent.change(screen.getByLabelText('Worker URL'), {target: {value: ''}});
        fireEvent.click(screen.getByRole('button', {name: 'Save'}));
        await waitFor(() => expect(saveSettings).toHaveBeenCalledWith({worker_url: ''}));
    });

    test('shows a ready Worker: its GPU, its queue, and its models', async () => {
        renderSection({worker_url: URL});
        expect(screen.getByLabelText('Worker URL')).toHaveValue(URL);
        expect(await screen.findByText('Ready')).toBeInTheDocument();
        expect(screen.getByText(/NVIDIA GeForce GTX 980 Ti \(6 GB\)/)).toBeInTheDocument();
        expect(screen.getByText('1 running, 2 waiting')).toBeInTheDocument();

        expect(within(screen.getByTestId('worker-model-small')).getByText('Downloaded')).toBeInTheDocument();
        const recommended = screen.getByTestId('worker-model-large-v3-turbo');
        expect(within(recommended).getByText('large-v3-turbo (recommended)')).toBeInTheDocument();
        // Captions need the recommended model.
        expect(screen.getByText(/has not downloaded its recommended model/)).toBeInTheDocument();

        downloadWorkerModel.mockResolvedValue({id: 'job', kind: 'download'});
        fireEvent.click(within(recommended).getByRole('button', {name: 'Download'}));
        await waitFor(() => expect(downloadWorkerModel).toHaveBeenCalledWith('large-v3-turbo'));
    });

    test('a download the Worker reports keeps its button busy, across a reload of the page', async () => {
        getWorkerStatus.mockResolvedValue({
            url: URL, error: null,
            status: {...ready, downloads: {'large-v3-turbo': {status: 'running', error: null}}},
        });
        renderSection({worker_url: URL});
        const row = await screen.findByTestId('worker-model-large-v3-turbo');
        expect(within(row).getByRole('button', {name: /Download/})).toBeDisabled();
        expect(within(row).queryByText(/Download failed/)).not.toBeInTheDocument();
    });

    test('a download that failed says why, and can be tried again', async () => {
        getWorkerStatus.mockResolvedValue({
            url: URL, error: null,
            status: {...ready, downloads: {'large-v3-turbo': {status: 'failed', error: 'No Internet'}}},
        });
        downloadWorkerModel.mockResolvedValue({});
        renderSection({worker_url: URL});
        const row = await screen.findByTestId('worker-model-large-v3-turbo');
        expect(within(row).getByText('Download failed: No Internet')).toBeInTheDocument();
        const button = within(row).getByRole('button', {name: /Download/});
        expect(button).not.toBeDisabled();

        // Trying again asks the Worker, then reads its status: the new download is what the button follows.
        getWorkerStatus.mockResolvedValue({
            url: URL, error: null,
            status: {...ready, downloads: {'large-v3-turbo': {status: 'queued', error: null}}},
        });
        fireEvent.click(button);
        await waitFor(() => expect(downloadWorkerModel).toHaveBeenCalledWith('large-v3-turbo'));
        await waitFor(() => expect(within(row).queryByText(/Download failed/)).not.toBeInTheDocument());
        expect(within(row).getByRole('button', {name: /Download/})).toBeDisabled();
    });

    test('a download the Worker refuses leaves its button usable', async () => {
        downloadWorkerModel.mockRejectedValue(new Error('refused'));
        renderSection({worker_url: URL});
        const row = await screen.findByTestId('worker-model-large-v3-turbo');
        fireEvent.click(within(row).getByRole('button', {name: /Download/}));
        await waitFor(() => expect(downloadWorkerModel).toHaveBeenCalled());
        await waitFor(() => expect(within(row).getByRole('button', {name: /Download/})).not.toBeDisabled());
    });

    test('says why a Worker is not using a GPU', async () => {
        getWorkerStatus.mockResolvedValue({url: URL, status: onCpu, error: null});
        renderSection({worker_url: URL});
        expect(await screen.findByText('No NVIDIA GPU was found.')).toBeInTheDocument();
        expect(screen.getByText(/CPU \(slow\)/)).toBeInTheDocument();
        expect(screen.queryByText(/has not downloaded its recommended model/)).not.toBeInTheDocument();
    });

    test('says a Worker is still starting', async () => {
        getWorkerStatus.mockResolvedValue({url: URL, status: {...ready, ready: false, engine: null}, error: null});
        renderSection({worker_url: URL});
        expect(await screen.findByText('Starting')).toBeInTheDocument();
        expect(screen.queryByText('Whisper models')).not.toBeInTheDocument();
    });

    test('says a Worker cannot be reached', async () => {
        getWorkerStatus.mockResolvedValue({url: URL, status: null, error: `Cannot reach the Worker at ${URL}`});
        renderSection({worker_url: URL});
        expect(await screen.findByText('Unreachable')).toBeInTheDocument();
        expect(screen.getByText(`Cannot reach the Worker at ${URL}`)).toBeInTheDocument();
    });

    test('a failed status request is shown, not thrown', async () => {
        getWorkerStatus.mockRejectedValue(new Error('Could not get the Worker status.'));
        renderSection({worker_url: URL});
        expect(await screen.findByText('Could not get the Worker status.')).toBeInTheDocument();
    });

    test('WROL Mode disables changes', async () => {
        renderSection({worker_url: URL, wrol_mode: true});
        expect(screen.getByLabelText('Worker URL')).toBeDisabled();
        const recommended = await screen.findByTestId('worker-model-large-v3-turbo');
        expect(within(recommended).getByRole('button', {name: 'Download'})).toBeDisabled();
    });
});
