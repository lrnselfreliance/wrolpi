import React from 'react';
import {fireEvent, screen, waitFor} from '@testing-library/react';
import {render} from '../test-utils';
import {TorrentDownloadForm, validTorrentUrls} from './Download';
import {getTorrents, postDownload, uploadTorrent} from '../api';
import {toast} from './ui';

jest.mock('../api', () => ({
    ...jest.requireActual('../api'),
    getTorrents: jest.fn(),
    // The destination field searches directories; no request leaves the test.
    // (A plain function: the search is debounced and can land after resetMocks clears a jest.fn.)
    searchDirectories: () => Promise.resolve(
        {directories: [], channel_directories: [], domain_directories: [], is_dir: false}),
    postDownload: jest.fn().mockResolvedValue(true),
    uploadTorrent: jest.fn().mockResolvedValue({hash: 'a'.repeat(40), name: 'planet'}),
}));

const HASH = 'b'.repeat(40);

// Toasts render through Mantine notifications, which the test providers do not include.
jest.mock('./ui', () => ({
    ...jest.requireActual('./ui'),
    toast: jest.fn(),
}));

describe('validTorrentUrls', () => {
    test('magnet links and .torrent URLs, one per line', () => {
        expect(validTorrentUrls(`magnet:?xt=urn:btih:${HASH}\nhttps://example.com/planet.torrent`)).toBe(true);
        expect(validTorrentUrls('')).toBe(false);
        expect(validTorrentUrls('ftp://example.com/x.torrent')).toBe(false);
        expect(validTorrentUrls('not a url')).toBe(false);
    });
});

describe('TorrentDownloadForm', () => {
    beforeEach(() => {
        jest.clearAllMocks();
        getTorrents.mockResolvedValue({vpn: {state: 'connected', public_ip: '203.0.113.99'}, torrents: []});
    });

    test('shows the address peers will see', async () => {
        render(<TorrentDownloadForm onCancel={jest.fn()}/>);
        expect(await screen.findByText(/VPN connected/)).toHaveTextContent('peers see 203.0.113.99');
    });

    test('warns while the VPN is down', async () => {
        getTorrents.mockResolvedValue({vpn: {state: 'stopped'}, torrents: []});
        render(<TorrentDownloadForm onCancel={jest.fn()}/>);
        expect(await screen.findByText('The VPN is not connected')).toBeInTheDocument();
        expect(screen.getByText('Set up the VPN')).toBeInTheDocument();
    });

    test('downloads magnet links with the torrent downloader', async () => {
        render(<TorrentDownloadForm onCancel={jest.fn()}/>);
        fireEvent.change(screen.getByLabelText(/Magnet links/), {target: {value: `magnet:?xt=urn:btih:${HASH}`}});
        await waitFor(() => expect(screen.getByText('Download').closest('button')).toBeEnabled());
        fireEvent.click(screen.getByText('Download'));
        await waitFor(() => expect(postDownload).toHaveBeenCalledWith(
            {downloader: 'torrent', destination: null, urls: [`magnet:?xt=urn:btih:${HASH}`]}));
        expect(uploadTorrent).not.toHaveBeenCalled();
    });

    test('uploads a chosen .torrent file without needing a URL', async () => {
        render(<TorrentDownloadForm onCancel={jest.fn()}/>);
        const file = new File(['d4:infodee'], 'planet.torrent', {type: 'application/x-bittorrent'});
        fireEvent.change(screen.getByTestId('torrent-file'), {target: {files: [file]}});
        expect(await screen.findByText('planet.torrent')).toBeInTheDocument();
        await waitFor(() => expect(screen.getByText('Download').closest('button')).toBeEnabled());
        fireEvent.click(screen.getByText('Download'));
        await waitFor(() => expect(uploadTorrent).toHaveBeenCalledWith(file, null));
        expect(postDownload).not.toHaveBeenCalled();
    });

    test('Download waits for a URL or a file', async () => {
        render(<TorrentDownloadForm onCancel={jest.fn()}/>);
        await screen.findByText(/VPN connected/);
        expect(screen.getByText('Download').closest('button')).toBeDisabled();
    });

    test('a refused .torrent file is shown to the user', async () => {
        uploadTorrent.mockRejectedValueOnce(new Error('That is not a .torrent file'));
        render(<TorrentDownloadForm onCancel={jest.fn()}/>);
        fireEvent.change(screen.getByTestId('torrent-file'), {target: {files: [new File(['x'], 'bad.torrent')]}});
        await waitFor(() => expect(screen.getByText('Download').closest('button')).toBeEnabled());
        fireEvent.click(screen.getByText('Download'));
        await waitFor(() => expect(toast).toHaveBeenCalledWith(
            expect.objectContaining({type: 'error', description: 'That is not a .torrent file'})));
    });

    test('says the VPN state is unknown when it cannot be loaded', async () => {
        getTorrents.mockRejectedValue(new Error('The API is not responding'));
        render(<TorrentDownloadForm onCancel={jest.fn()}/>);
        expect(await screen.findByText(/VPN state is unknown/)).toBeInTheDocument();
    });
});
