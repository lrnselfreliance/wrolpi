import React from 'react';
import {fireEvent, screen, waitFor} from '@testing-library/react';
import {
    hasGitBookTags,
    isMarkdownFile,
    MarkdownPreview,
    MAX_ELEMENTS,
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

    test('data attributes are removed', () => {
        const a = renderToDOM('<a href="https://a.example/" data-card-target="x">Download</a>').querySelector('a');

        expect(a.hasAttribute('data-card-target')).toBe(false);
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

describe('renderMarkdown extended (GitBook tags)', () => {
    const extended = (text) => {
        const div = document.createElement('div');
        div.innerHTML = renderMarkdown(text, FILE_URL, {extended: true});
        return div;
    };

    test('without extended, tag lines are left as text', () => {
        expect(renderToDOM('{% hint style="info" %}\nBoil it.\n{% endhint %}').textContent)
            .toContain('{% hint style="info" %}');
    });

    test('a hint is a callout of its style, an unknown style falls back to info', () => {
        const div = extended('{% hint style="warning" %}\nBoil it **first**.\n{% endhint %}\n\n'
            + '{% hint style="sparkly" %}\nx\n{% endhint %}');

        const [warning, unknown] = div.querySelectorAll('div');
        expect(warning.className).toBe('hint hint-warning');
        expect(warning.querySelector('p strong').textContent).toBe('first');
        expect(unknown.className).toBe('hint hint-info');
        expect(div.textContent).not.toContain('{%');
    });

    test('tabs become one details per tab, with only the first open', () => {
        const div = extended('{% tabs %}\n{% tab title="Linux" %}\n```bash\nmake\n```\n{% endtab %}\n\n'
            + '{% tab title="Windows" %}\nUse the installer.\n{% endtab %}\n{% endtabs %}');

        const tabs = div.querySelectorAll('details');
        expect([...tabs].map(t => t.querySelector('summary').textContent)).toEqual(['Linux', 'Windows']);
        expect([...tabs].map(t => t.open)).toEqual([true, false]);
        expect(tabs[0].querySelector('pre code').textContent).toBe('make\n');
    });

    test('a stepper is a numbered list of its steps', () => {
        const div = extended('{% stepper %}\n{% step %}\n### Install\nRun it.\n{% endstep %}\n'
            + '{% step %}\n### Use\n{% endstep %}\n{% endstepper %}');

        const steps = div.querySelectorAll('ol.stepper > li');
        expect(steps).toHaveLength(2);
        expect(steps[0].querySelector('h3').textContent).toBe('Install');
    });

    test('a code title is a caption above its block', () => {
        const div = extended('{% code title="run.sh" collapsedlinecount="10" %}\n```\nmake\n```\n{% endcode %}');

        const caption = div.querySelector('.code-title');
        expect(caption.textContent).toBe('run.sh');
        expect(caption.nextElementSibling.tagName).toBe('PRE');
    });

    test('template tags inside code, or mid-line, are not GitBook tags', () => {
        // LLM docs are full of Jinja chat templates.
        const div = extended('```jinja\n{% for m in messages %}\n{% hint style="info" %}\n```\n\n'
            + 'Write {% raw %} to escape.');

        expect(div.querySelector('pre code').textContent).toBe('{% for m in messages %}\n{% hint style="info" %}\n');
        expect(div.querySelector('.hint')).toBeNull();
        expect(div.querySelector('p').textContent).toBe('Write {% raw %} to escape.');
    });

    test('a tag right after an HTML block or a table is still a tag', () => {
        // An HTML block and a table each run to the next blank line; exports put the closing tag right after.
        const div = extended('{% stepper %}\n{% step %}\nIntro\n\n<figure><img src="a.png"></figure>\n{% endstep %}\n'
            + '{% step %}\n| a |\n|---|\n| 1 |\n{% endstep %}\n{% endstepper %}');

        expect(div.textContent).not.toContain('{%');
        const steps = div.querySelectorAll('ol.stepper > li');
        expect(steps).toHaveLength(2);
        expect(steps[0].querySelector('figure img')).not.toBeNull();
        expect(steps[1].querySelector('table td').textContent).toBe('1');
    });

    test('a GitBook tag written at the start or end of a line of text is split off', () => {
        const div = extended('{% stepper %}\n{% step %}\nRun the loop. {% endstep %}\n{% endstepper %}\n\n'
            + '{% columns %}\n{% column %} [Run](run.md)\n{% endcolumn %}\n{% endcolumns %}');

        expect(div.textContent).not.toContain('{%');
        expect(div.querySelector('ol.stepper > li').textContent.trim()).toBe('Run the loop.');
        expect(div.querySelector('a').textContent).toBe('Run');
    });

    test('a % inside a tag attribute does not stop the tag', () => {
        const div = extended('{% columns %}\n{% column width="50%" %} hello\n{% endcolumn %}\n{% endcolumns %}\n\n'
            + 'See {% file src="files/my%20file.pdf" %}\n\n{% embed url="https://example.com/a%20b" %} watch');

        expect(div.textContent).not.toContain('{%');
        const links = [...div.querySelectorAll('a')].map(a => a.getAttribute('href'));
        expect(links).toEqual(['/media/notes/water/files/my%20file.pdf', 'https://example.com/a%20b']);
        expect(hasGitBookTags('Intro {% column width="50%" %}')).toBe(true);
    });

    test('indented code and fences inside containers are left exactly as written', () => {
        const indented = '    code\n    {% hint style="info" %}\n    more';
        expect(extended(indented).querySelector('pre code').textContent)
            .toBe('code\n{% hint style="info" %}\nmore\n');
        expect(hasGitBookTags(indented)).toBe(false);

        const listFence = '- ```\n  {% hint style="danger" %}\n  secret\n  ```';
        expect(extended(listFence).querySelector('li pre code').textContent)
            .toBe('{% hint style="danger" %}\nsecret\n');
        expect(hasGitBookTags(listFence)).toBe(false);

        const quoteFence = '> ```\n> {% hint style="danger" %}\n> secret\n> ```';
        expect(extended(quoteFence).querySelector('.hint')).toBeNull();
        expect(extended(quoteFence).querySelector('blockquote pre code').textContent)
            .toBe('{% hint style="danger" %}\nsecret\n');
    });

    test('tags inside a blockquote or a list item are parsed within it', () => {
        const quote = extended('> {% hint style="info" %}\n> boil\n> {% endhint %}');
        expect(quote.querySelectorAll('blockquote')).toHaveLength(1);
        expect(quote.querySelector('blockquote > .hint-info').textContent.trim()).toBe('boil');
        expect(hasGitBookTags('> {% hint style="info" %}\n> boil\n> {% endhint %}')).toBe(true);

        const list = extended('{% tabs %}\n{% tab title="A" %}\n- one\n- two\n{% endtab %}\n{% endtabs %}\n\nafter');
        expect(list.querySelectorAll('details li')).toHaveLength(2);
        expect(list.querySelector('details').textContent).not.toContain('after');
    });

    test.each([
        ['an unclosed tag before a long line', '{% hint' + ' '.repeat(200000) + 'x'],
        ['a long run of spaces in a paragraph', 'a' + ' '.repeat(200000) + 'b'],
        ['many unclosed tags', 'a ' + '{% hint '.repeat(25000)],
        ['a long attribute name', '{% hint ' + 'a'.repeat(200000) + ' %}'],
        ['an unclosed quote', '{% hint style="' + 'x'.repeat(200000)],
        // `column` renders nothing, so these time the tag splitting, not the nesting a `hint` would build.
        ['many closed tags ending a line', 'a' + ' {% column %}'.repeat(25000)],
        ['many closed tags starting a line', '{% column %} '.repeat(25000) + 'a'],
    ])('a hostile file (%s) takes linear time, not quadratic', (label, text) => {
        // Quadratic matching took 6.7 s at 40 KB; these are five times that.
        const start = Date.now();
        hasGitBookTags(text);
        extended(text);
        expect(Date.now() - start).toBeLessThan(1000);
    });

    test('layout tags are dropped and their content kept', () => {
        const div = extended('{% columns %}\n{% column width="50%" %}\n{% content-ref url="/pages/x" %}\n'
            + '[Guide](guide.md)\n{% endcontent-ref %}\n{% endcolumn %}\n{% endcolumns %}\n\n{% unknown-tag %}');

        expect(div.textContent.trim()).toBe('Guide');
        expect(div.querySelector('a').getAttribute('href')).toBe('/media/notes/water/guide.md');
    });

    test('an embed and a file are links, never loaded', () => {
        const div = extended('{% embed url="https://www.youtube.com/watch?v=x" %}\n\n'
            + '{% file src="files/manual.pdf" %}\nThe manual\n{% endfile %}\n\n{% update date="2026-01-02" %}\nNew.\n{% endupdate %}');

        const [embed, file] = div.querySelectorAll('a');
        expect(embed.getAttribute('href')).toBe('https://www.youtube.com/watch?v=x');
        expect(embed.getAttribute('target')).toBe('_blank');
        expect(file.getAttribute('href')).toBe('/media/notes/water/files/manual.pdf');
        expect(file.textContent).toBe('manual.pdf');
        expect(div.querySelector('iframe, img, video')).toBeNull();
        expect(div.querySelector('strong').textContent).toBe('2026-01-02');
    });

    test('a tag attribute cannot inject markup or a script URL', () => {
        const div = extended('{% tabs %}\n{% tab title="<img src=x onerror=alert(1)>" %}\nx\n{% endtab %}\n{% endtabs %}'
            + '\n\n{% embed url="javascript:alert(1)" %}\n\n{% hint style="info\\" onclick=\\"x" %}\ny\n{% endhint %}');

        expect(div.querySelector('summary').textContent).toBe('<img src=x onerror=alert(1)>');
        expect(div.querySelector('img')).toBeNull();
        // The script URL survives only as the link's visible text.
        const embed = [...div.querySelectorAll('a')].find(a => a.textContent === 'javascript:alert(1)');
        expect(embed.hasAttribute('href')).toBe(false);
        expect(div.querySelector('[onclick], [onerror]')).toBeNull();
        expect(div.querySelector('.hint').className).toBe('hint hint-info');
    });
});

describe('renderMarkdown element limit', () => {
    test.each([
        ['unclosed raw HTML', '<div>'.repeat(MAX_ELEMENTS + 1), {}],
        ['unclosed GitBook hints', '{% hint style="info" %}\n\n'.repeat(MAX_ELEMENTS + 1), {extended: true}],
    ])('a file of more elements than the limit (%s) is not formatted, and is refused quickly', (label, text, options) => {
        const start = performance.now();
        expect(renderMarkdown(text, FILE_URL, options)).toBeNull();
        expect(performance.now() - start).toBeLessThan(1000);
    });

    test('a file at the limit is formatted', () => {
        // Each paragraph is one <p>.
        const html = renderMarkdown('Rotate.\n\n'.repeat(MAX_ELEMENTS), FILE_URL);
        expect(html.match(/<p>/g)).toHaveLength(MAX_ELEMENTS);
    });
});

describe('hasGitBookTags', () => {
    test.each([
        ['{% hint style="info" %}\nx\n{% endhint %}', true],
        ['  {% tabs %}', true],
        ['# Plain\n\nNothing here.', false],
        // Jinja is not GitBook.
        ['{% for m in messages %}', false],
        ['Inline {% hint %} mid-line', false],
    ])('%j -> %s', (text, expected) => {
        expect(hasGitBookTags(text)).toBe(expected);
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

    test('a file of too many elements is shown raw, with the reason', async () => {
        const HUGE = '<div>'.repeat(MAX_ELEMENTS + 1);
        global.fetch = jest.fn(() => Promise.resolve({ok: true, text: () => Promise.resolve(HUGE)}));
        renderUI(<MarkdownPreview url={FILE_URL}/>);

        await waitFor(() => expect(screen.getByTestId('markdown-raw').textContent).toBe(HUGE));
        expect(screen.queryByTestId('markdown-frame')).toBeNull();
        expect(screen.getByText('Too many elements to format')).toBeTruthy();
        // Formatted is still the chosen view; the next file opens formatted.
        expect(window.localStorage.getItem('markdownPreviewMode')).not.toContain('raw');
    });

    test('Extended is offered only for a file with GitBook tags, Formatted stays the default', async () => {
        const TAGGED = '{% hint style="info" %}\nBoil it.\n{% endhint %}\n';
        global.fetch = jest.fn(() => Promise.resolve({ok: true, text: () => Promise.resolve(TAGGED)}));
        const {unmount} = renderUI(<MarkdownPreview url={FILE_URL}/>);
        await screen.findByTestId('markdown-frame');

        // Formatted shows the tags as written.
        expect(frameDocument().body.textContent).toContain('{% hint');
        fireEvent.click(screen.getByRole('button', {name: 'Extended'}));
        expect(frameDocument().querySelector('.hint-info').textContent.trim()).toBe('Boil it.');

        // The choice is remembered for the next tagged file.
        unmount();
        const second = renderUI(<MarkdownPreview url={FILE_URL}/>);
        await screen.findByTestId('markdown-frame');
        expect(frameDocument().querySelector('.hint-info')).not.toBeNull();
        second.unmount();

        // A file without tags has no Extended view; it shows Formatted.
        global.fetch = jest.fn(() => Promise.resolve({ok: true, text: () => Promise.resolve(SOURCE)}));
        renderUI(<MarkdownPreview url={FILE_URL}/>);
        await screen.findByTestId('markdown-frame');
        expect(screen.queryByRole('button', {name: 'Extended'})).toBeNull();
        expect(screen.getByRole('button', {name: 'Formatted'})).toHaveAttribute('data-variant', 'filled');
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
