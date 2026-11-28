import React from 'react';
import {fireEvent, screen, waitFor} from '@testing-library/react';
import {render} from '../test-utils';
import {TorrentDownloadForm, validTorrentUrls} from './Download';
import {getTorrents, postDownload, uploadTorrent} from '../api';

jest.mock('../api', () => ({
    ...jest.requireActual('../api'),
    getTorrents: jest.fn(),
    postDownload: jest.fn().mockResolvedValue(true),
    uploadTorrent: jest.fn().mockResolvedValue({hash: 'a'.repeat(40), name: 'planet'}),
}));

const HASH = 'b'.repeat(40);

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
});
