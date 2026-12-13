import React from 'react';
import {act, render, screen} from '../test-utils';
import {useSearchSuggestions} from './Search';
import {TagsContext} from '../Tags';
import {tagsContextFixture} from '../test-fixtures';
import {
    searchEstimateFiles, searchEstimateMap, searchEstimateOthers, searchEstimateZims, searchSuggestions,
} from '../api';

// The global search dropdown's groups are built from useSuggestions.  A "Channels: No results" row
// may only appear once the suggestion request has come back empty, never before the user has
// typed, and never while the request is pending.

jest.mock('../api', () => ({
    ...jest.requireActual('../api'),
    searchSuggestions: jest.fn(),
    searchEstimateFiles: jest.fn(),
    searchEstimateMap: jest.fn(),
    searchEstimateOthers: jest.fn(),
    searchEstimateZims: jest.fn(),
}));

const DEBOUNCE = 500;
const pending = () => new Promise(() => {
});

let hook;

function Probe() {
    hook = useSearchSuggestions('', [], false);
    return <pre data-testid='results'>{JSON.stringify(hook.suggestionsResults)}</pre>;
}

const results = () => JSON.parse(screen.getByTestId('results').textContent);

const renderProbe = () => render(<Probe/>, {
    contexts: [[TagsContext, tagsContextFixture({fuzzyMatchTagsByName: () => []})]],
});

beforeEach(() => {
    jest.useFakeTimers();
    searchEstimateFiles.mockReturnValue(pending());
    searchEstimateMap.mockReturnValue(pending());
    searchEstimateOthers.mockReturnValue(pending());
    searchEstimateZims.mockReturnValue(pending());
});

afterEach(() => {
    jest.useRealTimers();
    jest.clearAllMocks();
});

test('no Channels group before anything has been searched', () => {
    searchSuggestions.mockReturnValue(pending());
    renderProbe();
    expect(results().channels).toBeUndefined();
});

test('no Channels group while the suggestion request is pending', () => {
    searchSuggestions.mockReturnValue(pending());
    renderProbe();
    act(() => {
        hook.setSearchStr('foo');
    });
    expect(results().channels).toBeUndefined();

    act(() => {
        jest.advanceTimersByTime(DEBOUNCE);
    });
    expect(searchSuggestions).toHaveBeenCalledWith('foo');
    expect(results().channels).toBeUndefined();
    expect(hook.loading).toBe(true);
});

test('a Channels "No results" row once the server said there are none', async () => {
    let resolve;
    searchSuggestions.mockReturnValue(new Promise(res => resolve = res));
    renderProbe();
    act(() => {
        hook.setSearchStr('foo');
    });
    act(() => {
        jest.advanceTimersByTime(DEBOUNCE);
    });
    await act(async () => {
        resolve({channels: [], domains: [], authors: [], subjects: []});
    });
    expect(results().channels.results).toEqual([{title: 'No results'}]);
});

test('Channels rows once the server found some', async () => {
    let resolve;
    searchSuggestions.mockReturnValue(new Promise(res => resolve = res));
    renderProbe();
    act(() => {
        hook.setSearchStr('foo');
    });
    act(() => {
        jest.advanceTimersByTime(DEBOUNCE);
    });
    await act(async () => {
        resolve({channels: [{id: 3, name: 'Food'}], domains: [], authors: [], subjects: []});
    });
    expect(results().channels.results.map(i => i.title)).toEqual(['Food']);
});

test('Repos rows link to each repo, and the Other estimate gets the search', async () => {
    let resolve;
    searchSuggestions.mockReturnValue(new Promise(res => resolve = res));
    renderProbe();
    act(() => {
        hook.setSearchStr('kiwix');
    });
    act(() => {
        jest.advanceTimersByTime(DEBOUNCE);
    });
    await act(async () => {
        resolve({channels: [], domains: [], authors: [], subjects: [], repos: [{id: 4, name: 'kiwix-tools'}]});
    });
    expect(results().repos.results).toEqual([{type: 'repo', title: 'kiwix-tools', id: 4, location: '/repos/4'}]);
    // Repos count toward the Other tab by their name and README, not only by tag.
    expect(searchEstimateOthers).toHaveBeenCalledWith([], 'kiwix');
});

test('coordinates in any system link to the map in decimal degrees', async () => {
    let resolve;
    searchSuggestions.mockReturnValue(new Promise(res => resolve = res));
    renderProbe();
    act(() => {
        hook.setSearchStr('UTM zone 12 N 4,467,811.639 m, E 423,569.319 m');
    });
    act(() => {
        jest.advanceTimersByTime(DEBOUNCE);
    });
    await act(async () => {
        resolve({channels: [], domains: [], authors: [], subjects: [], repos: []});
    });
    expect(results().map.results).toEqual([{
        type: 'map', title: '40.357369,-111.900099', description: 'View on map',
        location: '/map?lat=40.357369&lon=-111.900099&z=18',
    }]);
});

test('no Repos group when none match', async () => {
    let resolve;
    searchSuggestions.mockReturnValue(new Promise(res => resolve = res));
    renderProbe();
    act(() => {
        hook.setSearchStr('foo');
    });
    act(() => {
        jest.advanceTimersByTime(DEBOUNCE);
    });
    await act(async () => {
        resolve({channels: [], domains: [], authors: [], subjects: [], repos: []});
    });
    expect(results().repos).toBeUndefined();
});

function AnyTagProbe() {
    hook = useSearchSuggestions('', [], true);
    return null;
}

test('Any Tag alone counts the tagged files, without a search string', () => {
    render(<AnyTagProbe/>, {
        contexts: [[TagsContext, tagsContextFixture({fuzzyMatchTagsByName: () => []})]],
    });
    act(() => {
        jest.advanceTimersByTime(DEBOUNCE);
    });
    expect(searchEstimateFiles).toHaveBeenCalledTimes(1);
    expect(searchEstimateFiles.mock.calls[0][5]).toBe(true);
    // Zims and the Other tab cannot search by "any tag"; without a search string they have nothing to count.
    expect(searchEstimateZims).not.toHaveBeenCalled();
    expect(searchEstimateOthers).not.toHaveBeenCalled();
    expect(searchSuggestions).not.toHaveBeenCalled();
});
