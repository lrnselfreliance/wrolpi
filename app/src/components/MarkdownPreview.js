import React from "react";
import MarkdownIt from "markdown-it";
import DOMPurify from "dompurify";
import {useLocalStorage} from "./Common";
import {Button, ButtonGroup, Loading, Message} from "./ui";

/*
 * Markdown files arrive with downloads, and the preview renders on the API's origin, so the rendered
 * HTML is sanitized twice over:
 *  - Raw HTML in the file is parsed (exported docs use <figure>, <img>, <details>, tables), but only the
 *    tags and attributes allowed below survive DOMPurify; nothing else that can load a resource does.
 *  - Nothing loads from another site.  `<img>` is the only element that loads anything, and it may only
 *    load from this WROLPi (a /media/ URL) or an embedded data:image; any other image becomes a link.
 *    `style` survives only as markdown's table alignment, so CSS cannot url() a resource either.
 * `validateLink` (on by default) refuses javascript:, vbscript:, file:, and non-image data: URLs in
 * markdown syntax; DOMPurify refuses them in HTML.
 */
const markdown = new MarkdownIt({html: true, linkify: true});

const purify = DOMPurify(window);

const ALLOWED_TAGS = [
    'a', 'abbr', 'b', 'blockquote', 'br', 'caption', 'code', 'col', 'colgroup', 'dd', 'del', 'details', 'div',
    'dl', 'dt', 'em', 'figcaption', 'figure', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'i', 'img', 'ins', 'kbd',
    'li', 'mark', 'ol', 'p', 'pre', 's', 'small', 'span', 'strong', 'sub', 'summary', 'sup', 'table', 'tbody',
    'td', 'tfoot', 'th', 'thead', 'tr', 'u', 'ul',
];
// No srcset, poster, background, or id (DOM clobbering); `style` and `class` are narrowed in `restrictToLocal`.
const ALLOWED_ATTR = [
    'align', 'alt', 'class', 'colspan', 'height', 'href', 'open', 'rel', 'rowspan', 'src', 'start', 'style',
    'target', 'title', 'type', 'width',
];
// The only styles markdown-it writes (table column alignment), and the only classes (fenced code language).
const TABLE_ALIGN_STYLE = /^text-align:\s*(left|right|center);?$/;
const CODE_LANGUAGE_CLASS = /^language-[\w+-]+$/;
const WEB_URL = /^(https?:)?\/\//i;

// A URL with a scheme (https:, mailto:, ...) points somewhere other than the media directory.
const URL_WITH_SCHEME = /^[a-z][a-z0-9+.-]*:/i;

/**
 * Resolve a URL written in a markdown file against the file's own media URL, the way a browser
 * would resolve it against a document in that directory.
 *
 * Returns the URL unchanged if it is not relative, or null if it climbs out of the media directory;
 * only media is served relative to a file.
 */
function resolveRelativeURL(url, fileURL) {
    if (!url || URL_WITH_SCHEME.test(url) || url.startsWith('/') || url.startsWith('#')) {
        return url;
    }
    const resolved = new URL(url, new URL(fileURL, window.location.origin));
    if (!resolved.pathname.startsWith('/media/')) {
        return null;
    }
    return resolved.pathname + resolved.search + resolved.hash;
}

function rewriteURL(token, attr, fileURL) {
    const url = token.attrGet(attr);
    if (url === null) {
        return;
    }
    const resolved = resolveRelativeURL(url, fileURL);
    if (resolved === null) {
        token.attrs = token.attrs.filter(([name]) => name !== attr);
    } else {
        token.attrSet(attr, resolved);
    }
}

function openInNewTab(token) {
    const href = token.attrGet('href');
    // Following a link would close the preview; a fragment stays within the document.
    if (href && !href.startsWith('#')) {
        token.attrSet('target', '_blank');
        token.attrSet('rel', 'noopener noreferrer');
    }
}

/** An image the preview may load: one served by this WROLPi, or embedded in the file. */
function isLocalImage(src) {
    return !src || /^data:image\//i.test(src) || (src.startsWith('/') && !src.startsWith('//'));
}

/**
 * Replace an image from another site with a link to it.  Loading it would tell that site who is
 * reading the file and when (a tracking pixel), so the reader chooses whether to follow it.
 *
 * Inside a link (a README badge) the image becomes the outer link's text; links cannot nest.
 */
function replaceRemoteImage(state, image, insideLink) {
    const src = image.attrGet('src');
    const text = new state.Token('text', '', 0);
    text.content = image.content || src;
    if (insideLink) {
        return [text];
    }
    const linkOpen = new state.Token('link_open', 'a', 1);
    linkOpen.attrSet('href', src);
    openInNewTab(linkOpen);
    return [linkOpen, text, new state.Token('link_close', 'a', -1)];
}

markdown.core.ruler.push('wrolpi_media_urls', (state) => {
    const {fileURL} = state.env;
    for (const token of state.tokens) {
        if (!token.children) {
            continue;
        }
        let insideLink = false;
        token.children = token.children.flatMap(child => {
            if (child.type === 'image') {
                rewriteURL(child, 'src', fileURL);
                return isLocalImage(child.attrGet('src')) ? [child] : replaceRemoteImage(state, child, insideLink);
            } else if (child.type === 'link_open') {
                insideLink = true;
                rewriteURL(child, 'href', fileURL);
                openInNewTab(child);
            } else if (child.type === 'link_close') {
                insideLink = false;
            }
            return [child];
        });
    }
});

/** Replace a remote <img> written as HTML with a link to it, as `replaceRemoteImage` does for markdown. */
function replaceRemoteImageElement(img) {
    const src = img.getAttribute('src');
    const label = img.getAttribute('alt') || src;
    if (!WEB_URL.test(src) || img.closest('a')) {
        // Inside a link, the image becomes the outer link's text; links cannot nest.
        img.replaceWith(img.ownerDocument.createTextNode(img.closest('a') ? label : ''));
        return;
    }
    const a = img.ownerDocument.createElement('a');
    a.setAttribute('href', src);
    a.textContent = label;
    img.replaceWith(a);
}

/**
 * Apply the markdown URL rules to sanitized HTML, which also holds the file's raw HTML: relative URLs
 * resolve against the file, only local images load, and links open in a new tab.
 */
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
        const resolved = resolveRelativeURL(img.getAttribute('src'), fileURL);
        if (resolved === null) {
            img.removeAttribute('src');
        } else if (isLocalImage(resolved)) {
            img.setAttribute('src', resolved);
        } else {
            replaceRemoteImageElement(img);
        }
    }
    for (const a of root.querySelectorAll('a')) {
        const href = a.getAttribute('href');
        const resolved = resolveRelativeURL(href, fileURL);
        if (resolved === null) {
            a.removeAttribute('href');
        } else if (resolved) {
            a.setAttribute('href', resolved);
        }
        a.removeAttribute('target');
        a.removeAttribute('rel');
        if (resolved && !resolved.startsWith('#')) {
            a.setAttribute('target', '_blank');
            a.setAttribute('rel', 'noopener noreferrer');
        }
    }
}

/** Render markdown to sanitized HTML.  Relative URLs resolve against `fileURL`, the file's /media/ URL. */
export function renderMarkdown(text, fileURL) {
    const html = markdown.render(text, {fileURL});
    const body = purify.sanitize(html, {ALLOWED_TAGS, ALLOWED_ATTR, RETURN_DOM: true});
    restrictToLocal(body, fileURL);
    return body.innerHTML;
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

    const html = React.useMemo(() => text === null ? null : renderMarkdown(text, url), [text, url]);

    let body;
    if (error) {
        body = <Message kind='error' title='Could not load file'>{error}</Message>;
    } else if (text === null) {
        body = <Loading/>;
    } else if (formatted) {
        body = <div className='markdown-body' dangerouslySetInnerHTML={{__html: html}}/>;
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
