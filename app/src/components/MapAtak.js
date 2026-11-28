// The map's ATAK tab: how to use this WROLPi's map in ATAK (Android) and iTAK (iPhone), and what the
// tile service (tiles/, wrolpi-tiles) is doing.
import React, {useCallback, useEffect, useRef, useState} from "react";
import {APIButton, ErrorMessage, humanFileSize, InfoMessage} from "./Common";
import {Group, Header, Panel, Table} from "./ui";
import {QRCodeButton} from "./QRCode";

// How often the status is asked for while the tab is open.
const STATUS_INTERVAL_MS = 5000;

// The map source over plain HTTP: no certificate is needed, so it works on any phone.
export function httpMapSourceUrl(hostname = window.location.hostname) {
    return `http://${hostname}:8088/tiles/wrolpi.xml`;
}

// The map source over HTTPS: the phone must trust this WROLPi's certificate authority.
export function httpsMapSourceUrl(origin = window.location.origin) {
    return `${origin}/tiles/wrolpi.xml`;
}

// Whether this page was opened on the WROLPi itself (or through Docker's localhost): then the map
// source addresses name this computer, and a phone can not open them.
export function isLoopback(hostname = window.location.hostname) {
    return hostname === 'localhost' || hostname === '127.0.0.1' || hostname === '[::1]' || hostname === '::1';
}

// Remove the tiles the tile service keeps; they are drawn again when a phone next asks for them.
export async function clearTileCache() {
    const response = await fetch('/tiles/cache/clear', {method: 'POST'});
    if (!response.ok) {
        throw new Error(`Could not clear the kept tiles: ${response.status}`);
    }
    return await response.json();
}

// The status of the tile service, and a function which asks for it now.  The status is null while
// the first request is pending, undefined when the service did not answer.
//
// Only the newest request may write the status: a slow answer which settles after a newer poll (or
// after the refresh which follows clearing the kept tiles) would put an older status back.
export function useTileStatus(interval = STATUS_INTERVAL_MS) {
    const [status, setStatus] = useState(null);
    // Each request's number; a request writes only while it is the newest.  Unmounting makes every
    // request in flight old.
    const generation = useRef(0);

    const fetchStatus = useCallback(async () => {
        const mine = ++generation.current;
        let data;
        try {
            const response = await fetch('/tiles/status');
            data = response.ok ? await response.json() : undefined;
        } catch (e) {
            data = undefined;
        }
        if (mine === generation.current) setStatus(data);
    }, []);

    useEffect(() => {
        // The counter itself (not a DOM node): on unmount every request in flight becomes old.
        const requests = generation;
        fetchStatus();
        const timer = setInterval(fetchStatus, interval);
        return () => {
            requests.current++;
            clearInterval(timer);
        };
    }, [interval, fetchStatus]);

    return [status, fetchStatus];
}

function MapSourceRow({label, name, url, note}) {
    return <Table.Row>
        <Table.Cell>
            <b>{label}</b>
            <div style={{fontSize: '0.8125rem', color: 'var(--muted)'}}>{note} Called <b>{name}</b> in the app.</div>
        </Table.Cell>
        <Table.Cell style={{wordBreak: 'break-all'}}><a href={url}>{url}</a></Table.Cell>
        <Table.Cell>
            <Group gap='xs' wrap='nowrap'>
                <APIButton icon='copy' aria-label={`Copy ${label} map source address`}
                           onClick={() => navigator.clipboard.writeText(url)}/>
                <QRCodeButton value={url} color='violet' label={`Show ${label} map source QR code`}
                              header={`Scan with the phone to download the ${label} map source`}>
                    <p style={{wordBreak: 'break-all'}}>{url}</p>
                </QRCodeButton>
            </Group>
        </Table.Cell>
    </Table.Row>;
}

function HowTo() {
    return <Panel>
        <Header as='h3'>Use this map in ATAK or iTAK</Header>
        <p>
            ATAK (Android) and iTAK (iPhone) can draw this WROLPi's map while the phone is on this
            WROLPi's network, and download an area of it to use when it is not.
        </p>
        {isLoopback() && <InfoMessage>
            This page was opened on this computer ({window.location.hostname}), so these addresses only
            work here. On the phone, open this page (or these addresses) with this WROLPi's address on
            your network or its hotspot instead.
        </InfoMessage>}
        <Table>
            <Table.Body>
                <MapSourceRow label='HTTP' name='WROLPi Map' url={httpMapSourceUrl()}
                              note='Works on any phone, nothing to install.'/>
                <MapSourceRow label='HTTPS' name='WROLPi Map (HTTPS)' url={httpsMapSourceUrl()}
                              note="Only once the phone trusts this WROLPi's certificate."/>
            </Table.Body>
        </Table>
        <ol>
            <li>On the phone, open a map source address above in its browser (or scan its QR code);
                it downloads a small file.
            </li>
            <li>Open that file with ATAK or iTAK (or import it with the app's import tool).</li>
            <li>Choose <b>WROLPi Map</b> (or <b>WROLPi Map (HTTPS)</b>) in the app's list of maps.</li>
            <li>To use the map away from this WROLPi, download an area of it with the app's map
                download tool while still connected.
            </li>
        </ol>
        <p>
            For HTTPS, the phone must first install and trust{' '}
            <a href='/ca.crt'>this WROLPi's certificate</a>. On an iPhone, after installing it, turn
            it on in Settings, General, About, Certificate Trust Settings.
        </p>
        <p style={{color: 'var(--muted)'}}>
            The map is of the map files on the Manage tab. Map data &copy; OpenStreetMap contributors.
        </p>
    </Panel>;
}

function secondsAgo(timestamp) {
    const seconds = Math.max(0, Math.round(Date.now() / 1000 - timestamp));
    if (seconds < 60) return `${seconds}s ago`;
    if (seconds < 3600) return `${Math.round(seconds / 60)}m ago`;
    return `${Math.round(seconds / 3600)}h ago`;
}

function TileServiceStatus({status, refresh}) {
    if (status === null) {
        return <Panel><Header as='h3'>Tile service</Header><p>Loading...</p></Panel>;
    }
    if (status === undefined) {
        return <Panel>
            <Header as='h3'>Tile service</Header>
            <ErrorMessage>The tile service is not running. Start <b>wrolpi-tiles</b> on the
                Controller page.</ErrorMessage>
        </Panel>;
    }

    const basemaps = status.maps.length;
    const cache = status.cache;
    return <Panel>
        <Header as='h3'>Tile service</Header>
        {!status.renderer && <ErrorMessage>The tile service cannot draw tiles: its renderer (mapli) is not
            installed.</ErrorMessage>}
        {basemaps === 0 && <InfoMessage>There are no map files; download some on the Manage tab.</InfoMessage>}
        <Table>
            <Table.Body>
                <Table.Row>
                    <Table.Cell>Map files</Table.Cell>
                    <Table.Cell>{basemaps}</Table.Cell>
                </Table.Row>
                <Table.Row>
                    <Table.Cell>Tiles sent</Table.Cell>
                    <Table.Cell>{status.tiles_per_second} per second (last minute)</Table.Cell>
                </Table.Row>
                <Table.Row>
                    <Table.Cell>Waiting to be drawn</Table.Cell>
                    <Table.Cell>{status.queued_blocks + status.drawing_blocks} blocks of 16 tiles</Table.Cell>
                </Table.Row>
                <Table.Row>
                    <Table.Cell>Kept tiles</Table.Cell>
                    <Table.Cell>
                        {cache.enabled
                            ? <Group gap='sm'>
                                <span>{humanFileSize(cache.bytes)} of {humanFileSize(cache.max_bytes)}</span>
                                <APIButton
                                    size='xs'
                                    role='danger'
                                    icon='trash'
                                    disabled={!cache.bytes}
                                    confirmHeader='Clear kept tiles?'
                                    confirmContent={'The tiles this WROLPi keeps are removed, and drawn again when a ' +
                                        'phone next asks for them. Maps already downloaded to phones are not ' +
                                        'changed: a phone keeps its own copy.'}
                                    confirmButton='Clear'
                                    onClick={async () => {
                                        await clearTileCache();
                                        await refresh();
                                    }}
                                >Clear</APIButton>
                            </Group>
                            : 'Not kept'}
                    </Table.Cell>
                </Table.Row>
            </Table.Body>
        </Table>
        <Header as='h4'>Phones (last day)</Header>
        {status.clients.length === 0
            ? <p>No phone has asked for tiles.</p>
            : <Table>
                <Table.Header>
                    <Table.Row>
                        <Table.HeaderCell>Address</Table.HeaderCell>
                        <Table.HeaderCell>Tiles</Table.HeaderCell>
                        <Table.HeaderCell>Last tile</Table.HeaderCell>
                    </Table.Row>
                </Table.Header>
                <Table.Body>
                    {status.clients.map(client => <Table.Row key={client.client}>
                        <Table.Cell>{client.client}</Table.Cell>
                        <Table.Cell>{client.tiles}</Table.Cell>
                        <Table.Cell>{secondsAgo(client.last_seen)}</Table.Cell>
                    </Table.Row>)}
                </Table.Body>
            </Table>}
    </Panel>;
}

export function MapAtak() {
    const [status, refresh] = useTileStatus();
    return <>
        <HowTo/>
        <TileServiceStatus status={status} refresh={refresh}/>
    </>;
}
