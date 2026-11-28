import React from 'react';
import {act, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {MantineProvider} from '@mantine/core';
import {MemoryRouter} from 'react-router';
import {cssVariablesResolver, mantineTheme} from '../../themes/mantine';
import {VpnSection} from './VpnSection';
import {
    deleteVpnConfig,
    getVpnSettings,
    getVpnStatus,
    saveVpnAuth,
    updateVpnSettings,
    uploadVpnConfig,
} from '../../api/controller';
import {toast} from '../ui';

jest.mock('../../api/controller', () => ({
    getVpnSettings: jest.fn(),
    getVpnStatus: jest.fn(),
    updateVpnSettings: jest.fn(),
    uploadVpnConfig: jest.fn(),
    deleteVpnConfig: jest.fn(),
    saveVpnAuth: jest.fn(),
}));

// Toasts render through Mantine notifications, which the test providers do not include.
jest.mock('../ui', () => ({
    ...jest.requireActual('../ui'),
    toast: jest.fn(),
}));

const noConfig = {
    enabled: false, kind: null, servers: [], needs_auth: false, has_auth: false,
    port_forwarding: 'none', forwarded_port: null, public_ip_url: 'https://api.ipify.org',
};
const wireguard = {...noConfig, kind: 'wireguard', servers: ['vpn.example.com']};
const openvpn = {...noConfig, kind: 'openvpn', servers: ['198.51.100.7'], needs_auth: true};
const stopped = {enabled: false, state: 'stopped', port_forwarding: 'none', warnings: []};

const renderSection = (route = '/admin/controller') => render(
    <MemoryRouter initialEntries={[route]}>
        <MantineProvider theme={mantineTheme} cssVariablesResolver={cssVariablesResolver}>
            <VpnSection/>
        </MantineProvider>
    </MemoryRouter>
);

describe('VpnSection', () => {
    beforeEach(() => {
        jest.clearAllMocks();
        getVpnSettings.mockResolvedValue(noConfig);
        getVpnStatus.mockResolvedValue(stopped);
    });

    test('says torrents stop when the VPN is down', async () => {
        renderSection();
        expect(await screen.findByText(/never fall back/)).toBeInTheDocument();
        expect(await screen.findByText('Upload VPN Config')).toBeInTheDocument();
        // Nothing to turn on until a config is uploaded.
        expect(screen.getByLabelText('Turn on the VPN')).toBeDisabled();
    });

    test('shows the address peers see while connected', async () => {
        getVpnSettings.mockResolvedValue({...wireguard, enabled: true, port_forwarding: 'fixed', forwarded_port: 51413});
        getVpnStatus.mockResolvedValue({
            enabled: true, state: 'connected', public_ip: '203.0.113.99', forwarded_port: 51413, warnings: []});
        renderSection();
        const status = await screen.findByTestId('vpn-status');
        await waitFor(() => expect(status).toHaveTextContent('Connected'));
        expect(status).toHaveTextContent('Peers see 203.0.113.99');
        expect(status).toHaveTextContent('Port 51413');
        expect(screen.getByText(/WireGuard/)).toBeInTheDocument();
        expect(screen.getByLabelText('Turn on the VPN')).toBeChecked();
    });

    test('a link to /admin/controller#vpn lands on this section', async () => {
        const scrolled = [];
        window.HTMLElement.prototype.scrollIntoView = function () {
            scrolled.push(this);
        };
        try {
            renderSection('/admin/controller#vpn');
            await screen.findByText('Upload VPN Config');
            expect(document.getElementById('vpn')).toBeInTheDocument();
            await waitFor(() => expect(scrolled.some(element => element.id === 'vpn')).toBe(true));
        } finally {
            delete window.HTMLElement.prototype.scrollIntoView;
        }
    });

    test('not scrolled to without the link', async () => {
        const scrollIntoView = jest.fn();
        window.HTMLElement.prototype.scrollIntoView = scrollIntoView;
        try {
            renderSection();
            await screen.findByText('Upload VPN Config');
            expect(scrollIntoView).not.toHaveBeenCalled();
        } finally {
            delete window.HTMLElement.prototype.scrollIntoView;
        }
    });

    test('says the VPN is off for WROL Mode', async () => {
        getVpnSettings.mockResolvedValue({...wireguard, enabled: true});
        getVpnStatus.mockResolvedValue({...stopped, enabled: true, state: 'wrol_mode',
            error: 'WROL Mode is on, so the VPN (and torrents) are off'});
        renderSection();
        const status = await screen.findByTestId('vpn-status');
        await waitFor(() => expect(status).toHaveTextContent('Off (WROL Mode)'));
        expect(screen.getByText(/WROL Mode is on/)).toBeInTheDocument();
    });

    test('shows why the tunnel is down', async () => {
        getVpnStatus.mockResolvedValue({...stopped, state: 'error', error: 'wg setconf failed: Invalid key'});
        renderSection();
        expect(await screen.findByText('wg setconf failed: Invalid key')).toBeInTheDocument();
    });

    test('uploads the chosen config file', async () => {
        uploadVpnConfig.mockResolvedValue(wireguard);
        renderSection();
        await screen.findByText('Upload VPN Config');
        const file = new File(['[Interface]\n'], 'proton.conf', {type: 'text/plain'});
        file.text = () => Promise.resolve('[Interface]\n');
        fireEvent.change(screen.getByTestId('vpn-config-file'), {target: {files: [file]}});
        await waitFor(() => expect(uploadVpnConfig).toHaveBeenCalledWith('proton.conf', '[Interface]\n'));
        expect(await screen.findByText('Replace VPN Config')).toBeInTheDocument();
    });

    test('a refused upload is shown to the user', async () => {
        uploadVpnConfig.mockRejectedValue(new Error('The WireGuard config has no PrivateKey'));
        renderSection();
        await screen.findByText('Upload VPN Config');
        const file = new File(['x'], 'bad.conf');
        file.text = () => Promise.resolve('x');
        fireEvent.change(screen.getByTestId('vpn-config-file'), {target: {files: [file]}});
        await waitFor(() => expect(toast).toHaveBeenCalledWith(
            expect.objectContaining({type: 'error', description: 'The WireGuard config has no PrivateKey'})));
    });

    test('an OpenVPN config asks for the login, which is cleared once saved', async () => {
        getVpnSettings.mockResolvedValue(openvpn);
        saveVpnAuth.mockResolvedValue({...openvpn, has_auth: true});
        renderSection();
        const username = await screen.findByLabelText('VPN Username');
        fireEvent.change(username, {target: {value: 'user'}});
        fireEvent.change(screen.getByLabelText('VPN Password'), {target: {value: 'secret'}});
        fireEvent.click(screen.getByText('Save Login'));
        await waitFor(() => expect(saveVpnAuth).toHaveBeenCalledWith('user', 'secret'));
        await waitFor(() => expect(username).toHaveValue(''));
        expect(await screen.findByText(/\(saved\)/)).toBeInTheDocument();
    });

    test('a fixed forwarded port is sent with the settings', async () => {
        getVpnSettings.mockResolvedValue({...wireguard, port_forwarding: 'fixed', forwarded_port: 51413});
        updateVpnSettings.mockResolvedValue({...wireguard, port_forwarding: 'fixed', forwarded_port: 51414});
        renderSection();
        const port = await screen.findByLabelText('Forwarded port');
        expect(port).toHaveValue('51413');
        fireEvent.change(port, {target: {value: '51414'}});
        fireEvent.click(screen.getByText('Save'));
        await waitFor(() => expect(updateVpnSettings).toHaveBeenCalledWith(
            {port_forwarding: 'fixed', forwarded_port: 51414}));
    });

    test('NAT-PMP asks for no port, and shows the one the VPN forwards', async () => {
        getVpnSettings.mockResolvedValue({...wireguard, enabled: true, port_forwarding: 'natpmp'});
        getVpnStatus.mockResolvedValue({
            enabled: true, state: 'connected', public_ip: '203.0.113.99', forwarded_port: 51413, warnings: []});
        updateVpnSettings.mockResolvedValue({...wireguard, enabled: true, port_forwarding: 'natpmp'});
        renderSection();
        const status = await screen.findByTestId('vpn-status');
        await waitFor(() => expect(status).toHaveTextContent('Port 51413'));
        expect(screen.queryByLabelText('Forwarded port')).not.toBeInTheDocument();
        fireEvent.click(screen.getByText('Save'));
        await waitFor(() => expect(updateVpnSettings).toHaveBeenCalledWith(
            {port_forwarding: 'natpmp', forwarded_port: null}));
    });

    test('a VPN which will not forward a port says why', async () => {
        getVpnSettings.mockResolvedValue({...wireguard, enabled: true, port_forwarding: 'natpmp'});
        getVpnStatus.mockResolvedValue({enabled: true, state: 'connected', public_ip: '203.0.113.99',
            forwarded_port: null, warnings: ['The VPN (10.2.0.1) did not answer a port forwarding request.']});
        renderSection();
        expect(await screen.findByText(/did not answer a port forwarding request/)).toBeInTheDocument();
    });

    test('turning the VPN on', async () => {
        getVpnSettings.mockResolvedValue(wireguard);
        updateVpnSettings.mockResolvedValue({...wireguard, enabled: true});
        renderSection();
        const toggle = await screen.findByLabelText('Turn on the VPN');
        await waitFor(() => expect(toggle).toBeEnabled());
        fireEvent.click(toggle);
        await waitFor(() => expect(updateVpnSettings).toHaveBeenCalledWith({enabled: true}));
        await waitFor(() => expect(toggle).toBeChecked());
    });

    test('settings cannot be saved before they load', async () => {
        let resolveSettings;
        getVpnSettings.mockReturnValue(new Promise(resolve => resolveSettings = resolve));
        renderSection();
        // The "none" placeholder must never overwrite a saved mode.
        expect(await screen.findByRole('button', {name: 'Save'})).toBeDisabled();
        expect(screen.getByRole('textbox', {name: 'Port forwarding'})).toBeDisabled();
        resolveSettings({...wireguard, port_forwarding: 'natpmp'});
        await waitFor(() => expect(screen.getByRole('button', {name: 'Save'})).toBeEnabled());
    });

    test('settings which fail to load say so, and cannot be saved', async () => {
        getVpnSettings.mockRejectedValue(new Error('The Controller is not running'));
        renderSection();
        expect(await screen.findByText(/Could not load the VPN settings/)).toBeInTheDocument();
        expect(screen.getByText(/The Controller is not running/)).toBeInTheDocument();
        expect(screen.getByRole('button', {name: 'Save'})).toBeDisabled();
        expect(screen.getByRole('button', {name: 'Upload VPN Config'})).toBeDisabled();
    });

    test('the selected port forwarding mode cannot be deselected', async () => {
        getVpnSettings.mockResolvedValue({...wireguard, port_forwarding: 'fixed', forwarded_port: 51413});
        renderSection();
        await screen.findByLabelText('Forwarded port');
        const scrollIntoView = Element.prototype.scrollIntoView;
        Element.prototype.scrollIntoView = () => null;
        try {
            fireEvent.click(screen.getByRole('textbox', {name: 'Port forwarding'}));
            const options = await screen.findAllByRole('option', {hidden: true});
            fireEvent.click(options.find(o => /forwards to me/.test(o.textContent)));
        } finally {
            Element.prototype.scrollIntoView = scrollIntoView;
        }
        expect(screen.getByLabelText('Forwarded port')).toBeInTheDocument();
    });

    test('replacing the config asks first', async () => {
        getVpnSettings.mockResolvedValue(wireguard);
        uploadVpnConfig.mockResolvedValue(wireguard);
        renderSection();
        await screen.findByText('Replace VPN Config');
        const file = new File(['[Interface]\n'], 'other.conf');
        file.text = () => Promise.resolve('[Interface]\n');
        fireEvent.change(screen.getByTestId('vpn-config-file'), {target: {files: [file]}});
        const dialog = await screen.findByRole('dialog');
        expect(dialog).toHaveTextContent('other.conf');
        expect(uploadVpnConfig).not.toHaveBeenCalled();
        fireEvent.click(within(dialog).getByText('Replace'));
        await waitFor(() => expect(uploadVpnConfig).toHaveBeenCalledWith('other.conf', '[Interface]\n'));
    });

    test('turning the VPN off asks first', async () => {
        getVpnSettings.mockResolvedValue({...wireguard, enabled: true});
        updateVpnSettings.mockResolvedValue(wireguard);
        renderSection();
        const toggle = await screen.findByLabelText('Turn on the VPN');
        await waitFor(() => expect(toggle).toBeChecked());
        fireEvent.click(toggle);
        const dialog = await screen.findByRole('dialog');
        expect(dialog).toHaveTextContent('Torrents stop');
        expect(updateVpnSettings).not.toHaveBeenCalled();
        fireEvent.click(within(dialog).getByText('Turn Off'));
        await waitFor(() => expect(updateVpnSettings).toHaveBeenCalledWith({enabled: false}));
    });

    test('an older status response does not replace a newer one', async () => {
        jest.useFakeTimers();
        try {
            const resolvers = [];
            getVpnStatus.mockImplementation(() => new Promise(resolve => resolvers.push(resolve)));
            renderSection();
            await waitFor(() => expect(resolvers.length).toBe(1));
            jest.advanceTimersByTime(10000);
            await waitFor(() => expect(resolvers.length).toBe(2));
            // The newer poll answers first, then the older one.
            resolvers[1]({...stopped, state: 'connected', public_ip: '203.0.113.99'});
            await waitFor(() => expect(screen.getByTestId('vpn-status')).toHaveTextContent('Connected'));
            await act(async () => {
                resolvers[0]({...stopped, state: 'error'});
            });
            expect(screen.getByTestId('vpn-status')).toHaveTextContent('Connected');
        } finally {
            jest.useRealTimers();
        }
    });

    test('removing the config asks first', async () => {
        getVpnSettings.mockResolvedValue(wireguard);
        deleteVpnConfig.mockResolvedValue(noConfig);
        renderSection();
        fireEvent.click(await screen.findByText('Remove'));
        expect(deleteVpnConfig).not.toHaveBeenCalled();
        // The Confirm modal is portaled; scope the query to the dialog.
        const dialog = await screen.findByRole('dialog');
        expect(dialog).toHaveTextContent('Torrents will stop');
        fireEvent.click(within(dialog).getByText('Remove'));
        await waitFor(() => expect(deleteVpnConfig).toHaveBeenCalled());
    });
});
