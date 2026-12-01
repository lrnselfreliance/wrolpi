import React from 'react';
import {fireEvent, screen, waitFor} from '@testing-library/react';
import {render} from '../test-utils';
import {ShareTorrentModal} from './ShareTorrentModal';
import {getJob, getTorrents, shareTorrent} from '../api';

// Listed, not spread from the real module: loading api.js loads VideoEditMenu (useJob), which would then get a second
// copy of these mocks.
jest.mock('../api', () => ({
    getTorrents: jest.fn(),
    shareTorrent: jest.fn(),
    getJob: jest.fn(),
    cancelJob: jest.fn(),
    fetchVideoDownloadDefaults: jest.fn(),
    transcodeVideo: jest.fn(),
    updateVideo: jest.fn(),
}));

jest.mock('./ui', () => ({
    ...jest.requireActual('./ui'),
    toast: jest.fn(),
}));

const TRACKERS = ['udp://tracker.opentrackr.org:1337/announce', 'udp://tracker.torrent.eu.org:451/announce'];

describe('ShareTorrentModal', () => {
    beforeEach(() => {
        jest.clearAllMocks();
        getTorrents.mockResolvedValue({vpn: {state: 'connected'}, trackers: TRACKERS, torrents: []});
    });

    test('offers the remembered trackers', async () => {
        render(<ShareTorrentModal open path='maps/planet.pmtiles' onClose={jest.fn()}/>);
        await waitFor(() => expect(screen.getByLabelText(/^Trackers/)).toHaveValue(TRACKERS.join('\n')));
        expect(screen.getByText('maps/planet.pmtiles')).toBeInTheDocument();
    });

    test('names the torrent after the last part of the path, not the directories above it', async () => {
        render(<ShareTorrentModal open path='playlists/Radio/Sigint' onClose={jest.fn()}/>);
        await waitFor(() => expect(getTorrents).toHaveBeenCalled());
        expect(screen.getByText('Sigint')).toBeInTheDocument();
        expect(screen.getByText('playlists/Radio/Sigint')).toBeInTheDocument();
    });

    test('warns while the VPN is down', async () => {
        getTorrents.mockResolvedValue({vpn: {state: 'stopped'}, trackers: [], torrents: []});
        render(<ShareTorrentModal open path='maps/planet.pmtiles' onClose={jest.fn()}/>);
        expect(await screen.findByText(/VPN is not connected/)).toBeInTheDocument();
    });

    test('says the VPN state is unknown when it cannot be loaded', async () => {
        getTorrents.mockRejectedValue(new Error('The API is not responding'));
        render(<ShareTorrentModal open path='maps/planet.pmtiles' onClose={jest.fn()}/>);
        expect(await screen.findByText(/VPN state is unknown/)).toBeInTheDocument();
    });

    test('makes the torrent and follows the job to its magnet link', async () => {
        shareTorrent.mockResolvedValue('job-1');
        getJob.mockResolvedValue({id: 'job-1', status: 'complete', progress: 100, log: [],
            result: {hash: 'a'.repeat(40), name: 'planet.pmtiles', magnet: 'magnet:?xt=urn:btih:aaaa'}});
        render(<ShareTorrentModal open path='maps/planet.pmtiles' onClose={jest.fn()}/>);
        await waitFor(() => expect(screen.getByLabelText(/^Trackers/)).toHaveValue(TRACKERS.join('\n')));
        fireEvent.change(screen.getByLabelText(/^Web seeds/),
            {target: {value: 'https://cdn.example/planet.pmtiles\n\n'}});
        fireEvent.click(screen.getByLabelText('Use these trackers next time'));
        fireEvent.click(screen.getByText('Make Torrent'));
        await waitFor(() => expect(shareTorrent).toHaveBeenCalledWith(
            'maps/planet.pmtiles', TRACKERS, ['https://cdn.example/planet.pmtiles'], true));
        expect(await screen.findByText('Seeding planet.pmtiles')).toBeInTheDocument();
        expect(screen.getByText('Copy Magnet Link')).toBeInTheDocument();
        expect(screen.getByText('Close')).toBeInTheDocument();
    });
});
