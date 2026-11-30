import React from 'react';
import {Link} from 'react-router';
import {getTorrents, shareTorrent} from '../api';
import {Button, Checkbox, Group, Message, Modal, Stack, Textarea, toast} from './ui';
import {JobProgress, useJob} from './VideoEditMenu';
import {VPN_SETTINGS_PATH, VpnStateUnknown} from './admin/VpnSection';

const lines = (value) => (value || '').split(/\r?\n/).map(i => i.trim()).filter(Boolean);
// qBittorrent names a torrent after the file or directory it is made of (the directories above it are not in it).
const torrentName = (path) => (path || '').replace(/\/+$/, '').split('/').pop();

/**
 * Make a torrent of a file or directory in the library, and seed it.  qBittorrent hashes the files, which takes
 * a while for a large file, so this follows the Job doing it.
 */
export function ShareTorrentModal({path, open, onClose}) {
    const [trackers, setTrackers] = React.useState('');
    const [webSeeds, setWebSeeds] = React.useState('');
    const [rememberTrackers, setRememberTrackers] = React.useState(false);
    const [vpn, setVpn] = React.useState(null);
    const [vpnFailed, setVpnFailed] = React.useState(false);
    const [submitting, setSubmitting] = React.useState(false);
    const [jobId, setJobId] = React.useState(null);
    const [lost, setLost] = React.useState(false);
    const {job, cancel} = useJob(jobId, null, () => setLost(true));

    React.useEffect(() => {
        if (!open) {
            return;
        }
        setJobId(null);
        setLost(false);
        setWebSeeds('');
        setRememberTrackers(false);
        setVpnFailed(false);
        let cancelled = false;
        getTorrents()
            .then(status => {
                if (!cancelled) {
                    setTrackers((status.trackers || []).join('\n'));
                    setVpn(status.vpn || {});
                }
            })
            .catch(e => {
                console.error('Failed to get torrents', e);
                if (!cancelled) {
                    setVpnFailed(true);
                }
            });
        return () => {
            cancelled = true;
        };
    }, [open]);

    const submit = async () => {
        setSubmitting(true);
        try {
            setJobId(await shareTorrent(path, lines(trackers), lines(webSeeds), rememberTrackers));
        } catch (e) {
            toast({type: 'error', title: 'Share as torrent', description: e.message, time: 6000});
        } finally {
            setSubmitting(false);
        }
    };

    const result = job && job.status === 'complete' ? job.result : null;
    const copyMagnet = async () => {
        try {
            await navigator.clipboard.writeText(result.magnet);
            toast({type: 'success', title: 'Magnet link copied', time: 2000});
        } catch (e) {
            toast({type: 'error', title: 'Could not copy the magnet link', description: result.magnet, time: 8000});
        }
    };

    return <Modal open={open} onClose={onClose} closeIcon>
        <Modal.Header>Share as Torrent</Modal.Header>
        <Modal.Content>
            {!jobId ? <Stack gap='md'>
                <p style={{margin: 0}}>
                    Make a torrent named <b>{torrentName(path)}</b> of <code>{path}</code> and seed it, so others can
                    download it from this WROLPi (through the VPN). A large file takes a while to prepare: about an hour for hundreds of gigabytes on a
                    Raspberry Pi.
                </p>
                {vpnFailed && <VpnStateUnknown/>}
                {vpn && vpn.state !== 'connected' && <Message kind='warning'>
                    The VPN is not connected; the torrent will be seeded once it is.{' '}
                    <Link to={VPN_SETTINGS_PATH}>VPN settings</Link>
                </Message>}
                <Textarea label='Trackers' description='One per line. Peers also find each other without them (DHT).'
                          autosize minRows={2} value={trackers} onChange={e => setTrackers(e.target.value)}/>
                <Checkbox label='Use these trackers next time' checked={rememberTrackers}
                          onChange={e => setRememberTrackers(e.currentTarget.checked)}/>
                <Textarea label='Web seeds'
                          description='Optional, one per line: URLs where the same file can also be downloaded (e.g.
                          a copy on a website), so downloads never depend on peers alone.'
                          autosize minRows={2} placeholder='https://example.com/planet.pmtiles' value={webSeeds}
                          onChange={e => setWebSeeds(e.target.value)}/>
            </Stack> : <Stack gap='md'>
                <JobProgress job={job} onCancel={cancel}/>
                {lost && <Message kind='warning'>
                    WROLPi restarted and lost track of this. See the <Link to='/admin/torrents'>Torrents</Link> page.
                </Message>}
                {result && <Message kind='success' title={`Seeding ${result.name}`}>
                    <Group gap='sm'>
                        <Button role='primary' icon='magnet' onClick={copyMagnet}>Copy Magnet Link</Button>
                        <Link to='/admin/torrents'>View torrents</Link>
                    </Group>
                </Message>}
            </Stack>}
        </Modal.Content>
        <Modal.Actions>
            <Button role='cancel' onClick={onClose}>{jobId ? 'Close' : 'Cancel'}</Button>
            {!jobId && <Button role='primary' icon='share' loading={submitting} onClick={submit}>
                Make Torrent
            </Button>}
        </Modal.Actions>
    </Modal>;
}

export default ShareTorrentModal;
