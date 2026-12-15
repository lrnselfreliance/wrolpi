import React from 'react';
import {fireEvent, screen, waitFor} from '@testing-library/react';
import {
    isMarkdownFile,
    MarkdownPreview,
    PREVIEW_SANDBOX,
    previewCSP,
    previewDocument,
    renderMarkdown,
} from './MarkdownPreview';
import {renderUI} from '../test-utils';

const FILE_URL = '/media/notes/water/storage.md';

/** Render markdown into a detached element so assertions read the DOM, not the HTML string. */
const renderToDOM = (text, fileURL = FILE_URL) => {
    const div = document.createElement('div');
    div.innerHTML = renderMarkdown(text, fileURL);
    return div;
};

// URLs are written back as the browser's URL parser normalizes them (a scheme-relative URL gains a scheme).
const normalized = (url) => new URL(url, window.location.href).href;

/** The document inside the preview frame; jsdom does not render srcdoc, so parse it. */
const frameDocument = () => new DOMParser().parseFromString(
    screen.getByTestId('markdown-frame').getAttribute('srcdoc'), 'text/html');

describe('renderMarkdown', () => {
    test('formats headings, emphasis, lists, code, and tables', () => {
        const div = renderToDOM([
            '# Water',
            '',
            'Rotate *every* barrel.',
            '',
            '- one',
            '- two',
            '',
            '```',
            'boil 1 minute',
            '```',
            '',
            '| a | b |',
            '|---|---|',
            '| 1 | 2 |',
        ].join('\n'));

        expect(div.querySelector('h1').textContent).toBe('Water');
        expect(div.querySelector('em').textContent).toBe('every');
        expect(div.querySelectorAll('ul li')).toHaveLength(2);
        expect(div.querySelector('pre code').textContent).toBe('boil 1 minute\n');
        expect(div.querySelectorAll('table td')).toHaveLength(2);
    });

    test('scripts and event handlers in raw HTML are removed', () => {
        const div = renderToDOM('<script>alert(1)</script>\n\n<img src=x.png onerror="alert(2)">'
            + '\n\n<a href="javascript:alert(3)">x</a>');

        expect(div.querySelector('script')).toBeNull();
        expect(div.textContent).not.toContain('alert(1)');
        const img = div.querySelector('img');
        expect(img.hasAttribute('onerror')).toBe(false);
        expect(img.getAttribute('src')).toBe('/media/notes/water/x.png');
        expect(div.querySelector('a').hasAttribute('href')).toBe(false);
    });

    test('an exported figure shows its relative image and caption', () => {
        // The way GitBook and similar exports embed screenshots.
        const div = renderToDOM('<figure><img src="docs.assets/pump-1a2b.png" alt="pump" width="563">'
            + '<figcaption><p>A hand pump.</p></figcaption></figure>');

        const img = div.querySelector('figure img');
        expect(img.getAttribute('src')).toBe('/media/notes/water/docs.assets/pump-1a2b.png');
        expect(img.getAttribute('width')).toBe('563');
        expect(div.querySelector('figcaption').textContent).toBe('A hand pump.');
    });

    test('raw HTML tables, details, and inline formatting are rendered', () => {
        const div = renderToDOM('<table><tr><td colspan="2"><strong>Qwen</strong></td></tr></table>\n\n'
            + '<details><summary>More</summary>\n\nHidden *text*\n\n</details>\n\nH<sub>2</sub>O <kbd>Ctrl</kbd>');

        expect(div.querySelector('td').getAttribute('colspan')).toBe('2');
        expect(div.querySelector('td strong').textContent).toBe('Qwen');
        expect(div.querySelector('details summary').textContent).toBe('More');
        expect(div.querySelector('details em').textContent).toBe('text');
        expect(div.querySelector('sub').textContent).toBe('2');
        expect(div.querySelector('kbd').textContent).toBe('Ctrl');
    });

    test.each([
        ['https://tracker.example/pixel.gif'],
        ['http://tracker.example/pixel.gif'],
        ['//tracker.example/pixel.gif'],
    ])('an HTML image from another site (%s) is not loaded, it becomes a link', (src) => {
        const div = renderToDOM(`<p><img src="${src}" alt="pixel"></p>`);

        expect(div.querySelector('img')).toBeNull();
        const a = div.querySelector('a');
        expect(a.getAttribute('href')).toBe(normalized(src));
        expect(a.textContent).toBe('pixel');
        expect(a.getAttribute('target')).toBe('_blank');
        expect(a.getAttribute('rel')).toBe('noopener noreferrer');
    });

    test('an HTML image from another site inside an HTML link becomes the link text', () => {
        const div = renderToDOM('<a href="https://ci.example/project"><img src="https://ci.example/badge.svg" alt="build"></a>');

        expect(div.querySelector('img')).toBeNull();
        const links = div.querySelectorAll('a');
        expect(links).toHaveLength(1);
        expect(links[0].textContent).toBe('build');
        expect(links[0].getAttribute('target')).toBe('_blank');
    });

    test('an HTML image or link that climbs out of the media directory loses its URL', () => {
        const div = renderToDOM('<img src="../../../../etc/x.png"> <a href="../../../api/status">api</a>');

        expect(div.querySelector('img').hasAttribute('src')).toBe(false);
        expect(div.querySelector('a').hasAttribute('href')).toBe(false);
    });

    test('nothing else that loads a resource survives', () => {
        const div = renderToDOM([
            '<img src="a.png" srcset="https://tracker.example/1x.png 1x" style="background:url(https://t.example/s)">',
            '<div style="background-image:url(https://t.example/d)" class="mantine-Modal-root">x</div>',
            '<video src="https://t.example/v.mp4" poster="https://t.example/p.png"></video>',
            '<audio src="https://t.example/a.mp3"></audio>',
            '<picture><source srcset="https://t.example/p.webp"></picture>',
            '<iframe src="https://t.example/f"></iframe>',
            '<object data="https://t.example/o"></object><embed src="https://t.example/e">',
            '<link rel="stylesheet" href="https://t.example/s.css"><style>body{background:url(https://t.example/c)}</style>',
            '<svg><image href="https://t.example/i.png"/></svg>',
            '<table background="https://t.example/t.png"><tr><td>x</td></tr></table>',
            '<form action="https://t.example/f"><input src="https://t.example/i.png" type="image"></form>',
            '<base href="https://t.example/">',
        ].join('\n'));

        expect(div.innerHTML).not.toContain('example');
        expect(div.querySelector('img').getAttribute('src')).toBe('/media/notes/water/a.png');
        expect(div.querySelector('[style], [class], [srcset]')).toBeNull();
    });

    test.each([
        // Browsers read a backslash as a slash, and drop tabs and newlines, so each is //tracker.example.
        ['/\\tracker.example/pixel.gif'],
        ['\\\\tracker.example/pixel.gif'],
        ['/&#9;/tracker.example/pixel.gif'],
        ['/&#10;/tracker.example/pixel.gif'],
        ['&#9;//tracker.example/pixel.gif'],
    ])('an image that only looks local (%s) is not loaded', (src) => {
        const div = renderToDOM(`<img src="${src}" alt="pixel">`);

        expect(div.querySelector('img')).toBeNull();
        // The link carries the URL the browser would have loaded, not the disguise.
        expect(div.querySelector('a').getAttribute('href')).toBe(normalized('//tracker.example/pixel.gif'));
    });

    test('an image on this WROLPi but outside the media directory is not loaded', () => {
        const div = renderToDOM('<img src="/api/status"> <img src="/media/../api/status">');

        expect(div.querySelectorAll('img[src]')).toHaveLength(0);
    });

    test('links only use web and mail schemes', () => {
        const links = renderToDOM('<a href="ftp://h/x">a</a> <a href="tel:1">b</a> <a href="mailto:a@b.c">c</a>')
            .querySelectorAll('a');

        expect(links[0].hasAttribute('href')).toBe(false);
        expect(links[1].hasAttribute('href')).toBe(false);
        expect(links[2].getAttribute('href')).toBe('mailto:a@b.c');
    });

    test('links written back to back are separated, once their button styling is gone', () => {
        // GitBook exports a row of buttons as adjacent <a class="button"> with no space between them.
        const p = renderToDOM('<a href="https://a.example/">Download</a><a href="https://b.example/">Features</a>'
            + '<a href="https://c.example/">GitHub</a>\n\n[x](https://x.example/), [y](https://y.example/)')
            .querySelectorAll('p');

        expect(p[0].textContent).toBe('Download Features GitHub');
        expect(p[1].textContent).toBe('x, y');
    });

    test('markdown table alignment and code language survive the style and class rules', () => {
        const div = renderToDOM('| a |\n|--:|\n| 1 |\n\n```js\nx\n```');

        expect(div.querySelector('td').getAttribute('style')).toBe('text-align:right');
        expect(div.querySelector('code').getAttribute('class')).toBe('language-js');
    });

    test('a non-image data URL in HTML does not load', () => {
        const div = renderToDOM('<img src="data:text/html;base64,PHNjcmlwdD4=">');

        expect(div.querySelector('img[src]')).toBeNull();
        expect(div.querySelector('a')).toBeNull();
    });

    test('script URLs are not turned into links', () => {
        const div = renderToDOM('[click](javascript:alert(1))');

        expect(div.querySelector('a')).toBeNull();
    });

    test('relative images resolve against the markdown file directory', () => {
        const div = renderToDOM('![pump](images/hand%20pump.png)\n\n![tank](../tank.jpg)');

        const [pump, tank] = div.querySelectorAll('img');
        expect(pump.getAttribute('src')).toBe('/media/notes/water/images/hand%20pump.png');
        expect(tank.getAttribute('src')).toBe('/media/notes/tank.jpg');
    });

    test('relative links resolve against the markdown file directory and open a new tab', () => {
        const a = renderToDOM('[filters](filters.md#ceramic)').querySelector('a');

        expect(a.getAttribute('href')).toBe('/media/notes/water/filters.md#ceramic');
        expect(a.getAttribute('target')).toBe('_blank');
    });

    test('a relative URL that climbs out of the media directory is dropped', () => {
        const div = renderToDOM('[api](../../../api/status)\n\n![x](../../../../x.png)');

        expect(div.querySelector('a').hasAttribute('href')).toBe(false);
        expect(div.querySelector('img').hasAttribute('src')).toBe(false);
    });

    test.each([
        ['https://tracker.example/pixel.gif'],
        ['http://tracker.example/pixel.gif'],
        // Protocol-relative: starts with a slash, but loads from another host.
        ['//tracker.example/pixel.gif'],
    ])('an image from another site (%s) is not loaded, it becomes a link', (src) => {
        const div = renderToDOM(`![pixel](${src})`);

        expect(div.querySelector('img')).toBeNull();
        const a = div.querySelector('a');
        expect(a.getAttribute('href')).toBe(normalized(src));
        expect(a.textContent).toBe('pixel');
        expect(a.getAttribute('target')).toBe('_blank');
        expect(a.getAttribute('rel')).toBe('noopener noreferrer');
    });

    test('an image from another site with no alt text is labeled by its URL', () => {
        const a = renderToDOM('![](https://example.com/a.png)').querySelector('a');

        expect(a.textContent).toBe('https://example.com/a.png');
    });

    test('an image from another site inside a link becomes the link text, not a nested link', () => {
        // The badge pattern common in READMEs.
        const div = renderToDOM('[![build status](https://ci.example/badge.svg)](https://ci.example/project)');

        expect(div.querySelector('img')).toBeNull();
        const links = div.querySelectorAll('a');
        expect(links).toHaveLength(1);
        expect(links[0].getAttribute('href')).toBe('https://ci.example/project');
        expect(links[0].textContent).toBe('build status');
    });

    test('media and embedded data images still load', () => {
        const [media, data] = renderToDOM('![a](/media/x/a.png)\n\n![b](data:image/png;base64,AAAA)')
            .querySelectorAll('img');

        expect(media.getAttribute('src')).toBe('/media/x/a.png');
        expect(data.getAttribute('src')).toBe('data:image/png;base64,AAAA');
    });

    test('external links open in a new tab without an opener', () => {
        const a = renderToDOM('<https://example.com/page>').querySelector('a');


        expect(a.getAttribute('href')).toBe('https://example.com/page');
        expect(a.getAttribute('target')).toBe('_blank');
        expect(a.getAttribute('rel')).toBe('noopener noreferrer');
    });

    test('absolute and fragment URLs are left alone', () => {
        const [root, fragment] = renderToDOM('[root](/files)\n\n[top](#top)').querySelectorAll('a');

        expect(root.getAttribute('href')).toBe('/files');
        expect(fragment.getAttribute('href')).toBe('#top');
        expect(fragment.hasAttribute('target')).toBe(false);
    });
});

describe('preview frame', () => {
    test('the sandbox allows no script and gives the frame no origin of its own', () => {
        const tokens = PREVIEW_SANDBOX.split(/\s+/);

        expect(tokens).not.toContain('allow-scripts');
        expect(tokens).not.toContain('allow-same-origin');
        expect(tokens).not.toContain('allow-top-navigation');
        expect(tokens).not.toContain('allow-forms');
    });

    test('the CSP allows only media and embedded images, and inline styles', () => {
        const directives = Object.fromEntries(previewCSP('https://wrolpi.local:8443').split(';')
            .map(d => d.trim().split(/\s+/)).map(([name, ...values]) => [name, values]));

        expect(directives).toEqual({
            'default-src': ["'none'"],
            'img-src': ['https://wrolpi.local:8443/media/', 'data:'],
            'style-src': ["'unsafe-inline'"],
            'base-uri': ["'none'"],
            'form-action': ["'none'"],
        });
    });

    test('the CSP is the first thing in the document, before any content it governs', () => {
        const doc = new DOMParser().parseFromString(previewDocument('<p>x</p>'), 'text/html');

        const first = doc.head.firstElementChild;
        expect(first.getAttribute('charset')).toBe('utf-8');
        const csp = first.nextElementSibling;
        expect(csp.getAttribute('http-equiv')).toBe('Content-Security-Policy');
        expect(csp.getAttribute('content')).toBe(previewCSP());
    });
});

describe('MarkdownPreview', () => {
    const SOURCE = '# Water storage\n\nRotate *every* six months.\n';

    beforeEach(() => {
        window.localStorage.clear();
        global.fetch = jest.fn(() => Promise.resolve({
            ok: true,
            text: () => Promise.resolve(SOURCE),
        }));
    });

    afterEach(() => {
        delete global.fetch;
    });

    test('fetches the file and shows it formatted', async () => {
        renderUI(<MarkdownPreview url={FILE_URL}/>);

        const frame = await screen.findByTestId('markdown-frame');
        expect(frame.tagName).toBe('IFRAME');
        expect(frame.getAttribute('sandbox')).toBe(PREVIEW_SANDBOX);
        expect(frameDocument().querySelector('.markdown-body h1').textContent).toBe('Water storage');
        expect(global.fetch).toHaveBeenCalledWith(FILE_URL, expect.anything());
    });

    test('Raw shows the unformatted source, and the choice is remembered', async () => {
        const {unmount} = renderUI(<MarkdownPreview url={FILE_URL}/>);
        await screen.findByTestId('markdown-frame');

        fireEvent.click(screen.getByRole('button', {name: 'Raw'}));

        expect(screen.queryByTestId('markdown-frame')).toBeNull();
        expect(screen.getByTestId('markdown-raw').textContent).toBe(SOURCE);

        // The next preview opens in the mode the reader chose last.
        unmount();
        renderUI(<MarkdownPreview url={FILE_URL}/>);
        await waitFor(() => expect(screen.getByTestId('markdown-raw').textContent).toBe(SOURCE));
        expect(screen.queryByTestId('markdown-frame')).toBeNull();

        fireEvent.click(screen.getByRole('button', {name: 'Formatted'}));
        expect(frameDocument().querySelector('h1').textContent).toBe('Water storage');
    });

    test('a hostile file reaches the frame without script, handlers, or remote URLs', async () => {
        global.fetch = jest.fn(() => Promise.resolve({
            ok: true,
            text: () => Promise.resolve('<script>alert(1)</script><img src=x.png onerror=alert(2)>'
                + '<img src="https://t.example/p.gif"><a href="javascript:alert(3)">j</a>'),
        }));

        renderUI(<MarkdownPreview url={FILE_URL}/>);
        await screen.findByTestId('markdown-frame');

        const body = frameDocument().body;
        expect(body.querySelector('script')).toBeNull();
        expect(body.innerHTML).not.toMatch(/onerror|javascript:/);
        expect([...body.querySelectorAll('img')].map(img => img.getAttribute('src')))
            .toEqual(['/media/notes/water/x.png']);
    });

    test('a failed fetch shows an error instead of loading forever', async () => {
        global.fetch = jest.fn(() => Promise.resolve({ok: false, status: 404, statusText: 'Not Found'}));

        renderUI(<MarkdownPreview url={FILE_URL}/>);

        expect(await screen.findByText(/404 Not Found/)).toBeTruthy();
    });
});

describe('isMarkdownFile', () => {
    test.each([
        ['text/markdown', 'notes/a.md', true],
        // A stored type from before text/markdown existed; refresh does not retag unchanged files.
        ['text/plain', 'notes/a.md', true],
        ['text/plain', 'notes/a.markdown', true],
        ['text/plain', 'notes/a.txt', false],
        // A suffix alone is not enough; a binary file named .md is not markdown.
        ['application/octet-stream', 'notes/a.md', false],
    ])('%s %s -> %s', (mimetype, lowerPath, expected) => {
        expect(isMarkdownFile(mimetype, lowerPath)).toBe(expected);
    });
});
