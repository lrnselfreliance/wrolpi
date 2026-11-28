import React from 'react';
import {act, fireEvent, screen, waitFor, within} from '@testing-library/react';
import {render} from '../../test-utils';
import {TorrentsPage} from './Torrents';
import {
    getTorrents,
    pauseTorrent,
    removeTorrent,
    resumeTorrent,
    setTorrentShareLimits,
    setTorrentSpeedLimits,
} from '../../api';

jest.mock('../../api', () => ({
    ...jest.requireActual('../../api'),
    getTorrents: jest.fn(),
    pauseTorrent: jest.fn().mockResolvedValue(null),
    resumeTorrent: jest.fn().mockResolvedValue(null),
    removeTorrent: jest.fn().mockResolvedValue(null),
    setTorrentShareLimits: jest.fn().mockResolvedValue(null),
    setTorrentSpeedLimits: jest.fn().mockResolvedValue(null),
}));

jest.mock('../ui', () => ({
    ...jest.requireActual('../ui'),
    toast: jest.fn(),
}));

const HASH = 'a'.repeat(40);
const planet = {
    hash: HASH, name: 'planet.pmtiles', size: 125 * 1024 ** 3, progress: 1, state: 'stalledUP', ratio: 3.25,
    upload_speed: 2048, download_speed: 0, eta: null, peers: 4, seeds: 0, save_path: 'maps', managed: true,
    paused: false, seed_ratio_limit: null, seed_time_limit: null, magnet: `magnet:?xt=urn:btih:${HASH}`,
};
const status = (overrides = {}) => ({
    running: true, error: null, connection_status: 'connected', upload_speed: 2048, download_speed: 0,
    limits: {upload: 0, download: 0},
    vpn: {state: 'connected', public_ip: '203.0.113.99', forwarded_port: 36523},
    torrents: [planet],
    ...overrides,
});

describe('TorrentsPage', () => {
    beforeEach(() => {
        jest.clearAllMocks();
        getTorrents.mockResolvedValue(status());
    });

    test('shows the VPN, connectability, and each torrent', async () => {
        render(<TorrentsPage/>);
        expect(await screen.findByText('planet.pmtiles')).toBeInTheDocument();
        // Where the VPN is set up, even while it is connected.
        expect(screen.getByText('VPN settings').closest('a')).toHaveAttribute('href', '/admin/controller#vpn');
        const vpn = screen.getByTestId('torrents-vpn');
        expect(vpn).toHaveTextContent('Connected');
        expect(vpn).toHaveTextContent('Peers see 203.0.113.99');
        expect(vpn).toHaveTextContent('Port 36523');
        expect(screen.getByTestId('torrents-transfer')).toHaveTextContent('Peers can connect to this WROLPi');
        expect(screen.getByText(/Seeding/)).toBeInTheDocument();
        expect(screen.getByText('3.25')).toBeInTheDocument();
    });

    test('says torrents are stopped while the VPN is down', async () => {
        getTorrents.mockResolvedValue(status({vpn: {state: 'error', error: 'wg setconf failed'}}));
        render(<TorrentsPage/>);
        expect(await screen.findByText(/stopped until it connects/)).toBeInTheDocument();
        expect(screen.getByText('VPN settings')).toBeInTheDocument();
    });

    test('says when qBittorrent is not running', async () => {
        getTorrents.mockResolvedValue(status({running: false, error: 'Cannot reach qBittorrent', torrents: []}));
        render(<TorrentsPage/>);
        expect(await screen.findByText('qBittorrent is not running')).toBeInTheDocument();
        // Its torrents are still in the config; the list is unknown, not empty.
        expect(screen.queryByText(/No torrents yet/)).not.toBeInTheDocument();
        expect(screen.getByText(/cannot be shown while qBittorrent is not running/)).toBeInTheDocument();
    });

    test('says there are no torrents only when qBittorrent says so', async () => {
        getTorrents.mockResolvedValue(status({torrents: []}));
        render(<TorrentsPage/>);
        expect(await screen.findByText(/No torrents yet/)).toBeInTheDocument();
    });

    test('peers cannot connect while the VPN is down', async () => {
        // qBittorrent's own flag is not the VPN.
        getTorrents.mockResolvedValue(status({vpn: {state: 'stopped'}}));
        render(<TorrentsPage/>);
        await screen.findByText('planet.pmtiles');
        expect(screen.getByTestId('torrents-transfer')).not.toHaveTextContent('Peers can connect');
    });

    test('WROL Mode is named, not "until it connects"', async () => {
        getTorrents.mockResolvedValue(status({vpn: {state: 'wrol_mode'}}));
        render(<TorrentsPage/>);
        expect(await screen.findByText(/Torrents are stopped: WROL Mode is on/)).toBeInTheDocument();
        expect(screen.queryByText(/until it connects/)).not.toBeInTheDocument();
    });

    test('a failed refresh is shown, and the last VPN state is not presented as current', async () => {
        jest.useFakeTimers();
        try {
            render(<TorrentsPage/>);
            await waitFor(() => expect(screen.getByTestId('torrents-vpn')).toHaveTextContent('Connected'));
            getTorrents.mockRejectedValue(new Error('The API is not responding'));
            await act(async () => {
                jest.advanceTimersByTime(5000);
            });
            expect(await screen.findByText(/The API is not responding/)).toBeInTheDocument();
            expect(screen.getByTestId('torrents-vpn')).not.toHaveTextContent('Connected');
            expect(screen.getByTestId('torrents-vpn')).toHaveTextContent('Unknown');
        } finally {
            jest.useRealTimers();
        }
    });

    test('an older response does not replace a newer one', async () => {
        jest.useFakeTimers();
        try {
            const resolvers = [];
            getTorrents.mockImplementation(() => new Promise(resolve => resolvers.push(resolve)));
            render(<TorrentsPage/>);
            await waitFor(() => expect(resolvers.length).toBe(1));
            await act(async () => {
                jest.advanceTimersByTime(5000);
            });
            await waitFor(() => expect(resolvers.length).toBe(2));
            await act(async () => {
                resolvers[1](status());
            });
            await act(async () => {
                resolvers[0](status({vpn: {state: 'error'}}));
            });
            expect(screen.getByTestId('torrents-vpn')).toHaveTextContent('Connected');
        } finally {
            jest.useRealTimers();
        }
    });

    test('pause and resume', async () => {
        render(<TorrentsPage/>);
        const pause = await screen.findByLabelText('Pause');
        // What the server reports once it is paused; the page fetches again after acting.
        getTorrents.mockResolvedValue(status({torrents: [{...planet, paused: true, state: 'stoppedUP'}]}));
        fireEvent.click(pause);
        await waitFor(() => expect(pauseTorrent).toHaveBeenCalledWith(HASH));
        fireEvent.click(await screen.findByLabelText('Resume'));
        await waitFor(() => expect(resumeTorrent).toHaveBeenCalledWith(HASH));
    });

    test('removing keeps the files unless asked', async () => {
        render(<TorrentsPage/>);
        fireEvent.click(await screen.findByLabelText('Remove'));
        let dialog = await screen.findByRole('dialog');
        fireEvent.click(within(dialog).getByText('Remove'));
        await waitFor(() => expect(removeTorrent).toHaveBeenCalledWith(HASH, false));

        fireEvent.click(await screen.findByLabelText('Remove'));
        dialog = await screen.findByRole('dialog');
        fireEvent.click(within(dialog).getByLabelText('Also delete its files'));
        fireEvent.click(within(dialog).getByText('Remove and Delete Files'));
        await waitFor(() => expect(removeTorrent).toHaveBeenCalledWith(HASH, true));
    });

    test('seeding limits', async () => {
        render(<TorrentsPage/>);
        fireEvent.click(await screen.findByLabelText('Seeding limits'));
        const dialog = await screen.findByRole('dialog');
        fireEvent.change(within(dialog).getByLabelText('At ratio (uploaded ÷ size)'), {target: {value: '2'}});
        fireEvent.change(within(dialog).getByLabelText('After hours seeding'), {target: {value: '24'}});
        fireEvent.click(within(dialog).getByText('Save'));
        await waitFor(() => expect(setTorrentShareLimits).toHaveBeenCalledWith(HASH, 2, 1440));
    });

    test('seeding hours keep what was saved', async () => {
        // 90 minutes is 1.5 hours, not 2; saving without a change keeps 90.
        getTorrents.mockResolvedValue(status({torrents: [{...planet, seed_time_limit: 90}]}));
        render(<TorrentsPage/>);
        fireEvent.click(await screen.findByLabelText('Seeding limits'));
        const dialog = await screen.findByRole('dialog');
        expect(within(dialog).getByLabelText('After hours seeding')).toHaveValue('1.5');
        fireEvent.click(within(dialog).getByText('Save'));
        await waitFor(() => expect(setTorrentShareLimits).toHaveBeenCalledWith(HASH, null, 90));
    });

    test('speed limits', async () => {
        render(<TorrentsPage/>);
        fireEvent.click(await screen.findByText('Speed Limits'));
        const dialog = await screen.findByRole('dialog');
        fireEvent.change(within(dialog).getByLabelText('Upload (KiB/s)'), {target: {value: '500'}});
        fireEvent.click(within(dialog).getByText('Save'));
        await waitFor(() => expect(setTorrentSpeedLimits).toHaveBeenCalledWith(500, 0));
    });
});
