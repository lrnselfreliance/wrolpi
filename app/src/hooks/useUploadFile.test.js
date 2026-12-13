import {act, renderHook, waitFor} from '@testing-library/react';
import {uploadRelativePath, useUploadFile} from './customHooks';

// What react-dropzone hands over for a file inside a dropped folder.
const droppedFile = (path, contents = 'hello') => {
    const file = new File([contents], path.split('/').pop(), {type: 'text/markdown'});
    Object.defineProperty(file, 'path', {value: path});
    return file;
};

describe('uploadRelativePath', () => {
    it('is the path under the destination, without the leading "./" or "/"', () => {
        expect(uploadRelativePath(droppedFile('/docs/install/index.md'))).toBe('docs/install/index.md');
        expect(uploadRelativePath(droppedFile('./index.md'))).toBe('index.md');
        expect(uploadRelativePath(droppedFile('index.md'))).toBe('index.md');
    });

    it('falls back to the name of a file that has no path', () => {
        expect(uploadRelativePath(new File(['a'], 'notes.txt'))).toBe('notes.txt');
    });
});

describe('useUploadFile', () => {
    let realXhr;
    let uploaded;

    beforeEach(() => {
        realXhr = global.XMLHttpRequest;
        uploaded = [];
        // Every chunk is the last one: the server answers 201 Created.
        global.XMLHttpRequest = class {
            open() {
            }

            send(formData) {
                uploaded.push(formData.get('filename'));
                this.readyState = 4;
                this.status = 201;
                this.responseText = '{}';
                setTimeout(() => this.onreadystatechange(), 0);
            }
        };
    });

    afterEach(() => {
        global.XMLHttpRequest = realXhr;
    });

    it('tracks files that share a name separately, by their relative paths', async () => {
        const {result} = renderHook(() => useUploadFile());

        act(() => result.current.setFiles([
            droppedFile('/docs/install/index.md'),
            droppedFile('/docs/models/index.md'),
        ]));

        // One entry per file as soon as they are queued, not one for the shared name.
        expect(Object.keys(result.current.progresses)).toEqual(['docs/install/index.md', 'docs/models/index.md']);

        await waitFor(() => expect(result.current.inProgress).toBe(false));
        expect(uploaded).toEqual(['/docs/install/index.md', '/docs/models/index.md']);
        expect(result.current.progresses).toEqual({
            'docs/install/index.md': {percent: 100, status: 'complete', type: 'text/markdown'},
            'docs/models/index.md': {percent: 100, status: 'complete', type: 'text/markdown'},
        });
    });
});
