import React from 'react';
import {Link, useLocation} from "react-router";
import {Button, Checkbox, Confirm, Group, Header, Message, Panel, Select, Status, TextInput, toast} from "../ui";
import {
    deleteVpnConfig,
    getVpnSettings,
    getVpnStatus,
    saveVpnAuth,
    updateVpnSettings,
    uploadVpnConfig,
} from "../../api/controller";

// The tunnel reports one of these states; torrents only reach the Internet while connected.
export const vpnStates = {
    connected: {label: 'Connected', kind: 'complete'},
    connecting: {label: 'Connecting', kind: 'active'},
    waiting: {label: 'Waiting', kind: 'pending'},
    disabled: {label: 'Off', kind: 'pending'},
    wrol_mode: {label: 'Off (WROL Mode)', kind: 'pending'},
    stopped: {label: 'Not running', kind: 'pending'},
    error: {label: 'Error', kind: 'failed'},
};

const kindLabels = {wireguard: 'WireGuard', openvpn: 'OpenVPN'};

const portForwardingOptions = [
    {value: 'none', label: 'None (download only; seed to peers who accept connections)'},
    {value: 'fixed', label: 'A port my VPN provider forwards to me'},
    {value: 'natpmp', label: 'Ask the VPN for a port (NAT-PMP, e.g. Proton P2P servers)'},
];

const STATUS_INTERVAL_MS = 10000;
// Links to the VPN settings (e.g. from the Torrents page) land on this section of the Control page.
export const VPN_SETTINGS_PATH = '/admin/controller#vpn';

// Says the VPN's state could not be loaded, rather than nothing (which reads as all is well).
export function VpnStateUnknown() {
    return <Message kind='warning' title='The VPN state is unknown'>
        It could not be loaded. Torrents only use the VPN, and stay stopped until it connects.{' '}
        <Link to={VPN_SETTINGS_PATH}>VPN settings</Link>
    </Message>;
}

export function VpnSection() {
    const [settings, setSettings] = React.useState(null);
    const [settingsError, setSettingsError] = React.useState(null);
    const [status, setStatus] = React.useState(null);
    const [form, setForm] = React.useState({port_forwarding: 'none', forwarded_port: ''});
    const [login, setLogin] = React.useState({username: '', password: ''});
    const [saving, setSaving] = React.useState(false);
    const [deleteOpen, setDeleteOpen] = React.useState(false);
    // A config chosen to replace the saved one, until the replacement is confirmed.
    const [replacement, setReplacement] = React.useState(null);
    const [turnOffOpen, setTurnOffOpen] = React.useState(false);
    // Only the newest status request may be shown; an older one can answer last.
    const statusGeneration = React.useRef(0);
    const fileInput = React.useRef(null);
    const sectionRef = React.useRef(null);
    const {hash} = useLocation();

    const applySettings = (newSettings) => {
        setSettings(newSettings);
        setForm({
            port_forwarding: newSettings.port_forwarding || 'none',
            forwarded_port: newSettings.forwarded_port ? String(newSettings.forwarded_port) : '',
        });
    };

    React.useEffect(() => {
        getVpnSettings()
            .then(newSettings => {
                setSettingsError(null);
                applySettings(newSettings);
            })
            .catch(e => {
                console.error('Failed to fetch VPN settings', e);
                setSettingsError(e.message || String(e));
            });
    }, []);

    const fetchStatus = React.useCallback(async () => {
        const generation = ++statusGeneration.current;
        try {
            const newStatus = await getVpnStatus();
            if (generation === statusGeneration.current) {
                setStatus(newStatus);
            }
        } catch (e) {
            console.error('Failed to fetch VPN status', e);
        }
    }, []);

    // Linked to as /admin/controller#vpn.  Scrolled to again once the settings arrive, as the sections above load and
    // move this one down.
    React.useEffect(() => {
        if (hash === '#vpn' && sectionRef.current && sectionRef.current.scrollIntoView) {
            sectionRef.current.scrollIntoView({block: 'start'});
        }
    }, [hash, settings]);

    React.useEffect(() => {
        fetchStatus();
        const interval = setInterval(fetchStatus, STATUS_INTERVAL_MS);
        return () => {
            // Nothing answering after this is shown.
            statusGeneration.current++;
            clearInterval(interval);
        };
    }, [fetchStatus]);

    // Returns whether the change was saved.
    const run = async (action, successTitle) => {
        setSaving(true);
        try {
            applySettings(await action());
            if (successTitle) {
                toast({type: 'success', title: successTitle, time: 3000});
            }
        } catch (e) {
            toast({type: 'error', title: 'VPN', description: e.message, time: 6000});
            return false;
        } finally {
            setSaving(false);
        }
        await fetchStatus();
        return true;
    };

    const handleFile = async (event) => {
        const file = event.target.files && event.target.files[0];
        event.target.value = '';
        if (!file) {
            return;
        }
        const content = await file.text();
        if (settings && settings.kind) {
            // Replacing the key the torrents depend on is confirmed first.
            setReplacement({name: file.name, content});
            return;
        }
        await run(() => uploadVpnConfig(file.name, content), 'VPN config saved');
    };

    const handleReplace = () => {
        const {name, content} = replacement;
        setReplacement(null);
        return run(() => uploadVpnConfig(name, content), 'VPN config saved');
    };

    const handleSave = () => run(() => updateVpnSettings({
        port_forwarding: form.port_forwarding,
        forwarded_port: form.port_forwarding === 'fixed' && form.forwarded_port
            ? parseInt(form.forwarded_port, 10) : null,
    }), 'VPN settings saved');

    const handleEnabled = (enabled) => {
        if (!enabled) {
            // Turning off stops torrents; confirmed first.  Turning on is one click.
            setTurnOffOpen(true);
            return;
        }
        return run(() => updateVpnSettings({enabled}));
    };

    const handleTurnOff = () => {
        setTurnOffOpen(false);
        return run(() => updateVpnSettings({enabled: false}));
    };

    const handleLogin = async () => {
        if (await run(() => saveVpnAuth(login.username, login.password), 'VPN login saved')) {
            setLogin({username: '', password: ''});
        }
    };

    const handleDelete = () => {
        setDeleteOpen(false);
        return run(deleteVpnConfig, 'VPN config removed');
    };

    const state = vpnStates[status && status.state] || vpnStates.stopped;
    const hasConfig = settings && settings.kind;
    // Nothing is saved until the saved settings are known (the form's placeholder would overwrite them).
    const loaded = settings !== null;

    return <div id='vpn' ref={sectionRef}><Panel>
        <Header as='h3' icon='lock'>VPN</Header>
        <p style={{marginTop: 0}}>
            Torrents only use this VPN, so peers never see this WROLPi's own address. When the VPN is down,
            torrents stop; they never fall back to this WROLPi's own Internet connection.
        </p>

        {status && <p data-testid='vpn-status'>
            <Status kind={state.kind}>{state.label}</Status>
            {status.public_ip && <> · Peers see <b>{status.public_ip}</b></>}
            {status.forwarded_port && <> · Port <b>{status.forwarded_port}</b></>}
        </p>}
        {status && status.error && <Message kind='warning'>{status.error}</Message>}
        {status && (status.warnings || []).map(warning => <Message key={warning} kind='warning'>{warning}</Message>)}
        {settingsError && <Message kind='error' title='Could not load the VPN settings'>{settingsError}</Message>}

        <p>
            {hasConfig
                ? <>Config: <b>{kindLabels[settings.kind]}</b> to {settings.servers.join(', ')}</>
                : 'Upload the WireGuard (.conf) or OpenVPN (.ovpn) file from your VPN provider.'}
        </p>
        <input ref={fileInput} type='file' accept='.conf,.ovpn' style={{display: 'none'}}
               data-testid='vpn-config-file' onChange={handleFile}/>
        <div className='wrolpi-button-row'>
            <Button role='primary' loading={saving} disabled={!loaded}
                    onClick={() => fileInput.current && fileInput.current.click()}>
                {hasConfig ? 'Replace VPN Config' : 'Upload VPN Config'}
            </Button>
            {hasConfig && <Button role='danger' disabled={saving} onClick={() => setDeleteOpen(true)}>Remove</Button>}
        </div>

        {settings && settings.needs_auth && <>
            <p>This OpenVPN config needs your VPN login{settings.has_auth ? ' (saved)' : ''}.</p>
            <Group grow align='flex-start'>
                <TextInput label='VPN Username' value={login.username} disabled={saving}
                           onChange={e => setLogin({...login, username: e.target.value})}/>
                <TextInput label='VPN Password' type='password' value={login.password} disabled={saving}
                           onChange={e => setLogin({...login, password: e.target.value})}/>
            </Group>
            <Button mt='sm' role='save' disabled={saving || !login.username || !login.password}
                    onClick={handleLogin}>Save Login</Button>
        </>}

        <Group grow align='flex-start' mt='md'>
            <Select
                label='Port forwarding'
                data={portForwardingOptions}
                value={form.port_forwarding}
                disabled={saving || !loaded}
                allowDeselect={false}
                onChange={value => value && setForm({...form, port_forwarding: value})}
            />
            {form.port_forwarding === 'fixed' && <TextInput
                label='Forwarded port'
                inputMode='numeric'
                value={form.forwarded_port}
                disabled={saving}
                onChange={e => setForm({...form, forwarded_port: e.target.value.replace(/\D/g, '')})}
            />}
        </Group>
        <Button mt='sm' role='save' loading={saving} disabled={!loaded} onClick={handleSave}>Save</Button>

        <Checkbox
            mt='md'
            label='Turn on the VPN'
            description='Torrents can only reach the Internet while the VPN is connected'
            checked={!!(settings && settings.enabled)}
            disabled={saving || !hasConfig}
            onChange={e => handleEnabled(e.currentTarget.checked)}
        />

        <Confirm
            open={deleteOpen}
            title='Remove VPN Config'
            confirmLabel='Remove'
            destructive
            onCancel={() => setDeleteOpen(false)}
            onConfirm={handleDelete}
        >
            Remove the VPN config and login, and turn the VPN off? Torrents will stop until a new config is uploaded.
        </Confirm>
        <Confirm
            open={!!replacement}
            title='Replace VPN Config'
            confirmLabel='Replace'
            destructive
            onCancel={() => setReplacement(null)}
            onConfirm={handleReplace}
        >
            Replace the VPN config with <b>{replacement && replacement.name}</b>? The current key is deleted and the
            tunnel uses this file.
        </Confirm>
        <Confirm
            open={turnOffOpen}
            title='Turn VPN Off'
            confirmLabel='Turn Off'
            destructive
            onCancel={() => setTurnOffOpen(false)}
            onConfirm={handleTurnOff}
        >
            Turn the VPN off? Torrents stop until it is turned back on.
        </Confirm>
    </Panel></div>;
}

export default VpnSection;
