"""Turn WROLPi API JSON into compact text for a model.

Results are flat and short: an ID, a WROLPi link, and only the fields a model needs to choose
or cite an item.  Links are absolute (prefixed with the WROLPi base URL) so the model can hand
them straight to the user."""
from contextvars import ContextVar
from typing import List, Optional
from urllib.parse import quote

from bs4 import BeautifulSoup

from wrolpi_mcp.config import API_BASE_URL, LINK_URL, MAX_CONTENT_CHARS

# Big content (captions, page text, zim entries, plain files) is returned at most MAX_CONTENT_CHARS characters at
# a time; the reading tools take an offset to continue.  A call can ask for a window of another size.
MIN_WINDOW_CHARS = 1_000
MAX_WINDOW_CHARS = 200_000
# A read around a match of a search starts this many characters before it.
MATCH_READ_BEFORE = 300
# Description length in a detail result; descriptions in listings are shorter.
DETAIL_DESCRIPTION_LENGTH = 1_000
LISTING_DESCRIPTION_LENGTH = 300
# Download errors are long tracebacks; the model only needs the gist.
DOWNLOAD_ERROR_LENGTH = 300
MAP_LINK_ZOOM = 12


class PathError(ValueError):
    """A path which would not stay under the route it is appended to."""


def encode_media_path(path: str) -> str:
    """URL-encode a media-relative path one segment at a time (slashes stay).

    A "." or ".." segment is refused: an HTTP client collapses them, so the request would go to another route."""
    segments = str(path).split('/')
    if any(i in ('.', '..') for i in segments):
        raise PathError(f'A path cannot contain a "." or ".." part: {path}')
    return '/'.join(quote(i, safe='') for i in segments)


# The WROLPi base URL as the client of the current HTTP request sees it (set by wrolpi_mcp.http); unset over
# stdio, where links use API_BASE_URL.
REQUEST_LINK_BASE: ContextVar[Optional[str]] = ContextVar('request_link_base', default=None)


def link_base() -> str:
    return LINK_URL or REQUEST_LINK_BASE.get() or API_BASE_URL


def absolute_link(relative: Optional[str]) -> Optional[str]:
    return f'{link_base()}{relative}' if relative else None


def media_url(path: str) -> str:
    """The Caddy file-server URL of a media-relative path."""
    return f'/media/{encode_media_path(path)}'


def truncate(text: Optional[str], length: int) -> Optional[str]:
    if not text:
        return None
    return text if len(text) <= length else text[:length] + '…'


def window_chars(max_chars: Optional[int] = None) -> int:
    """The size of the window a call reads: what it asked for within the limits, or the default."""
    if not max_chars:
        return MAX_CONTENT_CHARS
    return max(MIN_WINDOW_CHARS, min(int(max_chars), MAX_WINDOW_CHARS))


def page_text(text: Optional[str], offset: int = 0, max_chars: int = MAX_CONTENT_CHARS) -> str:
    """Return one window of big text with an explicit continuation hint (never silent truncation).

    The hint is before the window too: a client which cuts a long result short cuts its end."""
    text = text or ''
    offset = max(int(offset or 0), 0)
    if offset >= len(text) and offset:
        return f'[No more content; the text is {len(text):,} characters long]'
    window = text[offset:offset + max_chars]
    if offset + max_chars < len(text):
        where = f'characters {offset:,}-{offset + max_chars:,} of {len(text):,}'
        window = (f'[Showing {where}. Continue with offset={offset + max_chars}.]\n\n{window}\n\n'
                  f'[Truncated: showing {where}. Call again with offset={offset + max_chars} to continue.]')
    return window


def file_group_kind(fg: dict) -> str:
    """Categorize a FileGroup JSON dict: video/archive/doc/image/file."""
    mimetype = fg.get('mimetype') or ''
    if fg.get('model') == 'video' or isinstance(fg.get('video'), dict):
        return 'video'
    if fg.get('model') == 'archive' or isinstance(fg.get('archive'), dict):
        return 'archive'
    if fg.get('model') in ('doc', 'ebook') or isinstance(fg.get('doc'), dict):
        return 'doc'
    if mimetype.startswith('image/'):
        return 'image'
    return 'file'


def wrolpi_link(fg: dict) -> Optional[str]:
    """The relative WROLPi UI link of a FileGroup JSON dict.

    Videos, docs and archives deep-link by FileGroup ID; epubs open in the reader; everything
    else is served directly from /media/."""
    fg_id = fg.get('id')
    kind = file_group_kind(fg)
    if kind == 'video' and fg_id:
        return f'/videos/{fg_id}'
    if kind == 'doc' and fg_id:
        return f'/docs/{fg_id}'
    if kind == 'archive' and fg_id:
        return f'/archives/{fg_id}'

    primary_path = fg.get('primary_path')
    if not primary_path:
        return None
    mimetype = fg.get('mimetype') or ''
    if mimetype.startswith('application/epub'):
        return f'/epub/epub.html?url={media_url(primary_path)}'
    return media_url(primary_path)


def format_duration(seconds) -> Optional[str]:
    """Seconds as H:MM:SS (or M:SS)."""
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        return None
    if seconds < 0:
        return None
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f'{hours}:{minutes:02d}:{secs:02d}' if hours else f'{minutes}:{secs:02d}'


def format_date(value) -> Optional[str]:
    """Only the date part of an ISO datetime string; the time of day is noise."""
    if not value:
        return None
    return str(value)[:10]


def format_file_group(fg: dict, description_length: int = LISTING_DESCRIPTION_LENGTH,
                      include_url: bool = False, detail: bool = False, doc: Optional[dict] = None) -> dict:
    """Flatten a FileGroup JSON dict (plus the optional `video`/`doc` dicts of the detail
    endpoints) into the lean shape the renderers consume.  Empty fields are omitted."""
    kind = file_group_kind(fg)
    result = dict(
        id=fg.get('id'),
        kind=kind,
        title=fg.get('title') or fg.get('name'),
        link=wrolpi_link(fg),
        published=format_date(fg.get('published_datetime')),
        author=fg.get('author'),
        tags=fg.get('tags') or None,
        url=fg.get('url') if include_url else None,
    )
    if detail:
        result['mimetype'] = fg.get('mimetype')
        result['size'] = fg.get('size')
        result['path'] = fg.get('primary_path')

    headline = fg.get('d_headline') or fg.get('b_headline') or fg.get('c_headline')
    if headline:
        result['headline'] = headline

    if kind == 'video':
        result['duration'] = format_duration(fg.get('length'))
        video = fg.get('video')
        if isinstance(video, dict):
            channel = video.get('channel')
            if isinstance(channel, dict):
                result['channel'] = channel.get('name') or channel.get('id')
            elif video.get('channel_id'):
                result['channel_id'] = video['channel_id']
            result['has_captions'] = bool(video.get('caption_files'))
            result['has_comments'] = bool(video.get('have_comments'))
            result['view_count'] = video.get('view_count')

    if kind == 'doc':
        doc = doc or fg.get('doc') or {}
        result['subject'] = doc.get('subject')
        result['language'] = doc.get('language')
        result['pages'] = doc.get('page_count')
        result['description'] = truncate(doc.get('description'), description_length)
        if hint := fg.get('section_hint'):
            result['best_match'] = format_section_match(hint)

    return {k: v for k, v in result.items() if v is not None}


_FIELD_LABELS = (
    ('mimetype', 'Type'),
    ('size', 'Size'),
    ('path', 'Path'),
    ('duration', 'Duration'),
    ('published', 'Published'),
    ('channel', 'Channel'),
    ('has_captions', 'Has captions'),
    ('has_comments', 'Has comments'),
    ('view_count', 'Views'),
    ('author', 'Author'),
    ('subject', 'Subject'),
    ('language', 'Language'),
    ('pages', 'Pages'),
    ('text', 'Text'),
    ('url', 'Source URL'),
    ('headline', 'Headline'),
    ('best_match', 'Best match'),
    ('description', 'Description'),
)

_KIND_HINTS = {
    'video': 'use this for get_file, read_content (captions/comments)',
    'archive': 'use this for get_file, read_content (page text)',
    'doc': 'use this for get_file, read_content (document text)',
}


def render_item(item: dict) -> str:
    """One lean item as concise text.  The link goes first so the model can't drop it."""
    parts = []
    title = item.get('title')
    link = absolute_link(item.get('link'))
    if title and link:
        parts.append(f'Title: {title}  —  LINK: {link}')
    elif title:
        parts.append(f'Title: {title}')
    elif link:
        parts.append(f'LINK: {link}')

    if item.get('id'):
        hint = _KIND_HINTS.get(item.get('kind'))
        parts.append(f'ID: {item["id"]}' + (f'  ({hint})' if hint else ''))
    for key, label in _FIELD_LABELS:
        value = item.get(key)
        if value not in (None, '', False):
            parts.append(f'{label}: {value}')
    if tags := item.get('tags'):
        parts.append(f'Tags: {", ".join(map(str, tags))}')
    if history := item.get('history'):
        parts.append(f'Earlier snapshots ({len(history)}):')
        for snapshot in history:
            parts.append(f'  - {snapshot.get("title") or "Untitled"} (ID: {snapshot.get("id")},'
                         f' {format_date(snapshot.get("published_datetime")) or "?"})')
    return '\n'.join(parts)


EMPTY_SEARCH_HINT = ('No matches. Names may be spelled differently: try fewer or different words, use the'
                     ' exact channel/website names from list_collections, or omit the query to browse the'
                     ' newest items.')


def render_file_groups(file_groups: list, total: Optional[int], searched: bool = False) -> str:
    if not file_groups:
        return EMPTY_SEARCH_HINT if searched else 'No results found.'
    sections = [f'--- Result {i} ---\n{render_item(format_file_group(fg))}'
                for i, fg in enumerate(file_groups, 1)]
    text = '\n\n'.join(sections)
    if total is not None:
        text += f'\n\nTotal matching: {total}'
    return text


def html_to_text(html: str) -> str:
    """Strip HTML down to plain text."""
    soup = BeautifulSoup(html, 'html.parser')
    for tag in soup(['script', 'style', 'nav', 'footer', 'header']):
        tag.decompose()
    text = soup.get_text(separator='\n', strip=True)

    lines = []
    prev_blank = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            if not prev_blank:
                lines.append('')
            prev_blank = True
        else:
            lines.append(stripped)
            prev_blank = False
    return '\n'.join(lines)


def format_caption_chunks(chunks: Optional[list]) -> str:
    """Caption chunks ({start_seconds, text}) as timestamped lines."""
    if not chunks:
        return ''
    lines = []
    for chunk in chunks:
        minutes, seconds = divmod(int(chunk.get('start_seconds') or 0), 60)
        hours, minutes = divmod(minutes, 60)
        lines.append(f'[{hours:02d}:{minutes:02d}:{seconds:02d}] {chunk.get("text") or ""}')
    return '\n'.join(lines)


def format_comments(comments: Optional[list]) -> str:
    """yt-dlp comment dicts as "author: text" lines, replies indented."""
    if not comments:
        return ''
    lines = []
    for comment in comments:
        indent = '    ' if comment.get('parent') not in (None, 'root') else ''
        author = comment.get('author') or 'anonymous'
        likes = comment.get('like_count')
        suffix = f'  ({likes} likes)' if likes else ''
        lines.append(f'{indent}{author}: {(comment.get("text") or "").strip()}{suffix}')
    return '\n'.join(lines)


def zim_entry_link(zim_id: int, path: str) -> str:
    return f'/api/zim/{zim_id}/entry/{encode_media_path(path)}'


def render_zim_search(zim_results: list) -> str:
    """Flatten per-Zim search results ({metadata, estimate, search: [...]}) into text."""
    entries = []
    total = 0
    for zim_result in zim_results:
        metadata = zim_result.get('metadata') or {}
        total += zim_result.get('estimate') or 0
        for entry in zim_result.get('search') or []:
            zim_id = entry.get('zim_id') or zim_result.get('id')
            entries.append(dict(zim_id=zim_id, zim=metadata.get('title'), path=entry.get('path'),
                                title=entry.get('title'), headline=entry.get('headline')))
    if not entries:
        return 'No results found.'
    sections = []
    for i, entry in enumerate(entries, 1):
        parts = [f'--- Result {i} ---']
        link = absolute_link(zim_entry_link(entry['zim_id'], entry['path'])) if entry.get('path') else None
        if entry.get('title') and link:
            parts.append(f'Title: {entry["title"]}  —  LINK: {link}')
        elif entry.get('title'):
            parts.append(f'Title: {entry["title"]}')
        if entry.get('zim'):
            parts.append(f'Zim: {entry["zim"]}')
        parts.append(f'Zim ID: {entry["zim_id"]} | Path: {entry.get("path") or ""}')
        if entry.get('headline'):
            parts.append(f'Headline: {entry["headline"]}')
        sections.append('\n'.join(parts))
    return '\n\n'.join(sections) + f'\n\nTotal matching: {total}'


def map_link(lat, lon) -> str:
    return f'/map?lat={lat}&lon={lon}&z={MAP_LINK_ZOOM}'


def format_size(size) -> str:
    size = size or 0
    if size >= 1024 ** 3:
        return f'{size / 1024 ** 3:,.2f} GB'
    if size >= 1024 ** 2:
        return f'{size / 1024 ** 2:,.1f} MB'
    return f'{size:,} B'


# ---------------------------------------------------------------------------
# Document text: the sections (PDF pages, EPUB spine items) of a doc
# ---------------------------------------------------------------------------

PDF_PAGE = 'pdf_page'
# The one section of a document which the WROLPi did not split: its indexed text.
TEXT_SECTION = 'text'
SEARCH_HIGHLIGHT = ('[[WROLPI_HL]]', '[[/WROLPI_HL]]')


def _is_pdf(sections: list) -> bool:
    return bool(sections) and all(i.get('kind') == PDF_PAGE for i in sections)


def _ranges(numbers: list) -> str:
    """Numbers in order as ranges: [1, 2, 3, 5] is "1-3, 5"."""
    runs = []
    for number in numbers:
        if runs and number == runs[-1][1] + 1:
            runs[-1][1] = number
        else:
            runs.append([number, number])
    return ', '.join(str(a) if a == b else f'{a}-{b}' for a, b in runs)


def doc_length(outline: dict) -> Optional[str]:
    """How much text a document has, from its outline: "212 pages with text, 480,000 characters"."""
    sections = outline.get('sections') or []
    if not sections:
        return None
    size = f'{outline.get("total_size") or 0:,} characters'
    if _is_pdf(sections):
        return f'{len(sections)} pages with text, {size}'
    if len(sections) == 1 and sections[0].get('kind') == TEXT_SECTION:
        return size
    return f'{len(sections)} sections, {size}'


def render_doc_outline(file_group_id: int, outline: dict) -> str:
    """What there is to read in a document too long for one window, and how to read it."""
    sections = outline.get('sections') or []
    parts = [f'Document {file_group_id} is too long to read at once: {doc_length(outline)}.']
    if _is_pdf(sections):
        parts.append(f'Pages with text: {_ranges([i["ordinal"] for i in sections])}')
        section_arg = 'section=<page number>'
    else:
        # An EPUB often splits one chapter into several files which share its label: one line per chapter.
        chapters = []
        for section in sections:
            label = section.get('label')
            if chapters and label and chapters[-1]['label'] == label:
                chapters[-1]['last'] = section['ordinal']
                chapters[-1]['size'] += section.get('size') or 0
            else:
                chapters.append(dict(label=label, first=section['ordinal'], last=section['ordinal'],
                                     size=section.get('size') or 0))
        for chapter in chapters:
            # `section` takes one number: a chapter of several sections is read from its first.
            where = f'section={chapter["first"]}' if chapter['first'] == chapter['last'] \
                else f'Sections {chapter["first"]}-{chapter["last"]} (section={chapter["first"]})'
            parts.append(f'{where}: {chapter["label"] or "Untitled"} ({chapter["size"]:,} characters)')
        section_arg = 'section=<number>'
    parts.append(f'Read with read_content(file_group_id={file_group_id}, {section_arg}): it returns that section'
                 f' and as many of the following as fit, and says where to continue.  Find a passage with'
                 f' read_content(file_group_id={file_group_id}, query="words").')
    return '\n'.join(parts)


def _section_header(section: dict) -> Optional[str]:
    kind, ordinal, label = section.get('kind'), section.get('ordinal'), section.get('label')
    if kind == TEXT_SECTION:
        return None
    if kind == PDF_PAGE:
        return f'--- Page {ordinal} ---'
    return f'--- Section {ordinal}: {label} ---' if label else f'--- Section {ordinal} ---'


def render_doc_sections(file_group_id: int, data: dict, offset: int = 0,
                        max_chars: int = MAX_CONTENT_CHARS) -> str:
    """The text of the sections one read returned, ending with how to continue (never silent truncation).

    A section larger than one window is returned alone, a window at a time, continued by `offset`."""
    sections = data.get('sections') or []
    next_ordinal = data.get('next_ordinal')
    call = f'read_content(file_group_id={file_group_id}, section='
    after = f'Continue with {call}{next_ordinal}).' if next_ordinal is not None else None

    first = sections[0]
    content = first.get('content') or ''
    if offset or len(content) > max_chars:
        ordinal = first['ordinal']
        if offset >= len(content):
            return f'[No more content in section {ordinal}; it is {len(content):,} characters long.' \
                   f'{" " + after if after else ""}]'
        parts = [content[offset:offset + max_chars]]
        if not offset and (header := _section_header(first)):
            parts.insert(0, header)
        text = '\n'.join(parts)
        end = min(offset + max_chars, len(content))
        # Where this window is comes first: a client which cuts a long result short cuts its end.
        where = f'characters {offset:,}-{end:,} of the {len(content):,} of section {ordinal}'
        if end < len(content):
            more = f'Continue with {call}{ordinal}, offset={end}).'
            return f'[Showing {where}. {more}]\n\n{text}\n\n[Truncated: {where}. {more}]'
        if offset:
            text = f'[Showing {where}.]\n\n{text}'
        if after:
            return f'{text}\n\n[End of section {ordinal}. {after}]'
        return f'{text}\n\n[End of the document.]'

    # The read fits the text of the sections in a window, but not their headers: many short pages would render
    # far longer.  Sections past the window are left for the next read.
    parts, shown, size = [], [], 0
    for section in sections:
        header = _section_header(section)
        part = f'{header}\n{section.get("content") or ""}' if header else section.get('content') or ''
        if shown and size + len(part) > max_chars:
            after = f'Continue with {call}{section["ordinal"]}).'
            break
        parts.append(part)
        shown.append(section)
        size += len(part) + 2
    sections = shown
    if after:
        noun = 'Page' if _is_pdf(sections) else 'Section'
        read = _ranges([i['ordinal'] for i in sections]) if len(sections) > 1 else sections[0]['ordinal']
        where = f'[{noun}{"s" if len(sections) > 1 else ""} {read}. {after}]'
        # How to continue comes first too: a client which cuts a long result short cuts its end.
        parts.insert(0, where)
        parts.append(where)
    else:
        parts.append('[End of the document.]')
    return '\n\n'.join(parts)


def _plain_snippet(snippet: Optional[str]) -> str:
    snippet = snippet or ''
    for marker in SEARCH_HIGHLIGHT:
        snippet = snippet.replace(marker, '**')
    return ' '.join(snippet.split())


def format_section_match(match: dict) -> str:
    """One section which matched a search: where it is, and the words around the match."""
    label = f' ({match["label"]})' if match.get('label') else ''
    return f'section={match.get("ordinal")}{label}: {_plain_snippet(match.get("snippet"))}'


def format_section_passages(match: dict, shown: Optional[int] = None) -> List[str]:
    """One section which matched a search inside a document: where it is, then its matching passages, each with
    the offset to read it from."""
    passages = (match.get('matches') or [])[:shown]
    if not passages:
        # A WROLPi which gives only the best snippet of a section.
        return [f'- {format_section_match(match)}']
    label = f' ({match["label"]})' if match.get('label') else ''
    count = match.get('match_count') or len(passages)
    lines = [f'- section={match.get("ordinal")}{label}: {count} matching passage{"s" if count != 1 else ""}'
             f'{f", the best {len(passages)}" if count > len(passages) else ""}']
    for passage in passages:
        offset = max((passage.get('offset') or 0) - MATCH_READ_BEFORE, 0)
        lines.append(f'  - offset={offset}: {_plain_snippet(passage.get("snippet"))}')
    return lines


# The passages shown of each section when several sections match.
DOC_SEARCH_PASSAGES = 3


def render_doc_search(file_group_id: int, query: str, data: dict) -> str:
    matches = data.get('sections') or []
    if not matches:
        return f'No section of document {file_group_id} matches "{query}". Try fewer or different words.'
    total = (data.get('totals') or {}).get('sections') or len(matches)
    parts = [f'{len(matches)} of {total} matching sections of document {file_group_id}, the best first:']
    # A document which is one section has all its matches there.
    shown = None if len(matches) == 1 else DOC_SEARCH_PASSAGES
    for match in matches:
        parts.extend(format_section_passages(match, shown))
    if any(i.get('matches') for i in matches):
        parts.append(f'Read around a passage with read_content(file_group_id={file_group_id}, section=<number>,'
                     f' offset=<offset>).  Narrow the search with more words or a "quoted phrase".')
    else:
        parts.append(f'Read one with read_content(file_group_id={file_group_id}, section=<number>).')
    return '\n'.join(parts)
