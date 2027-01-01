import React from 'react';
import {render, screen} from '../test-utils';
import {Comments, VideoDescription} from './VideoPlayer';

// What the video page shows for each state of useVideoExtras.  The states are null (pending),
// undefined (fetch failed), and an empty value (loaded, nothing to show).  "No comments have been
// downloaded" carries a Refresh button that re-downloads the video, so it must only appear once
// the server has confirmed there are none.

const video = {id: 7, url: 'https://example.com/v'};
const NO_COMMENTS = /No comments have been/;
const NO_DESCRIPTION = /No description available/;

describe('Comments', () => {
    test('pending: shows a placeholder, not "no comments" or an error', () => {
        const {container} = render(<Comments comments={null} video={video}/>);
        expect(container.querySelector('.wrolpi-placeholder')).toBeInTheDocument();
        expect(screen.queryByText(NO_COMMENTS)).not.toBeInTheDocument();
        expect(screen.queryByText(/Could not/)).not.toBeInTheDocument();
        expect(screen.queryByRole('button', {name: 'Refresh'})).not.toBeInTheDocument();
    });

    test('failed: shows an error, not "no comments"', () => {
        render(<Comments comments={undefined} video={video}/>);
        expect(screen.getByText(/Could not fetch the comments/)).toBeInTheDocument();
        expect(screen.queryByText(NO_COMMENTS)).not.toBeInTheDocument();
    });

    test('empty: shows "no comments" with the Refresh button', () => {
        render(<Comments comments={[]} video={video}/>);
        expect(screen.getByText(NO_COMMENTS)).toBeInTheDocument();
        expect(screen.getByRole('button', {name: 'Refresh'})).toBeInTheDocument();
    });

    test('shows all levels of a thread in timestamp order without moving the roots', () => {
        const comment = (id, parent, timestamp, like_count = 0) =>
            ({id, parent, text: `comment-${id}`, author: 'viewer', timestamp, like_count});
        const comments = [
            comment('grandchild', 'child', 30),
            comment('late', 'root-a', 50, 99),
            comment('root-a', 'root', 10, 2),
            comment('great-grandchild', 'grandchild', 40),
            comment('root-b', 'root', 5, 5),
            comment('child', 'root-a', 20),
            comment('early', 'root-a', 25),
            comment('other-child', 'root-b', 15),
        ];
        const original = comments.slice();
        render(<Comments comments={comments} video={video}/>);
        expect(screen.getAllByText(/^comment-/).map(node => node.textContent)).toEqual([
            'comment-root-b', 'comment-other-child', 'comment-root-a', 'comment-child',
            'comment-early', 'comment-grandchild', 'comment-great-grandchild', 'comment-late',
        ]);
        expect(comments).toEqual(original);
    });

    test('shows 80 successive reply levels', () => {
        const comments = Array.from({length: 81}, (_, index) => ({
            id: `id-${index}`, parent: index ? `id-${index - 1}` : 'root',
            text: `reply-${index}`, author: 'viewer', timestamp: index + 1,
        }));
        render(<Comments comments={comments} video={video}/>);
        expect(screen.getAllByText(/^reply-/)).toHaveLength(81);
        expect(screen.getByText('reply-80')).toBeInTheDocument();
    });

    test('keeps imported replies with missing or duplicate IDs and handles reserved keys', () => {
        const comments = [
            {id: '__proto__', parent: 'root', text: 'root-one', author: 'a', timestamp: 1},
            {id: 'root', parent: 'root', text: 'root-two', author: 'a', timestamp: 2},
            {parent: '__proto__', text: 'no-id-one', author: 'a', timestamp: 3},
            {parent: '__proto__', text: 'no-id-two', author: 'a', timestamp: 4},
            {id: 'dup', parent: '__proto__', text: 'duplicate-one', author: 'a', timestamp: 5},
            {id: 'dup', parent: '__proto__', text: 'duplicate-two', author: 'a', timestamp: 6},
            {id: 'grand', parent: 'dup', text: 'once-only', author: 'a', timestamp: 7},
            {id: 'dup', parent: 'dup', text: 'cycle-link', author: 'a', timestamp: 8},
        ];
        render(<Comments comments={comments} video={video}/>);
        for (const comment of comments) {
            expect(screen.getAllByText(comment.text)).toHaveLength(1);
        }
    });

    test('loaded: renders the comments', () => {
        render(<Comments comments={[{id: 'c1', parent: 'root', text: 'first!', author: 'a'}]} video={video}/>);
        expect(screen.getByText('first!')).toBeInTheDocument();
        expect(screen.queryByText(NO_COMMENTS)).not.toBeInTheDocument();
    });
});

describe('VideoDescription', () => {
    test('pending: shows a placeholder, not "no description" or an error', () => {
        const {container} = render(<VideoDescription description={null} setVideoTime={() => null}/>);
        expect(container.querySelector('.wrolpi-placeholder')).toBeInTheDocument();
        expect(screen.queryByText(NO_DESCRIPTION)).not.toBeInTheDocument();
        expect(screen.queryByText(/Could not/)).not.toBeInTheDocument();
    });

    test('failed: shows an error, not "no description"', () => {
        render(<VideoDescription description={undefined} setVideoTime={() => null}/>);
        expect(screen.getByText(/Could not fetch the description/)).toBeInTheDocument();
        expect(screen.queryByText(NO_DESCRIPTION)).not.toBeInTheDocument();
    });

    test('empty: shows "no description"', () => {
        render(<VideoDescription description='' setVideoTime={() => null}/>);
        expect(screen.getByText(NO_DESCRIPTION)).toBeInTheDocument();
    });

    test('loaded: renders the description', () => {
        render(<VideoDescription description='A fine video.' setVideoTime={() => null}/>);
        expect(screen.getByText('A fine video.')).toBeInTheDocument();
        expect(screen.queryByText(NO_DESCRIPTION)).not.toBeInTheDocument();
    });
});
