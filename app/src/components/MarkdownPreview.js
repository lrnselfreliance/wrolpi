import React from "react";
import MarkdownIt from "markdown-it";
import DOMPurify from "dompurify";
import {useLocalStorage} from "./Common";
import {ThemeContext} from "../contexts/contexts";
import {Button, ButtonGroup, Loading, Message} from "./ui";

/*
 * Markdown files arrive with downloads, so the preview may run neither script nor load anything from
 * another site (a tracking pixel tells that site who read the file, and when).  Two layers enforce it,
 * and each holds without the other:
 *
 *  1. Sanitizing.  Raw HTML in the file is parsed (exported docs use <figure>, <img>, <details>,
 *     tables), but DOMPurify keeps only the tags and attributes below.  `restrictToLocal` then parses
 *     every URL with the browser's own URL parser and writes back the normalized form, so the browser
 *     cannot read a URL differently than the check did (`/\host`, a tab in `/<tab>/host`).  An image
 *     loads only from this WROLPi's /media/ or an embedded data:image; any other image becomes a link.
 *  2. The browser.  `MarkdownPreview` renders into an iframe sandboxed without `allow-scripts` or
 *     `allow-same-origin`, whose CSP allows images from /media/ and data: and nothing else.  A
 *     sanitizer bypass still could not run script, reach this origin's API, or load a remote resource.
 */
const markdown = new MarkdownIt({html: true, linkify: true});

// Our own instance, so another module's DOMPurify config or hooks never apply here.
const purify = DOMPurify(window);

const ALLOWED_TAGS = [
    'a', 'abbr', 'b', 'blockquote', 'br', 'caption', 'code', 'col', 'colgroup', 'dd', 'del', 'details', 'div',
    'dl', 'dt', 'em', 'figcaption', 'figure', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'i', 'img', 'ins', 'kbd',
    'li', 'mark', 'ol', 'p', 'pre', 's', 'small', 'span', 'strong', 'sub', 'summary', 'sup', 'table', 'tbody',
    'td', 'tfoot', 'th', 'thead', 'tr', 'u', 'ul',
];
// No srcset, poster, background, or id (DOM clobbering); `style` and `class` are narrowed in `restrictToLocal`.
const ALLOWED_ATTR = [
    'align', 'alt', 'class', 'colspan', 'height', 'href', 'open', 'rowspan', 'src', 'start', 'style', 'title',
    'type', 'width',
];
// DOMPurify's default, less ftp:, tel:, sms: and the like.  Relative URLs pass; `restrictToLocal` decides those.
const ALLOWED_URI_REGEXP = /^(?:(?:https?|mailto):|[^a-z]|[a-z+.-]+(?:[^a-z+.\-:]|$))/i;
const LINK_PROTOCOLS = ['http:', 'https:', 'mailto:'];
// The only styles markdown-it writes (table column alignment), and the only classes (fenced code language).
const TABLE_ALIGN_STYLE = /^text-align:\s*(left|right|center);?$/;
const CODE_LANGUAGE_CLASS = /^language-[\w+-]+$/;

/** Parse `url` exactly as the browser will, against the markdown file's own URL.  Null if unparseable. */
function parseURL(url, fileURL) {
    try {
        return new URL(url, new URL(fileURL, window.location.origin));
    } catch (e) {
        return null;
    }
}

/**
 * True if `url` is relative to the file's directory: it resolves differently against another directory.
 * Both directories are deeper than `url` can climb with `../`, which would otherwise stop at the root.
 */
function isPathRelative(url) {
    const depth = url.length + 1;
    return new URL(url, `http://a.invalid/${'a/'.repeat(depth)}`).href
        !== new URL(url, `http://a.invalid/${'b/'.repeat(depth)}`).href;
}

const isSameOrigin = (parsed) => parsed.origin === window.location.origin;
const isMedia = (parsed) => isSameOrigin(parsed) && parsed.pathname.startsWith('/media/');
const localPath = (parsed) => parsed.pathname + parsed.search + parsed.hash;

/**
 * Replace an image from another site with a link to it, so the reader chooses whether to follow it.
 * Inside a link (a README badge) the image becomes the outer link's text; links cannot nest.
 */
function replaceRemoteImage(img, href) {
    const label = img.getAttribute('alt') || href;
    if (img.closest('a')) {
        img.replaceWith(img.ownerDocument.createTextNode(label));
        return;
    }
    const a = img.ownerDocument.createElement('a');
    a.setAttribute('href', href);
    a.textContent = label;
    img.replaceWith(a);
}

function restrictImage(img, fileURL) {
    const parsed = parseURL(img.getAttribute('src'), fileURL);
    if (parsed && isMedia(parsed)) {
        img.setAttribute('src', localPath(parsed));
    } else if (parsed && parsed.protocol === 'data:' && /^data:image\//i.test(parsed.href)) {
        img.setAttribute('src', parsed.href);
    } else if (parsed && !isSameOrigin(parsed) && ['http:', 'https:'].includes(parsed.protocol)) {
        replaceRemoteImage(img, parsed.href);
    } else {
        img.removeAttribute('src');
    }
}

function restrictLink(a, fileURL) {
    const href = a.getAttribute('href');
    a.removeAttribute('target');
    a.removeAttribute('rel');
    if (href === null || href.startsWith('#')) {
        return;
    }
    const parsed = parseURL(href, fileURL);
    if (!parsed || !LINK_PROTOCOLS.includes(parsed.protocol)
        // Only media is served relative to a file.
        || (isPathRelative(href) && !isMedia(parsed))) {
        a.removeAttribute('href');
        return;
    }
    a.setAttribute('href', isSameOrigin(parsed) ? localPath(parsed) : parsed.href);
    // The sandboxed preview cannot navigate itself usefully, nor the app.
    a.setAttribute('target', '_blank');
    a.setAttribute('rel', 'noopener noreferrer');
}

/** Apply the URL, style, and class rules to sanitized HTML (markdown's output and the file's raw HTML). */
function restrictToLocal(root, fileURL) {
    for (const el of root.querySelectorAll('[style]')) {
        if (!(['TD', 'TH'].includes(el.tagName) && TABLE_ALIGN_STYLE.test(el.getAttribute('style').trim()))) {
            el.removeAttribute('style');
        }
    }
    for (const el of root.querySelectorAll('[class]')) {
        if (!(el.tagName === 'CODE' && CODE_LANGUAGE_CLASS.test(el.getAttribute('class')))) {
            el.removeAttribute('class');
        }
    }
    for (const img of root.querySelectorAll('img[src]')) {
        restrictImage(img, fileURL);
    }
    for (const a of root.querySelectorAll('a')) {
        restrictLink(a, fileURL);
        // Exports write a row of buttons as links back to back; without the button styling they would run
        // together as one word.
        if (a.nextSibling?.nodeName === 'A') {
            a.after(a.ownerDocument.createTextNode(' '));
        }
    }
}

/** Render markdown to sanitized HTML.  Relative URLs resolve against `fileURL`, the file's /media/ URL. */
export function renderMarkdown(text, fileURL) {
    const html = markdown.render(text, {fileURL});
    const body = purify.sanitize(html, {ALLOWED_TAGS, ALLOWED_ATTR, ALLOWED_URI_REGEXP, RETURN_DOM: true});
    restrictToLocal(body, fileURL);
    return body.innerHTML;
}

/*
 * The preview frame.  No `allow-scripts`: nothing in it runs.  No `allow-same-origin`: it is an opaque
 * origin, so even a request it could make would not carry this origin's identity, and the app cannot
 * be reached through it.  Popups, so a link opens in a new tab, which escapes the sandbox to be a page.
 */
export const PREVIEW_SANDBOX = 'allow-popups allow-popups-to-escape-sandbox';

/** The CSP of the preview frame: images from this WROLPi's media, or embedded; inline styles; nothing else. */
export function previewCSP(origin = window.location.origin) {
    return `default-src 'none'; img-src ${origin}/media/ data:; style-src 'unsafe-inline'; `
        + "base-uri 'none'; form-action 'none'";
}

// The theme tokens the preview's stylesheet uses, copied from the app into the frame.
const PREVIEW_TOKENS = ['--text', '--muted', '--blue', '--head', '--border', '--table-line', '--font-body',
    '--font-mono'];

const PREVIEW_STYLE = `
html { color-scheme: var(--scheme); }
body { margin: 0; color: var(--text); font-family: var(--font-body); background: transparent; }
a { color: var(--blue); text-decoration: none; }
a:hover { text-decoration: underline; }
.markdown-body { max-width: 50rem; line-height: 1.6; overflow-wrap: break-word; }
.markdown-body > :first-child { margin-top: 0; }
.markdown-body h1, .markdown-body h2 { padding-bottom: 0.25em; border-bottom: 1px solid var(--table-line); }
.markdown-body img { max-width: 100%; height: auto; }
.markdown-body blockquote { margin: 0 0 1em; padding: 0 1em; color: var(--muted); border-left: 0.25em solid var(--border); }
.markdown-body code, .markdown-body kbd { font-family: var(--font-mono); padding: 0.1em 0.3em; border-radius: 0.25em; background-color: var(--head); }
.markdown-body pre { padding: 0.75em 1em; overflow-x: auto; border-radius: 0.25em; background-color: var(--head); }
.markdown-body pre code { padding: 0; background-color: transparent; }
.markdown-body table { display: block; max-width: 100%; overflow-x: auto; border-collapse: collapse; }
.markdown-body th, .markdown-body td { padding: 0.3em 0.75em; border: 1px solid var(--table-line); }
.markdown-body hr { border: none; border-top: 1px solid var(--border); }
.markdown-body figure { margin: 1em 0; }
.markdown-body figcaption { color: var(--muted); font-size: 0.9em; }
`;

/** Read the current theme's tokens so the frame matches the app; CSS variables do not cross into a frame. */
function readThemeTokens(isDark) {
    const computed = window.getComputedStyle(document.documentElement);
    const tokens = PREVIEW_TOKENS.map(name => `${name}: ${computed.getPropertyValue(name).trim()};`);
    tokens.push(`--scheme: ${isDark ? 'dark' : 'light'};`);
    // A token value is the theme's own, but `<` or `}` must not end the style element or the rule.
    return tokens.join(' ').replace(/[<>{}]/g, '');
}

/** The whole document of the preview frame.  The CSP comes first, before anything it governs. */
export function previewDocument(bodyHTML, themeTokens = '') {
    return '<!DOCTYPE html><html><head><meta charset="utf-8">'
        + `<meta http-equiv="Content-Security-Policy" content="${previewCSP()}">`
        + `<style>:root { ${themeTokens} }${PREVIEW_STYLE}</style>`
        + `</head><body><div class="markdown-body">${bodyHTML}</div></body></html>`;
}

export function isMarkdownFile(mimetype, lowerPath) {
    // By suffix too, so a markdown file whose stored type is still text/plain (or a language libmagic
    // guessed) is not shown raw; the 2026_10_05_1200 migration retags those rows, a refresh does not.
    return mimetype.startsWith('text/markdown')
        || (mimetype.startsWith('text/') && (lowerPath.endsWith('.md') || lowerPath.endsWith('.markdown')));
}

/** Preview a markdown file, formatted or as its raw source. */
export function MarkdownPreview({url}) {
    const [formatted, setFormatted] = useLocalStorage('markdownPreviewFormatted', true);
    const [text, setText] = React.useState(null);
    const [error, setError] = React.useState(null);

    React.useEffect(() => {
        const controller = new AbortController();
        setText(null);
        setError(null);
        fetch(url, {signal: controller.signal})
            .then(response => {
                if (!response.ok) {
                    throw new Error(`${response.status} ${response.statusText}`);
                }
                return response.text();
            })
            .then(setText)
            .catch(e => {
                if (e.name !== 'AbortError') {
                    console.error(e);
                    setError(e.message);
                }
            });
        return () => controller.abort();
    }, [url]);

    const {theme, isDark} = React.useContext(ThemeContext);
    const html = React.useMemo(() => text === null ? null : renderMarkdown(text, url), [text, url]);
    // `theme` is a dependency so the frame is rebuilt with the new tokens when the theme changes.
    const srcDoc = React.useMemo(
        () => html === null ? null : previewDocument(html, readThemeTokens(isDark)),
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [html, theme, isDark]);

    let body;
    if (error) {
        body = <Message kind='error' title='Could not load file'>{error}</Message>;
    } else if (text === null) {
        body = <Loading/>;
    } else if (formatted) {
        body = <iframe title='Markdown preview' className='markdown-frame' data-testid='markdown-frame'
                       sandbox={PREVIEW_SANDBOX} referrerPolicy='no-referrer' srcDoc={srcDoc}/>;
    } else {
        body = <pre className='markdown-raw' data-testid='markdown-raw'>{text}</pre>;
    }

    return <>
        <ButtonGroup>
            <Button size='small' variant={formatted ? 'filled' : 'default'} onClick={() => setFormatted(true)}>
                Formatted
            </Button>
            <Button size='small' variant={formatted ? 'default' : 'filled'} onClick={() => setFormatted(false)}>
                Raw
            </Button>
        </ButtonGroup>
        <div className='markdown-preview'>
            {body}
        </div>
    </>
}
