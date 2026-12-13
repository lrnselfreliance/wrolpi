import React from 'react';
import {screen} from '@testing-library/react';
import {UploadModal, UploadProgressLabel} from './Upload';
import {renderWithProviders} from '../test-utils';

const mockUseUploadFile = {
    setFiles: jest.fn(),
    progresses: {},
    destination: '',
    setDestination: jest.fn(),
    doClear: jest.fn(),
    tagsSelector: null,
    overwrite: false,
    setOverwrite: jest.fn(),
    overallProgress: 0,
    inProgress: false,
};

jest.mock('../hooks/customHooks', () => require('../test-utils').mockModule(
    jest.requireActual('../hooks/customHooks'),
    {useUploadFile: () => mockUseUploadFile},
));

jest.mock('react-dropzone', () => ({
    useDropzone: () => ({getRootProps: () => ({}), getInputProps: () => ({})}),
}));

// The real `useMediaDirectory`, reading the settings the providers supply.
const render = ui => renderWithProviders(ui, {settings: {media_directory: '/media/wrolpi'}});

/*
 * The dashboard and the file browser open the same dialog, and differ only in whether it asks
 * where the files go.  That fork, and the `''` contract underneath it, are what these pin.
 */
describe('one upload dialog, two entry points', () => {
    beforeEach(() => jest.clearAllMocks());

    it('asks for a destination when the caller has none', () => {
        render(<UploadModal open={true} onClose={() => {}}/>);

        expect(screen.getByText('Destination')).toBeInTheDocument();
        // Nowhere to put a file yet, so the target is replaced by the instruction.
        expect(screen.getByText(/must search for a directory/)).toBeInTheDocument();
        expect(screen.queryByText(/drop files here/)).not.toBeInTheDocument();
    });

    it('uploads into the destination it is given, and names it', () => {
        render(<UploadModal open={true} onClose={() => {}} destination='videos'/>);

        expect(screen.getByText('Upload to: /media/wrolpi/videos')).toBeInTheDocument();
        expect(screen.queryByText('Destination')).not.toBeInTheDocument();
        expect(screen.getByText(/drop files here/)).toBeInTheDocument();
        expect(mockUseUploadFile.setDestination).toHaveBeenCalledWith('videos');
    });

    /*
     * '' is the media directory -- where the file browser uploads when no folder is selected,
     * which is the state its Upload button is enabled in.  Every falsy check along this path
     * reads it as "no destination", so each is asserted separately: the fork, the title, and
     * what the hook is told.
     */
    it('treats the media directory as a destination, not a missing one', () => {
        render(<UploadModal open={true} onClose={() => {}} destination=''/>);

        expect(screen.queryByText('Destination')).not.toBeInTheDocument();
        expect(screen.getByText(/drop files here/)).toBeInTheDocument();
        expect(screen.getByText('Upload to: /media/wrolpi')).toBeInTheDocument();
        expect(mockUseUploadFile.setDestination).toHaveBeenCalledWith('');
    });

    /*
     * The clearing effect ran on every render for a `''` destination, and `doClear` sets state,
     * so each run scheduled the render that ran it again -- "Maximum update depth exceeded" on
     * the file browser's default Upload.  A fixed destination is never cleared, so it is never
     * the thing that empties the queue.
     */
    it('does not clear the queue it is about to upload', () => {
        const {rerender} = render(<UploadModal open={true} onClose={() => {}} destination=''/>);
        rerender(<UploadModal open={true} onClose={() => {}} destination=''/>);

        expect(mockUseUploadFile.doClear).not.toHaveBeenCalled();
    });

    // Asking is the case that does clear: the user emptied their own search.
    it('clears the queue when the user clears their search', () => {
        render(<UploadModal open={true} onClose={() => {}}/>);

        expect(mockUseUploadFile.doClear).toHaveBeenCalled();
    });
});

/*
 * A dropped folder holds many files of the same name.  Each is its own bar, told apart by its
 * path under the destination.
 */
describe('upload progress bars', () => {
    afterEach(() => {
        mockUseUploadFile.progresses = {};
    });

    it('shows one bar per file, labelled with its relative path', () => {
        mockUseUploadFile.progresses = {
            'docs/install/index.md': {percent: 100, status: 'complete', type: 'text/markdown'},
            'docs/models/index.md': {percent: 0, status: 'pending', type: 'text/markdown'},
        };
        render(<UploadModal open={true} onClose={() => {}} destination='uploads'/>);

        expect(screen.getByTitle('docs/install/index.md')).toHaveTextContent('Complete: docs/install/index.md');
        expect(screen.getByTitle('docs/models/index.md')).toHaveTextContent('Pending: docs/models/index.md');
    });

    /*
     * jsdom does no layout, so what is pinned is the arrangement that produces the truncation:
     * the folders give way (with an ellipsis) long before the name, and the tooltip is whole.
     */
    it('truncates the folders of a long path before the file name', () => {
        const path = 'a/very/long/path/of/many/nested/folders/that/does/not/fit/the/bar/index.md';
        render(<UploadProgressLabel status='Pending:' path={path}/>);

        const folders = screen.getByText('a/very/long/path/of/many/nested/folders/that/does/not/fit/the/bar/');
        const name = screen.getByText('index.md');
        expect(folders).toHaveStyle({textOverflow: 'ellipsis', overflow: 'hidden', whiteSpace: 'nowrap'});
        expect(name).toHaveStyle({textOverflow: 'ellipsis', overflow: 'hidden'});
        // The folders shrink; the name does not, it is only capped at the room there is.
        expect(folders.style.flexShrink).toBe('1');
        expect(name.style.flexShrink).toBe('0');
        expect(name).toHaveStyle({maxWidth: '100%'});
        expect(screen.getByTitle(path)).toBeInTheDocument();
    });

    it('labels a file at the top of the upload with just its name', () => {
        render(<UploadProgressLabel status='Complete:' path='notes.txt'/>);

        expect(screen.getByTitle('notes.txt')).toHaveTextContent('Complete: notes.txt');
    });
});
