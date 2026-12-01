import React from 'react';
import {Route, Routes} from 'react-router';
import {act, fireEvent, render, screen} from '../test-utils';
import {PlaylistEditPage, safeHref} from './Playlists';
import {getPlaylist} from '../api';

jest.mock('../api', () => ({
    ...jest.requireActual('../api'),
    getPlaylist: jest.fn(),
}));

// The edit form's layout is its own spec's concern; these specs need its fields and action row.
jest.mock('./collections/CollectionEditForm', () => ({
    CollectionEditForm: ({title, actionButtons, children}) => <div>
        <h1>{title}</h1>
        <div data-testid='action-buttons'>{actionButtons}</div>
        {children}
    </div>,
}));
jest.mock('./collections/CollectionTagModal', () => ({CollectionTagModal: () => null}));

// Which directory is shared is this spec's concern; the modal has its own.
jest.mock('./ShareTorrentModal', () => ({
    ShareTorrentModal: ({open, path}) => open ? <div data-testid='share-torrent-modal'>{path}</div> : null,
}));

// safeHref is the only thing standing between a stored playlist url item and an executable href,
// so every dangerous-scheme vector must return null.
describe('safeHref', () => {
    it('allows http(s) and relative WROLPi paths', () => {
        expect(safeHref('/map?lat=40.76&lon=-111.89&z=12')).toBe('/map?lat=40.76&lon=-111.89&z=12');
        expect(safeHref('/api/zim/1/entry/home')).toBe('/api/zim/1/entry/home');
        expect(safeHref('relative/path')).toBe('relative/path');
        expect(safeHref('http://example.com/page')).toBe('http://example.com/page');
        expect(safeHref('https://example.com/page')).toBe('https://example.com/page');
    });

    it('rejects empty values', () => {
        expect(safeHref('')).toBeNull();
        expect(safeHref(null)).toBeNull();
        expect(safeHref(undefined)).toBeNull();
    });

    it('rejects dangerous schemes', () => {
        expect(safeHref('javascript:alert(1)')).toBeNull();
        expect(safeHref('data:text/html,<script>alert(1)</script>')).toBeNull();
        expect(safeHref('vbscript:msgbox(1)')).toBeNull();
        expect(safeHref('blob:https://example.com/uuid')).toBeNull();
        expect(safeHref('file:///etc/passwd')).toBeNull();
    });

    it('rejects case and whitespace smuggling tricks', () => {
        expect(safeHref('JaVaScRiPt:alert(1)')).toBeNull();
        expect(safeHref(' javascript:alert(1)')).toBeNull();
        expect(safeHref('\tjavascript:alert(1)')).toBeNull();
        // The URL parser strips tab/newline anywhere, exactly as the browser does when resolving
        // the href -- so this must be detected as a javascript: URL and rejected.
        expect(safeHref('java\tscript:alert(1)')).toBeNull();
        expect(safeHref('java\nscript:alert(1)')).toBeNull();
    });

    it('treats percent-encoded schemes as harmless relative paths', () => {
        // Browsers do not percent-decode before scheme detection; this resolves as a relative
        // path, which is safe to keep.
        expect(safeHref('javascript%3Aalert(1)')).toBe('javascript%3Aalert(1)');
    });
});

describe('PlaylistEditPage Share', () => {
    it("shares the playlist's hardlink directory, not an unsaved directory", async () => {
        getPlaylist.mockResolvedValue({
            id: 3, collection_id: 3, name: 'Astronomy 101', kind: 'playlist', tag_name: 'Learning',
            directory: 'playlists/Learning/Astronomy 101', description: null, items: [],
        });
        render(<Routes>
            <Route path='/playlists/:playlistId/edit' element={<PlaylistEditPage/>}/>
        </Routes>, {route: '/playlists/3/edit'});
        await act(async () => {
        });

        // Commit a new directory to the form the way the field does (it calls onSelect on blur), without saving.
        const directoryInput = screen.getByPlaceholderText('Search directory names...');
        fireEvent.change(directoryInput, {target: {value: 'somewhere/else'}});
        fireEvent.blur(directoryInput);
        await act(async () => {
        });
        expect(screen.getByPlaceholderText('Search directory names...')).toHaveValue('somewhere/else');

        fireEvent.click(screen.getByRole('button', {name: /share/i}));
        expect(screen.getByTestId('share-torrent-modal')).toHaveTextContent('playlists/Learning/Astronomy 101');
        expect(screen.getByTestId('share-torrent-modal')).not.toHaveTextContent('somewhere/else');
    });
});
