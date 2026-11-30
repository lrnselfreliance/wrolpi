import React from 'react';
import {act, screen, waitFor, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import {renderWithProviders as render} from '../test-utils';
import {packDate, REFRESH_MS, SpeciesSection} from './MapSpecies';

jest.mock('../api', () => ({
    ...jest.requireActual('../api'),
    fetchSpeciesSubscriptions: jest.fn(),
    speciesSubscribe: jest.fn(),
    speciesUnsubscribe: jest.fn(),
    deleteSpeciesFiles: jest.fn(),
}));

const api = require('../api');

const CATALOG = [
    {name: 'United States (West)', region: 'us-west', bbox: '-125.0,24.4,-104.0,49.4', size_estimate: 78000000},
    {name: 'Alaska', region: 'us-alaska', bbox: '-180.0,51.0,-129.0,71.5', size_estimate: 5000000},
];

const rowOf = async (name) => (await screen.findByText(name)).closest('tr');

beforeEach(() => {
    jest.clearAllMocks();
    api.fetchSpeciesSubscriptions.mockResolvedValue({
        catalog: CATALOG,
        subscriptions: [{region: 'us-west'}],
        files: [{name: 'inat-us-west-20261123.species.db', region: 'us-west', version: '20261123', size: 77893632}],
    });
    api.speciesSubscribe.mockResolvedValue(undefined);
    api.speciesUnsubscribe.mockResolvedValue(undefined);
    api.deleteSpeciesFiles.mockResolvedValue(undefined);
});

test('packDate', () => {
    expect(packDate('20261123')).toBe('2026-11-23');
    expect(packDate(undefined)).toBe(undefined);
});

test('a downloaded pack shows its size and date; others show an estimate', async () => {
    render(<SpeciesSection/>);

    const west = await rowOf('United States (West)');
    expect(within(west).getByText('2026-11-23')).toBeInTheDocument();
    expect(within(west).getByText('Unsubscribe')).toBeInTheDocument();
    expect(within(west).getByText('Delete')).toBeInTheDocument();
    expect(within(west).queryByText(/^~/)).not.toBeInTheDocument();

    const alaska = await rowOf('Alaska');
    expect(within(alaska).getByText(/^~/)).toBeInTheDocument();
    expect(within(alaska).getByText('Subscribe')).toBeInTheDocument();
    expect(within(alaska).queryByText('Delete')).not.toBeInTheDocument();
});

test('subscribing and unsubscribing refetch the subscriptions', async () => {
    render(<SpeciesSection/>);

    await userEvent.click(within(await rowOf('Alaska')).getByText('Subscribe'));
    await waitFor(() => expect(api.speciesSubscribe).toHaveBeenCalledWith('us-alaska'));
    await waitFor(() => expect(api.fetchSpeciesSubscriptions).toHaveBeenCalledTimes(2));

    await userEvent.click(within(await rowOf('United States (West)')).getByText('Unsubscribe'));
    await waitFor(() => expect(api.speciesUnsubscribe).toHaveBeenCalledWith('us-west'));
    await waitFor(() => expect(api.fetchSpeciesSubscriptions).toHaveBeenCalledTimes(3));
});

test('deleting a pack asks first', async () => {
    render(<SpeciesSection/>);

    await userEvent.click(within(await rowOf('United States (West)')).getByText('Delete'));
    expect(api.deleteSpeciesFiles).not.toHaveBeenCalled();
    expect(await screen.findByText('Delete the species of United States (West)?')).toBeInTheDocument();

    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', {name: 'Delete'}));
    await waitFor(() => expect(api.deleteSpeciesFiles).toHaveBeenCalledWith('us-west'));
});

test('pending: shows a placeholder', () => {
    api.fetchSpeciesSubscriptions.mockReturnValue(new Promise(() => {
    }));
    const {container} = render(<SpeciesSection/>);
    expect(container.querySelector('.wrolpi-placeholder')).toBeInTheDocument();
});

test('a failed fetch is an error, not an empty table', async () => {
    api.fetchSpeciesSubscriptions.mockResolvedValue(undefined);
    render(<SpeciesSection/>);
    expect(await screen.findByText('Could not fetch species subscriptions')).toBeInTheDocument();
});

test('Unsubscribe is a danger button; Subscribe is not', async () => {
    render(<SpeciesSection/>);
    const unsubscribe = within(await rowOf('United States (West)')).getByRole('button', {name: 'Unsubscribe'});
    const subscribe = within(await rowOf('Alaska')).getByRole('button', {name: 'Subscribe'});
    expect(unsubscribe.className).toContain('wrolpi-button-danger');
    // The danger role's red is not replaced by a color.
    expect(unsubscribe.getAttribute('style') || '').not.toContain('violet');
    expect(subscribe.className).not.toContain('wrolpi-button-danger');
});

test('asked again while a subscribed region has no pack yet', async () => {
    jest.useFakeTimers();
    try {
        api.fetchSpeciesSubscriptions.mockResolvedValue({
            catalog: CATALOG, subscriptions: [{region: 'us-alaska'}], files: [],
        });
        render(<SpeciesSection/>);
        await rowOf('Alaska');
        const calls = api.fetchSpeciesSubscriptions.mock.calls.length;
        await act(async () => jest.advanceTimersByTime(REFRESH_MS));
        expect(api.fetchSpeciesSubscriptions.mock.calls.length).toBe(calls + 1);

        // Once the pack is here, it stops.
        api.fetchSpeciesSubscriptions.mockResolvedValue({
            catalog: CATALOG, subscriptions: [{region: 'us-alaska'}],
            files: [{name: 'inat-us-alaska-20261123.species.db', region: 'us-alaska', version: '20261123', size: 1}],
        });
        await act(async () => jest.advanceTimersByTime(REFRESH_MS));
        const settled = api.fetchSpeciesSubscriptions.mock.calls.length;
        await act(async () => jest.advanceTimersByTime(REFRESH_MS * 3));
        expect(api.fetchSpeciesSubscriptions.mock.calls.length).toBe(settled);
    } finally {
        jest.useRealTimers();
    }
});

test('a refused delete still refreshes the table', async () => {
    api.deleteSpeciesFiles.mockRejectedValue(new Error('WROL Mode is enabled'));
    render(<SpeciesSection/>);
    await userEvent.click(within(await rowOf('United States (West)')).getByText('Delete'));
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', {name: 'Delete'}));
    await waitFor(() => expect(api.deleteSpeciesFiles).toHaveBeenCalled());
    await waitFor(() => expect(api.fetchSpeciesSubscriptions).toHaveBeenCalledTimes(2));
});

test('the planet is listed first, before the regions by name', async () => {
    api.fetchSpeciesSubscriptions.mockResolvedValue({
        catalog: [...CATALOG, {name: 'Planet (every region)', region: 'planet', bbox: '-180.0,-90.0,180.0,90.0',
            size_estimate: 993000000}],
        subscriptions: [],
        files: [],
    });
    render(<SpeciesSection/>);

    await screen.findByText('Planet (every region)');
    const names = screen.getAllByRole('row').slice(1).map(row => within(row).getAllByRole('cell')[0].textContent);
    expect(names).toEqual(['Planet (every region)', 'Alaska', 'United States (West)']);
});
