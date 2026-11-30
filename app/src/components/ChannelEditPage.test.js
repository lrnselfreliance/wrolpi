import React from 'react';
import {createTestForm, render, screen} from '../test-utils';
import userEvent from '@testing-library/user-event';
import {ChannelEditPage} from './Channels';

jest.mock('react-router', () => ({
    ...jest.requireActual('react-router'),
    useParams: () => ({channelId: '1'}),
    useNavigate: () => jest.fn(),
}));

const mockUseChannel = jest.fn();
jest.mock('../hooks/customHooks', () => ({
    ...jest.requireActual('../hooks/customHooks'),
    useChannel: (...args) => mockUseChannel(...args),
    // Named here: a circular import leaves the spread above without it when this factory runs.
    useWROLMode: () => false,
}));

jest.mock('./Common', () => ({
    ...jest.requireActual('./Common'),
    useTitle: jest.fn(),
}));

jest.mock('./collections/CollectionEditForm', () => ({
    CollectionEditForm: ({title, actionButtons}) => (
        <div data-testid="collection-edit-form">
            <h1>{title}</h1>
            <div data-testid="action-buttons">{actionButtons}</div>
        </div>
    ),
}));

jest.mock('./collections/CollectionTagModal', () => ({CollectionTagModal: () => null}));
jest.mock('./collections/CollectionReorganizeModal', () => ({CollectionReorganizeModal: () => null}));

jest.mock('./admin/Downloads', () => ({
    RecurringDownloadsTable: () => <div data-testid="recurring-downloads"/>,
}));

// These tests check which directory the page shares, not the modal.
jest.mock('./ShareTorrentModal', () => ({
    ShareTorrentModal: ({open, path}) => open ? <div data-testid="share-torrent-modal">{path}</div> : null,
}));

const channel = (overrides = {}) => ({
    id: 1,
    collection_id: 11,
    name: 'Learn the Sky',
    directory: 'videos/Astronomy/Learn the Sky',
    tag_name: null,
    downloads: [],
    ...overrides,
});

const renderChannel = (overrides, savedDirectory = 'videos/Astronomy/Learn the Sky') => {
    const value = channel(overrides);
    mockUseChannel.mockReturnValue({
        channel: value,
        savedDirectory,
        form: createTestForm(value, {overrides: {ready: true, loading: false}}),
        fetchChannel: jest.fn(),
    });
    render(<ChannelEditPage/>);
};

describe('ChannelEditPage Share', () => {
    beforeEach(() => {
        jest.clearAllMocks();
    });

    it('shares the channel directory as a torrent', async () => {
        renderChannel();
        const share = screen.getByRole('button', {name: /share/i});
        expect(screen.getByTestId('action-buttons')).toContainElement(share);
        await userEvent.click(share);
        expect(screen.getByTestId('share-torrent-modal')).toHaveTextContent('videos/Astronomy/Learn the Sky');
    });

    it('shares the saved directory, not one picked in the form but not saved', async () => {
        // The form (channel = form.formData) already holds the picked directory; the server still has the old one.
        renderChannel({directory: 'videos/Somewhere Else'}, 'videos/Astronomy/Learn the Sky');
        await userEvent.click(screen.getByRole('button', {name: /share/i}));
        expect(screen.getByTestId('share-torrent-modal')).toHaveTextContent('videos/Astronomy/Learn the Sky');
        expect(screen.getByTestId('share-torrent-modal')).not.toHaveTextContent('Somewhere Else');
    });
});
