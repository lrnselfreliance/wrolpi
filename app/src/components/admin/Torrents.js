import React from 'react';
import {Link} from "react-router";
import {
    getTorrents,
    pauseTorrent,
    removeTorrent,
    resumeTorrent,
    setTorrentShareLimits,
    setTorrentSpeedLimits,
    torrentFileUrl,
} from "../../api";
import {humanBandwidth, humanFileSize, useLocalStorage, useTitle} from "../Common";
import {
    Button,
    Checkbox,
    Group,
    Header,
    IconButton,
    Loader,
    Message,
    Modal,
    NumberInput,
    Panel,
    Progress,
    Status,
    Table,
    toast,
} from "../ui";
import {VPN_SETTINGS_PATH, vpnStates} from "./VpnSection";

const REFRESH_MS = 5000;

// qBittorrent's states, as a person would say them.
export const torrentStates = {
    downloading: 'Downloading', forcedDL: 'Downloading', metaDL: 'Getting metadata', forcedMetaDL: 'Getting metadata',
    stalledDL: 'Waiting for peers', queuedDL: 'Queued', checkingDL: 'Checking', allocating: 'Allocating',
    uploading: 'Seeding', forcedUP: 'Seeding', stalledUP: 'Seeding', queuedUP: 'Queued', checkingUP: 'Checking',
    stoppedDL: 'Paused', stoppedUP: 'Paused', checkingResumeData: 'Checking', moving: 'Moving',
    error: 'Error', missingFiles: 'Files missing',
};

function connectionText(status) {
    if (status === 'connected') {
        return 'Peers can connect to this WROLPi';
    }
    if (status === 'firewalled') {
        return 'Firewalled (no peer has connected in; port forwarding may be off)';
    }
    return null;
}

function SpeedLimitsModal({limits, open, onClose, onSaved}) {
    const [upload, setUpload] = React.useState(limits.upload || 0);
    const [download, setDownload] = React.useState(limits.download || 0);
    const [saving, setSaving] = React.useState(false);

    React.useEffect(() => {
        setUpload(limits.upload || 0);
        setDownload(limits.download || 0);
    }, [limits.upload, limits.download, open]);

    const save = async () => {
        setSaving(true);
        try {
            await setTorrentSpeedLimits(upload || 0, download || 0);
            onSaved();
            onClose();
        } catch (e) {
            toast({type: 'error', title: 'Speed limits', description: e.message, time: 5000});
        } finally {
            setSaving(false);
        }
    };

    return <Modal size='small' open={open} onClose={onClose} closeIcon>
        <Modal.Header>Torrent Speed Limits</Modal.Header>
        <Modal.Content>
            <p>The total for all torrents, in KiB/s. 0 is unlimited. Limit uploads to keep this network usable while
                seeding.</p>
            <Group grow>
                <NumberInput label='Upload (KiB/s)' min={0} value={upload} onChange={v => setUpload(Number(v) || 0)}/>
                <NumberInput label='Download (KiB/s)' min={0} value={download}
                             onChange={v => setDownload(Number(v) || 0)}/>
            </Group>
        </Modal.Content>
        <Modal.Actions>
            <Button role='cancel' onClick={onClose}>Cancel</Button>
            <Button role='save' loading={saving} onClick={save}>Save</Button>
        </Modal.Actions>
    </Modal>;
}

// Seeding time is saved in minutes, and edited in hours (to 2 decimals, so every whole minute comes back the same).
const minutesToHours = (minutes) => minutes == null ? '' : Math.round(minutes / 60 * 100) / 100;

function ShareLimitsModal({torrent, onClose, onSaved}) {
    const [ratio, setRatio] = React.useState(torrent.seed_ratio_limit ?? '');
    const savedHours = minutesToHours(torrent.seed_time_limit);
    const [hours, setHours] = React.useState(savedHours);
    const [saving, setSaving] = React.useState(false);

    const save = async () => {
        setSaving(true);
        try {
            let minutes = hours === '' ? null : Math.round(Number(hours) * 60);
            if (hours === savedHours) {
                // Unchanged: what was saved, exactly.
                minutes = torrent.seed_time_limit ?? null;
            }
            await setTorrentShareLimits(torrent.hash, ratio === '' ? null : Number(ratio), minutes);
            onSaved();
            onClose();
        } catch (e) {
            toast({type: 'error', title: 'Seeding limits', description: e.message, time: 5000});
        } finally {
            setSaving(false);
        }
    };

    return <Modal size='small' open onClose={onClose} closeIcon>
        <Modal.Header>Stop Seeding {torrent.name}</Modal.Header>
        <Modal.Content>
            <p>Stop seeding once either is reached. Leave empty to seed forever.</p>
            <Group grow>
                <NumberInput label='At ratio (uploaded ÷ size)' min={0} step={0.1} decimalScale={2} value={ratio}
                             onChange={setRatio}/>
                <NumberInput label='After hours seeding' min={0} decimalScale={2} value={hours} onChange={setHours}/>
            </Group>
        </Modal.Content>
        <Modal.Actions>
            <Button role='cancel' onClick={onClose}>Cancel</Button>
            <Button role='save' loading={saving} onClick={save}>Save</Button>
        </Modal.Actions>
    </Modal>;
}

function RemoveModal({torrent, onClose, onRemoved}) {
    const [deleteFiles, setDeleteFiles] = React.useState(false);
    const [removing, setRemoving] = React.useState(false);

    const remove = async () => {
        setRemoving(true);
        try {
            await removeTorrent(torrent.hash, deleteFiles);
            onRemoved();
            onClose();
        } catch (e) {
            toast({type: 'error', title: 'Remove torrent', description: e.message, time: 5000});
        } finally {
            setRemoving(false);
        }
    };

    return <Modal size='small' open onClose={onClose} closeIcon>
        <Modal.Header>Remove {torrent.name}</Modal.Header>
        <Modal.Content>
            <p>Stop downloading and seeding this torrent. Its files stay in the library unless you choose otherwise.</p>
            <Checkbox label='Also delete its files' checked={deleteFiles}
                      onChange={e => setDeleteFiles(e.currentTarget.checked)}/>
        </Modal.Content>
        <Modal.Actions>
            <Button role='cancel' onClick={onClose}>Cancel</Button>
            <Button role='danger' loading={removing} onClick={remove}>
                {deleteFiles ? 'Remove and Delete Files' : 'Remove'}
            </Button>
        </Modal.Actions>
    </Modal>;
}

function TorrentRow({torrent, navColor, onChange}) {
    const [modal, setModal] = React.useState(null);
    const [busy, setBusy] = React.useState(false);

    const togglePaused = async () => {
        setBusy(true);
        try {
            await (torrent.paused ? resumeTorrent(torrent.hash) : pauseTorrent(torrent.hash));
            onChange();
        } catch (e) {
            toast({type: 'error', title: torrent.paused ? 'Resume torrent' : 'Pause torrent', description: e.message,
                time: 5000});
        } finally {
            setBusy(false);
        }
    };

    const copyMagnet = async () => {
        try {
            await navigator.clipboard.writeText(torrent.magnet);
            toast({type: 'success', title: 'Magnet link copied', time: 2000});
        } catch (e) {
            toast({type: 'error', title: 'Could not copy the magnet link', description: torrent.magnet, time: 8000});
        }
    };

    const downloading = torrent.progress < 1;
    const speed = downloading ? torrent.download_speed : torrent.upload_speed;
    const speedText = speed ? ` ${downloading ? '▼' : '▲'} ${humanBandwidth(speed)}` : '';

    return <Table.Row>
        <Table.Cell className='column-ellipsis'>
            {torrent.name}
            <div style={{opacity: 0.7, fontSize: '0.85em'}}>{torrent.save_path}</div>
        </Table.Cell>
        <Table.Cell>{humanFileSize(torrent.size)}</Table.Cell>
        <Table.Cell style={{minWidth: '8em'}}>
            <Progress percent={Math.round((torrent.progress || 0) * 1000) / 10} color={navColor}
                      label={`${Math.floor((torrent.progress || 0) * 100)}%${downloading && torrent.eta ? ` · ${torrent.eta}` : ''}`}/>
        </Table.Cell>
        <Table.Cell>{(torrent.ratio || 0).toFixed(2)}</Table.Cell>
        <Table.Cell>{torrent.seeds ?? 0} / {torrent.peers ?? 0}</Table.Cell>
        <Table.Cell>{torrentStates[torrent.state] || torrent.state}{speedText}</Table.Cell>
        <Table.Cell>
            {/* Two rows of actions keep the table from scrolling sideways on narrower screens. */}
            <Group gap={4} wrap='wrap' style={{width: '8.5em'}}>
                <IconButton icon={torrent.paused ? 'play' : 'pause'} label={torrent.paused ? 'Resume' : 'Pause'}
                            disabled={busy || !torrent.managed} onClick={togglePaused}/>
                <IconButton icon='magnet' label='Copy magnet link' disabled={!torrent.magnet} onClick={copyMagnet}/>
                <IconButton icon='download' label='Download .torrent file' disabled={!torrent.managed}
                            component='a' href={torrentFileUrl(torrent.hash)}/>
                <IconButton icon='clock' label='Seeding limits' disabled={!torrent.managed}
                            onClick={() => setModal('limits')}/>
                <IconButton icon='trash' label='Remove' color='danger' disabled={!torrent.managed}
                            onClick={() => setModal('remove')}/>
            </Group>
            {modal === 'limits' && <ShareLimitsModal torrent={torrent} onClose={() => setModal(null)} onSaved={onChange}/>}
            {modal === 'remove' && <RemoveModal torrent={torrent} onClose={() => setModal(null)} onRemoved={onChange}/>}
        </Table.Cell>
    </Table.Row>;
}

export function TorrentsPage() {
    useTitle('Torrents');
    const [status, setStatus] = React.useState(null);
    const [error, setError] = React.useState(null);
    const [limitsOpen, setLimitsOpen] = React.useState(false);
    const [navColor] = useLocalStorage('nav_color', 'violet');
    // Only the newest request may be shown; an older one can answer last.
    const generation = React.useRef(0);

    const fetchTorrents = React.useCallback(async () => {
        const current = ++generation.current;
        try {
            const newStatus = await getTorrents();
            if (current === generation.current) {
                setStatus(newStatus);
                setError(null);
            }
        } catch (e) {
            if (current === generation.current) {
                setError(e.message);
            }
        }
    }, []);

    React.useEffect(() => {
        fetchTorrents();
        const interval = setInterval(fetchTorrents, REFRESH_MS);
        return () => {
            generation.current++;
            clearInterval(interval);
        };
    }, [fetchTorrents]);

    if (!status) {
        return <Panel>
            <Header as='h3' icon='share'>Torrents</Header>
            {error ? <Message kind='error'>{error}</Message> : <Loader/>}
        </Panel>;
    }

    // After a failed refresh, the last VPN state is not presented as current.
    const vpn = error ? {} : (status.vpn || {});
    const vpnState = error ? {label: 'Unknown', kind: 'pending'} : (vpnStates[vpn.state] || vpnStates.stopped);
    const vpnConnected = vpn.state === 'connected';
    const limits = status.limits || {};
    const webUiUrl = `https://${window.location.hostname}:8091`;
    const torrents = status.torrents || [];

    return <div className='wrolpi-stack'>
        <Panel>
            <Header as='h3' icon='share'>Torrents</Header>
            <p data-testid='torrents-vpn'>
                VPN: <Status kind={vpnState.kind}>{vpnState.label}</Status>
                {vpn.public_ip && <> · Peers see <b>{vpn.public_ip}</b></>}
                {vpn.forwarded_port && <> · Port <b>{vpn.forwarded_port}</b></>}
                {' · '}<Link to={VPN_SETTINGS_PATH}>VPN settings</Link>
            </p>
            {error && <Message kind='error' title='Could not refresh torrents'>
                {error}. What is shown may be out of date.
            </Message>}
            {!error && vpn.state === 'wrol_mode' && <Message kind='warning'>
                Torrents are stopped: WROL Mode is on. They start again when WROL Mode is turned off.
            </Message>}
            {!error && !vpnConnected && vpn.state !== 'wrol_mode' && <Message kind='warning'>
                Torrents only use the VPN, so they are stopped until it connects.
            </Message>}
            {!status.running && <Message kind='error' title='qBittorrent is not running'>{status.error}</Message>}
            {status.running && <p data-testid='torrents-transfer'>
                {/* qBittorrent's own connection flag is not the VPN: peers reach it only through a connected VPN. */}
                {vpnConnected && connectionText(status.connection_status)}
                {vpnConnected && connectionText(status.connection_status) && ' · '}
                ▲ {humanBandwidth(status.upload_speed || 0)} ▼ {humanBandwidth(status.download_speed || 0)}
                {' · '}Limits: ▲ {limits.upload ? `${limits.upload} KiB/s` : 'unlimited'}
                {' '}▼ {limits.download ? `${limits.download} KiB/s` : 'unlimited'}
            </p>}
            <Group gap='sm'>
                <Button role='cancel' icon='tachometer alternate' onClick={() => setLimitsOpen(true)}>
                    Speed Limits
                </Button>
                <Button role='cancel' icon='external' component='a' href={webUiUrl} target='_blank'
                        rel='noopener noreferrer'>qBittorrent WebUI</Button>
            </Group>
            <SpeedLimitsModal limits={limits} open={limitsOpen} onClose={() => setLimitsOpen(false)}
                              onSaved={fetchTorrents}/>
        </Panel>

        <Panel>
            {!status.running
                ? <p>The torrents cannot be shown while qBittorrent is not running.</p>
                : torrents.length === 0
                ? <p>No torrents yet. Add one from the <Link to='/'>Download menu</Link>.</p>
                : <Table>
                    <Table.Header>
                        <Table.Row>
                            <Table.HeaderCell>Name</Table.HeaderCell>
                            <Table.HeaderCell>Size</Table.HeaderCell>
                            <Table.HeaderCell>Progress</Table.HeaderCell>
                            <Table.HeaderCell>Ratio</Table.HeaderCell>
                            <Table.HeaderCell>Seeds / Peers</Table.HeaderCell>
                            <Table.HeaderCell>State</Table.HeaderCell>
                            <Table.HeaderCell/>
                        </Table.Row>
                    </Table.Header>
                    <Table.Body>
                        {torrents.map(t => <TorrentRow key={t.hash} torrent={t} navColor={navColor}
                                                       onChange={fetchTorrents}/>)}
                    </Table.Body>
                </Table>}
        </Panel>
    </div>;
}

export default TorrentsPage;
