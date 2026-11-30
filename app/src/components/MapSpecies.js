import React, {useEffect, useRef, useState} from "react";
import {deleteSpeciesFiles, fetchSpeciesSubscriptions, speciesSubscribe, speciesUnsubscribe} from "../api";
import {APIButton, ErrorMessage, humanFileSize, InfoMessage} from "./Common";
import {Button, Group, Header, Table} from "./ui";
import {SortableTable} from "./SortableTable";

// The Manage tab's section for the iNaturalist species packs: one per map region, built monthly from
// iNaturalist's research-grade observations.  A subscription downloads a region's pack and keeps it up to date.

// How often (ms) the table is asked again while a subscribed region has no pack yet.
export const REFRESH_MS = 10000;
// The region name of the pack of every region (modules/map/species.py PLANET).
const PLANET = 'planet';

// A pack's version is the date of iNaturalist's export: 20261123 -> 2026-11-23.
export const packDate = (version) => version && version.length === 8
    ? `${version.slice(0, 4)}-${version.slice(4, 6)}-${version.slice(6)}`
    : version;

function SpeciesRow({item, subscribed, file, fetchData}) {
    const {name, region, size_estimate} = item;

    const toggleSubscription = async () => {
        if (subscribed) {
            await speciesUnsubscribe(region);
        } else {
            await speciesSubscribe(region);
        }
        await fetchData();
    };

    // A refused delete throws, so the button shows it failed; the table is refreshed either way.
    const handleDelete = async () => {
        try {
            await deleteSpeciesFiles(region);
        } finally {
            await fetchData();
        }
    };

    return <Table.Row>
        <Table.Cell>{name}</Table.Cell>
        {/* A downloaded pack's size, else the estimate. */}
        <Table.Cell>{file ? humanFileSize(file.size) : `~${humanFileSize(size_estimate)}`}</Table.Cell>
        <Table.Cell>{file ? packDate(file.version) : ''}</Table.Cell>
        <Table.Cell>
            <Group gap='xs' wrap='nowrap'>
                {/* The same button as a map region's subscription. */}
                {/* A `color` would replace the danger role's red, so only Subscribe has one. */}
                <Button
                    size='xs'
                    {...(subscribed ? {role: 'danger'} : {color: 'violet'})}
                    onClick={toggleSubscription}
                >
                    {subscribed ? 'Unsubscribe' : 'Subscribe'}
                </Button>
                {file && <APIButton
                    size='xs'
                    role='danger'
                    confirmContent={`Delete the species of ${name}?`}
                    confirmButton='Delete'
                    onClick={handleDelete}
                >
                    Delete
                </APIButton>}
            </Group>
        </Table.Cell>
    </Table.Row>;
}

export function SpeciesSection() {
    // null = pending, undefined = fetch failed.
    const [data, setData] = useState(null);
    // Only the newest request may write state: a subscribe refetches while the mount request may be in flight.
    const generation = useRef(0);

    const fetchData = async () => {
        const gen = ++generation.current;
        let fetched;
        try {
            fetched = await fetchSpeciesSubscriptions();
        } catch (e) {
            console.error(e);
        }
        if (gen === generation.current) {
            setData(fetched || undefined);
        }
    };

    useEffect(() => {
        fetchData();
    }, []);

    // A subscribed region's pack arrives later (see Downloads): asked again until every one is here.
    const waiting = !!data && (data.subscriptions || []).some(
        (subscription) => !(data.files || []).some((file) => file.region === subscription.region));
    useEffect(() => {
        if (!waiting) return;
        const timer = setInterval(fetchData, REFRESH_MS);
        return () => clearInterval(timer);
    }, [waiting]);

    const headers = [
        // The planet is every region in one download; it sorts ahead of the regions.
        {key: 'name', text: 'Region', sortBy: i => i.region === PLANET ? '' : i.name.toLowerCase()},
        {key: 'size', text: 'Size', sortBy: i => i.size_estimate || 0},
        {key: 'version', text: 'Downloaded', sortBy: null},
        {key: 'actions', text: '', sortBy: null},
    ];

    let body;
    if (data === undefined) {
        body = <ErrorMessage>Could not fetch species subscriptions</ErrorMessage>;
    } else {
        const subscribed = new Set((data?.subscriptions || []).map(i => i.region));
        const files = Object.fromEntries((data?.files || []).map(i => [i.region, i]));
        // A null catalog shows the table's placeholder while it loads.
        body = <SortableTable
            tableHeaders={headers}
            data={data ? data.catalog || [] : null}
            rowFunc={(item) => <SpeciesRow
                key={item.region}
                item={item}
                subscribed={subscribed.has(item.region)}
                file={files[item.region]}
                fetchData={fetchData}
            />}
            rowKey='region'
            defaultSortColumn='name'
        />;
    }

    return <>
        <Header as='h3'>Species</Header>
        {body}
        <InfoMessage storageName='hint_map_species'>
            <p>Subscribe to a region to download where its plants and animals have been seen, and to keep it
                up to date each month. Each species links to its Wikipedia article when you have a Wikipedia Zim.</p>
            <p>Observations: iNaturalist contributors, iNaturalist Research-grade Observations (<a
                href='https://doi.org/10.15468/ab3s5x' rel='noopener noreferrer' target='_blank'>doi:10.15468/ab3s5x</a>),
                CC BY-NC 4.0. Common names: iNaturalist. Articles: Wikidata.</p>
        </InfoMessage>
    </>;
}
