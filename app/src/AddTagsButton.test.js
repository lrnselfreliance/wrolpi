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

import {getRecentTags, getTags} from './api';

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
