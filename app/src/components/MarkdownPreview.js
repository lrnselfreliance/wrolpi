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

/*
 * GitBook exports write their blocks as template tags: `{% hint style="info" %}`, `{% tabs %}`,
 * `{% tab title="Linux" %}`, `{% stepper %}`, ...  The Extended view turns them into plain HTML that needs no
 * script (tabs become <details>), which then passes the same sanitizer as the rest.
 *
 * Tags are found by markdown-it itself, never by rewriting the source, so code (fenced or indented, at any
 * depth) is never touched and tags inside a blockquote or a list item are parsed within it.  A line that is
 * one tag is a block; a GitBook tag at the start or end of a paragraph is split off it.  A tag mid-line,
 * like Jinja's `{% raw %}` in prose, is text.
 */
// The tags of GitBook, not of Jinja or Liquid (for, if, set, raw, ...).
const GITBOOK_TAG_NAMES = ['code', 'column', 'columns', 'content-ref', 'embed', 'file', 'hint', 'stepper', 'step',
    'tab', 'tabs', 'update'];
const HINT_STYLES = ['info', 'success', 'warning', 'danger'];
// Raw HTML blocks whose content is not markdown; a tag line inside one stays theirs.
const RAW_HTML_BLOCK = /^\s*<(?:script|pre|style|textarea|!--|\?|![A-Z]|!\[CDATA\[)/i;

const escapeHtml = markdown.utils.escapeHtml;

/*
 * Tags are read by a scanner rather than regular expressions: the file is untrusted, and a pattern with
 * overlapping quantifiers backtracks quadratically (a 200 KB line held the tab for minutes).  Each scan
 * reads one line at most, once.
 */
const isNameChar = (c) => (c >= 'a' && c <= 'z') || c === '-';
const isWordChar = (c) => isNameChar(c) || (c >= '0' && c <= '9') || c === '_';

/** `name="value"` pairs from a tag's body; anything else is skipped. */
function parseTagAttrs(body) {
    const attrs = {};
    let i = 0;
    while (i < body.length) {
        while (i < body.length && !isNameChar(body[i])) {
            i++;
        }
        let j = i;
        while (j < body.length && isNameChar(body[j])) {
            j++;
        }
        if (j > i && body.startsWith('="', j)) {
            const close = body.indexOf('"', j + 2);
            if (close < 0) {
                break;
            }
            attrs[body.slice(i, j)] = body.slice(j + 2, close);
            i = close + 1;
        } else {
            i = Math.max(j, i + 1);
        }
    }
    return attrs;
}

/**
 * Read the tag that starts at `start` (`{% name attrs %}`, optionally `{%- ... -%}`).  Returns its meta and the
 * index just past its `%}`, or null.  A quoted value may hold `%` or `%}`; a tag never spans lines.
 */
function scanTag(text, start) {
    if (!text.startsWith('{%', start)) {
        return null;
    }
    let i = start + 2;
    if (text[i] === '-') {
        i++;
    }
    while (text[i] === ' ' || text[i] === '\t') {
        i++;
    }
    const nameStart = i;
    while (i < text.length && isNameChar(text[i])) {
        i++;
    }
    let name = text.slice(nameStart, i);
    if (!name || isWordChar(text[i] ?? '')) {
        return null;
    }
    const end = name.length > 3 && name.startsWith('end');
    if (end) {
        name = name.slice(3);
    }
    const bodyStart = i;
    while (i < text.length && text[i] !== '\n') {
        if (text[i] === '"') {
            i++;
            while (i < text.length && text[i] !== '"' && text[i] !== '\n') {
                i++;
            }
            if (text[i] !== '"') {
                return null;
            }
        } else if (text[i] === '%' && text[i + 1] === '}') {
            return {meta: {end, name, attrs: parseTagAttrs(text.slice(bodyStart, i))}, next: i + 2};
        }
        i++;
    }
    return null;
}

/** The tag a whole string is, as a token's meta, or null. */
function parseTag(text) {
    const trimmed = text.trim();
    const scanned = scanTag(trimmed, 0);
    return scanned && scanned.next === trimmed.length ? scanned.meta : null;
}

const isGitBookTag = (scanned) => scanned && GITBOOK_TAG_NAMES.includes(scanned.meta.name);

/** The tag that line `line` is, or null.  Indented code (four spaces past the container) is never a tag. */
function tagAtLine(state, line) {
    if (state.sCount[line] - state.blkIndent >= 4) {
        return null;
    }
    return parseTag(state.src.slice(state.bMarks[line] + state.tShift[line], state.eMarks[line]));
}

function gitbookTagRule(state, startLine, endLine, silent) {
    const meta = tagAtLine(state, startLine);
    if (!meta) {
        return false;
    }
    if (!silent) {
        const token = state.push('gitbook_tag', '', 0);
        token.meta = meta;
        token.map = [startLine, startLine + 1];
    }
    state.line = startLine + 1;
    return true;
}

/**
 * markdown-it's own HTML block, ended at a tag line.  An HTML block otherwise runs to the next blank line,
 * and exports put the closing tag right after `<figure>...</figure>`.
 */
function htmlBlockUntilTag(htmlBlock) {
    return (state, startLine, endLine, silent) => {
        if (!htmlBlock(state, startLine, endLine, silent)) {
            return false;
        }
        const first = state.src.slice(state.bMarks[startLine] + state.tShift[startLine], state.eMarks[startLine]);
        if (silent || RAW_HTML_BLOCK.test(first)) {
            return true;
        }
        for (let line = startLine + 1; line < state.line; line++) {
            if (tagAtLine(state, line)) {
                const token = state.tokens[state.tokens.length - 1];
                token.map[1] = line;
                token.content = state.getLines(startLine, line, state.blkIndent, true);
                state.line = line;
                break;
            }
        }
        return true;
    };
}

/** Split a GitBook tag off the start or end of a paragraph, as GitBook means it: a block of its own. */
function splitParagraphTags(state) {
    const tagToken = (meta) => {
        const token = new state.Token('gitbook_tag', '', 0);
        token.meta = meta;
        return token;
    };
    const tokens = [];
    for (let i = 0; i < state.tokens.length; i++) {
        const [open, inline, close] = state.tokens.slice(i, i + 3);
        if (open.type !== 'paragraph_open' || inline?.type !== 'inline' || close?.type !== 'paragraph_close') {
            tokens.push(open);
            continue;
        }
        let content = inline.content;
        const before = [], after = [];
        for (let scanned; isGitBookTag(scanned = scanTag(content = content.trimStart(), 0));) {
            before.push(tagToken(scanned.meta));
            content = content.slice(scanned.next);
        }
        // A trailing tag is on the last line; only the last `{%` there can end the paragraph.  Splitting a tag
        // off the end never moves the start of that line, so it is found once.
        const lastLineStart = content.lastIndexOf('\n') + 1;
        for (; ;) {
            content = content.trimEnd();
            const opener = content.lastIndexOf('{%');
            const scanned = opener >= lastLineStart ? scanTag(content, opener) : null;
            if (!isGitBookTag(scanned) || scanned.next !== content.length) {
                break;
            }
            after.unshift(tagToken(scanned.meta));
            content = content.slice(0, opener);
        }
        inline.content = content;
        tokens.push(...before, ...(content.trim() ? [open, inline, close] : []), ...after);
        i += 2;
    }
    state.tokens = tokens;
}

/** The HTML of one GitBook tag.  Every value from the file is escaped; URLs are judged by `restrictToLocal`. */
function renderGitBookTag(tokens, idx, options, env) {
    const {end, name, attrs} = tokens[idx].meta;
    switch (name) {
        case 'hint':
            return end ? '</div>\n'
                : `<div class="hint hint-${HINT_STYLES.includes(attrs.style) ? attrs.style : 'info'}">\n`;
        case 'tabs':
            // Only the first tab of each group starts open, as GitBook shows the first tab.
            env.gitbookFirstTab = !end;
            return '';
        case 'tab': {
            if (end) {
                return '</details>\n';
            }
            const open = env.gitbookFirstTab ? ' open' : '';
            env.gitbookFirstTab = false;
            return `<details${open}><summary>${escapeHtml(attrs.title || 'Tab')}</summary>\n`;
        }
        case 'stepper':
            return end ? '</ol>\n' : '<ol class="stepper">\n';
        case 'step':
            return end ? '</li>\n' : '<li>\n';
        case 'code':
            return !end && attrs.title ? `<div class="code-title">${escapeHtml(attrs.title)}</div>\n` : '';
        case 'embed':
            return !end && attrs.url ? `<p><a href="${escapeHtml(attrs.url)}">${escapeHtml(attrs.url)}</a></p>\n` : '';
        case 'file':
            return !end && attrs.src
                ? `<p><a href="${escapeHtml(attrs.src)}">${escapeHtml(attrs.src.split('/').pop())}</a></p>\n` : '';
        case 'update':
            return !end && attrs.date ? `<p><strong>${escapeHtml(attrs.date)}</strong></p>\n` : '';
        default:
            // Layout (columns, column) and wrappers (content-ref) keep their content; unknown tags vanish.
            return '';
    }
}

const extendedMarkdown = new MarkdownIt({html: true, linkify: true});
extendedMarkdown.block.ruler.before('paragraph', 'gitbook_tag', gitbookTagRule,
    {alt: ['paragraph', 'reference', 'blockquote', 'list']});
// Ruler has no getter for a rule's function, so this reads its internal rule list (the HTML-block tests cover it).
const htmlBlock = extendedMarkdown.block.ruler.__rules__.find(rule => rule.name === 'html_block').fn;
extendedMarkdown.block.ruler.at('html_block', htmlBlockUntilTag(htmlBlock), {alt: ['paragraph', 'reference', 'blockquote']});
extendedMarkdown.core.ruler.after('block', 'gitbook_paragraph_tags', splitParagraphTags);
extendedMarkdown.renderer.rules.gitbook_tag = renderGitBookTag;

/** True if `text` has GitBook tags the Extended view would render; one inside code does not count. */
export function hasGitBookTags(text) {
    return extendedMarkdown.parse(text, {}).some(
        token => token.type === 'gitbook_tag' && GITBOOK_TAG_NAMES.includes(token.meta.name));
}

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
// The only styles markdown-it writes (table column alignment).
const TABLE_ALIGN_STYLE = /^text-align:\s*(left|right|center);?$/;
// The only classes: fenced code's language, and those of the Extended view.  Each picks up only our own CSS.
const ALLOWED_CLASSES = {
    CODE: /^language-[\w+-]+$/,
    DIV: /^(hint hint-(info|success|warning|danger)|code-title)$/,
    OL: /^stepper$/,
};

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
        if (!ALLOWED_CLASSES[el.tagName]?.test(el.getAttribute('class'))) {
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

/*
 * The browser's HTML parser takes time in the square of the elements left open: in Chrome 20,000 unclosed
 * <div> parse in about half a second, 100,000 in about ten.  Only a start tag opens an element, so the count of
 * `<` followed by a letter bounds how many can be open at once, whatever the file does to keep them open
 * (raw HTML, unclosed GitBook tags).  Large real documents stay under it: a 788 KB changelog has 19,759.
 */
export const MAX_ELEMENTS = 20000;

function tooManyElements(html) {
    const startTag = /<[A-Za-z]/g;
    for (let count = 0; startTag.exec(html);) {
        if (++count > MAX_ELEMENTS) {
            return true;
        }
    }
    return false;
}

/**
 * Render markdown to sanitized HTML.  Relative URLs resolve against `fileURL`, the file's /media/ URL.
 * `extended` also renders GitBook's block tags.  Null when the file has more than MAX_ELEMENTS elements.
 */
export function renderMarkdown(text, fileURL, {extended = false} = {}) {
    const html = (extended ? extendedMarkdown : markdown).render(text, {fileURL});
    if (tooManyElements(html)) {
        return null;
    }
    const body = purify.sanitize(html, {
        ALLOWED_TAGS, ALLOWED_ATTR, ALLOWED_URI_REGEXP, ALLOW_DATA_ATTR: false, RETURN_DOM: true,
    });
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
const PREVIEW_TOKENS = ['--text', '--muted', '--blue', '--green', '--amber', '--red', '--head', '--border',
    '--table-line', '--font-body', '--font-mono'];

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
.markdown-body details { margin: 0.5em 0; padding: 0.25em 0.75em; border: 1px solid var(--border); border-radius: 0.25em; }
.markdown-body summary { cursor: pointer; font-weight: 600; }
.markdown-body .hint { margin: 1em 0; padding: 0.5em 1em; border-left: 0.25em solid var(--hint); border-radius: 0.25em; background: color-mix(in srgb, var(--hint) 12%, transparent); }
.markdown-body .hint > :first-child { margin-top: 0; }
.markdown-body .hint > :last-child { margin-bottom: 0; }
.markdown-body .hint-info { --hint: var(--blue); }
.markdown-body .hint-success { --hint: var(--green); }
.markdown-body .hint-warning { --hint: var(--amber); }
.markdown-body .hint-danger { --hint: var(--red); }
.markdown-body .code-title { margin-top: 1em; font-family: var(--font-mono); font-size: 0.85em; color: var(--muted); }
.markdown-body .code-title + pre { margin-top: 0.25em; }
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

// The view chosen before Extended existed was a boolean; Raw stays Raw.
const legacyMode = () => window.localStorage.getItem('markdownPreviewFormatted') === 'false' ? 'raw' : 'formatted';

/**
 * Preview a markdown file: Formatted, Extended (also GitBook's block tags; offered only for a file that
 * has them), or Raw source.  The reader's choice is remembered; Extended falls back to Formatted for a
 * file without tags.
 */
export function MarkdownPreview({url}) {
    const [savedMode, setMode] = useLocalStorage('markdownPreviewMode', legacyMode());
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
    const extendable = React.useMemo(() => text !== null && hasGitBookTags(text), [text]);
    const mode = savedMode === 'extended' && !extendable ? 'formatted' : savedMode;
    const html = React.useMemo(
        () => text === null || mode === 'raw' ? null : renderMarkdown(text, url, {extended: mode === 'extended'}),
        [text, url, mode]);
    // `theme` is a dependency so the frame is rebuilt with the new tokens when the theme changes.
    const srcDoc = React.useMemo(
        () => html === null ? null : previewDocument(html, readThemeTokens(isDark)),
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [html, theme, isDark]);

    const modeButton = (value, label) =>
        <Button size='small' variant={mode === value ? 'filled' : 'default'} onClick={() => setMode(value)}>
            {label}
        </Button>;

    let body;
    if (error) {
        body = <Message kind='error' title='Could not load file'>{error}</Message>;
    } else if (text === null) {
        body = <Loading/>;
    } else if (html !== null) {
        body = <iframe title='Markdown preview' className='markdown-frame' data-testid='markdown-frame'
                       sandbox={PREVIEW_SANDBOX} referrerPolicy='no-referrer' srcDoc={srcDoc}/>;
    } else {
        body = <>
            {mode !== 'raw' && <Message kind='warning' title='Too many elements to format'>
                This file has more than {MAX_ELEMENTS.toLocaleString()} HTML elements, so it is shown as text.
            </Message>}
            <pre className='markdown-raw' data-testid='markdown-raw'>{text}</pre>
        </>;
    }

    return <>
        <ButtonGroup>
            {modeButton('formatted', 'Formatted')}
            {extendable && modeButton('extended', 'Extended')}
            {modeButton('raw', 'Raw')}
        </ButtonGroup>
        <div className='markdown-preview'>
            {body}
        </div>
    </>
}
