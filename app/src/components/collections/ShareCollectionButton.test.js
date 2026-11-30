import React from 'react';
import {screen, waitFor} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {render} from '../../test-utils';
import {settingsFixture} from '../../test-fixtures';
import {ShareCollectionButton} from './ShareCollectionButton';
import {getTorrents} from '../../api';

// Listed, not spread from the real module (see ShareTorrentModal.test.js).
jest.mock('../../api', () => ({
    getTorrents: jest.fn(),
    shareTorrent: jest.fn(),
    getJob: jest.fn(),
    cancelJob: jest.fn(),
    fetchVideoDownloadDefaults: jest.fn(),
    transcodeVideo: jest.fn(),
    updateVideo: jest.fn(),
}));

describe('ShareCollectionButton', () => {
    beforeEach(() => {
        jest.clearAllMocks();
        getTorrents.mockResolvedValue({vpn: {state: 'connected'}, trackers: [], torrents: []});
    });

    test('opens Share as Torrent for the collection directory', async () => {
        render(<ShareCollectionButton directory='videos/Learn the Sky'/>);
        await userEvent.click(screen.getByRole('button', {name: /share/i}));
        expect(await screen.findByText('Share as Torrent')).toBeInTheDocument();
        expect(screen.getByText('videos/Learn the Sky')).toBeInTheDocument();
        await waitFor(() => expect(getTorrents).toHaveBeenCalled());
    });

    test('is not a submit button (it sits in the collection edit form)', () => {
        render(<ShareCollectionButton directory='videos/Learn the Sky'/>);
        expect(screen.getByRole('button', {name: /share/i})).toHaveAttribute('type', 'button');
    });

    test('is disabled without a directory', () => {
        render(<ShareCollectionButton directory={null}/>);
        expect(screen.getByRole('button', {name: /share/i})).toBeDisabled();
    });

    test('is disabled in WROL Mode', () => {
        render(<ShareCollectionButton directory='videos/Learn the Sky'/>,
            {settings: {settings: settingsFixture({wrol_mode: true})}});
        expect(screen.getByRole('button', {name: /share/i})).toBeDisabled();
    });
});
