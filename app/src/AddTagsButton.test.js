import React from 'react';
import userEvent from '@testing-library/user-event';
import {render, screen, waitFor, within} from './test-utils';
import {tagsContextFixture} from './test-fixtures';
import {AddTagsButton, TagsContext} from './Tags';

jest.mock('./api', () => ({
    getTags: jest.fn(),
    getRecentTags: jest.fn(),
    saveTag: jest.fn(),
    deleteTag: jest.fn(),
}));

import {deleteTag, getRecentTags, getTags} from './api';

// CRA resets mock implementations before each test, so they are given here.
beforeEach(() => {
    getTags.mockResolvedValue({overlapping_tag_names: []});
    getRecentTags.mockResolvedValue([]);
});

// The fixture's TagsGroup is plain text; choosing a tag needs something to click.
const TagsGroup = ({tagNames, onClick}) => (tagNames || []).map(name =>
    <button key={name} type='button' onClick={() => onClick(name)}>{name}</button>);

const renderButton = (props) => {
    const tags = [{name: 'one'}, {name: 'two'}, {name: 'three'}];
    return render(<AddTagsButton hideEdit {...props}/>, {
        contexts: [[TagsContext, tagsContextFixture({tags, TagsGroup})]],
    });
};

const openModal = async () => {
    await userEvent.click(screen.getByRole('button'));
    return await screen.findByRole('dialog');
};

describe('AddTagsButton with a limit of one tag', () => {
    it('replaces the applied tag with the one chosen, and closes', async () => {
        const onAdd = jest.fn();
        const onRemove = jest.fn();
        const onChange = jest.fn();
        renderButton({limit: 1, selectedTagNames: ['one'], onAdd, onRemove, onChange});

        const dialog = await openModal();
        await userEvent.click(within(dialog).getByRole('button', {name: 'two'}));

        expect(onAdd).toHaveBeenCalledTimes(1);
        expect(onAdd).toHaveBeenCalledWith('two');
        expect(onChange).toHaveBeenCalledTimes(1);
        expect(onChange).toHaveBeenCalledWith(['two'], null);
        // The replacement is one change, not a removal followed by an addition.
        expect(onRemove).not.toHaveBeenCalled();
        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    });

    it('applies the first tag chosen, and closes', async () => {
        const onChange = jest.fn();
        renderButton({limit: 1, selectedTagNames: [], onChange});

        const dialog = await openModal();
        await userEvent.click(within(dialog).getByRole('button', {name: 'two'}));

        expect(onChange).toHaveBeenCalledWith(['two'], null);
        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    });
});

describe('AddTagsButton without a limit', () => {
    it('adds the chosen tag to those applied, and stays open', async () => {
        const onChange = jest.fn();
        renderButton({selectedTagNames: ['one'], onChange});

        const dialog = await openModal();
        await userEvent.click(within(dialog).getByRole('button', {name: 'two'}));

        expect(onChange).toHaveBeenCalledWith(['one', 'two'], null);
        expect(screen.getByRole('dialog')).toBeInTheDocument();
    });
});

describe('the Edit Tags dialog', () => {
    const tags = [
        {id: 1, name: 'Water', color: '#ffe066', file_group_count: 1, zim_entry_count: 0, channel_count: 0, domain_count: 0},
        {id: 2, name: 'Archived', color: '#1a1a2e', file_group_count: 0, zim_entry_count: 0, channel_count: 0, domain_count: 0},
    ];

    let scroll;
    beforeEach(() => {
        // The dialog renders its table through `Media`, so the desktop breakpoint must match.
        window.matchMedia = jest.fn().mockImplementation(query => ({
            matches: query.includes('1024'), media: query, onchange: null,
            addListener: jest.fn(), removeListener: jest.fn(),
            addEventListener: jest.fn(), removeEventListener: jest.fn(), dispatchEvent: jest.fn(),
        }));
        // Edit scrolls the modal back to the top; jsdom has no Element.scroll.
        scroll = Element.prototype.scroll;
        Element.prototype.scroll = jest.fn();
    });

    afterEach(() => {
        if (scroll) {
            Element.prototype.scroll = scroll;
        } else {
            delete Element.prototype.scroll;
        }
    });

    const openEditTags = async () => {
        render(<AddTagsButton/>, {
            contexts: [[TagsContext, tagsContextFixture({tags})]],
            withMedia: true,
        });
        await userEvent.click(screen.getByRole('button', {name: 'Add tag'}));
        const applied = await screen.findByRole('dialog');
        await userEvent.click(within(applied).getByRole('button', {name: 'Edit'}));
        return await screen.findByRole('dialog', {name: 'Edit Tags'});
    };

    it('names each row\'s edit and delete buttons after its tag', async () => {
        const dialog = await openEditTags();

        // A name which is the same on every row does not say which tag a button acts on.
        for (const {name} of tags) {
            const row = within(dialog).getByText(name).closest('tr');
            expect(within(dialog).getAllByRole('button', {name: `Edit ${name}`})).toHaveLength(1);
            expect(within(dialog).getAllByRole('button', {name: `Delete ${name}`})).toHaveLength(1);
            expect(within(row).getByRole('button', {name: `Edit ${name}`})).toBeInTheDocument();
            expect(within(row).getByRole('button', {name: `Delete ${name}`})).toBeInTheDocument();
            // The tooltip says the same as the accessible name.
            expect(within(row).getByRole('button', {name: `Delete ${name}`})).toHaveAttribute('title', `Delete ${name}`);
        }
    });

    it('loads the tag whose edit button was pressed into the form', async () => {
        const dialog = await openEditTags();

        await userEvent.click(within(dialog).getByRole('button', {name: 'Edit Archived'}));

        expect(within(dialog).getByPlaceholderText('Unique name')).toHaveValue('Archived');
    });

    it('asks for confirmation before deleting the tag whose delete button was pressed', async () => {
        const dialog = await openEditTags();

        await userEvent.click(within(dialog).getByRole('button', {name: 'Delete Water'}));

        expect(await screen.findByText('Are you sure you want to delete: Water?')).toBeInTheDocument();
        expect(deleteTag).not.toHaveBeenCalled();
    });
});
