import React from 'react';
import {screen} from '@testing-library/react';
import {Route, Routes} from 'react-router';
import {render} from '../../test-utils';
import AdminRoute from './AdminRoute';

jest.mock('./Downloads', () => ({DownloadsPage: () => <div>Downloads page</div>}));
jest.mock('./Torrents', () => ({TorrentsPage: () => <div>Torrents page</div>}));
jest.mock('./Settings', () => ({SettingsPage: () => <div>Settings page</div>}));
jest.mock('./Status', () => ({StatusPage: () => <div>Status page</div>}));
jest.mock('./ControllerPage', () => ({ControllerPage: () => <div>Controller page</div>}));
jest.mock('./Sync', () => ({SyncPage: () => <div>Sync page</div>}));

const renderAt = (route) => render(<Routes>
    <Route path='/admin/*' element={<AdminRoute/>}/>
    <Route path='/extension' element={<div>Extension page</div>}/>
</Routes>, {route});

describe('AdminRoute', () => {
    test('has a Torrents tab, and no Extension tab (it is in the navigation bar)', () => {
        renderAt('/admin');
        // (The tab bar may render more than once, e.g. for narrow and wide screens.)
        const torrents = screen.getAllByRole('link', {name: 'Torrents'});
        torrents.forEach(link => expect(link).toHaveAttribute('href', '/admin/torrents'));
        expect(screen.queryAllByRole('link', {name: 'Extension'})).toHaveLength(0);
    });

    test('the old Extension address still works', async () => {
        // The browser extension's options page links here.
        renderAt('/admin/extension');
        expect(await screen.findByText('Extension page')).toBeInTheDocument();
        expect(window.location.pathname).toBe('/extension');
    });
});
