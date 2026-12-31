"""WROLPi MCP Server: exposes a WROLPi's offline library to LLMs via the Model Context Protocol.

Every tool calls the WROLPi's public HTTP API (the same endpoints the WROLPi web app uses), rendered
as compact text with a WROLPi link on every item.  All tools only read, except upgrade_wrolpi."""
import argparse
import functools
import json
import logging
import re
import sys
from importlib.metadata import PackageNotFoundError, version

import httpx
import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from wrolpi_mcp import render, repos
from wrolpi_mcp.client import api_get, api_get_text, api_post
from wrolpi_mcp.config import API_BASE_URL, DEFAULT_LIMIT, HTTP_HOST, HTTP_PATH, HTTP_PORT, REPOS_HTTP_PATH, \
    TIMEOUT, TOOLS, TRANSPORT
from wrolpi_mcp.http_app import build_app
from wrolpi_mcp.render import absolute_link, page_text

# All logging must go to stderr: stdout is the MCP stdio transport.
logging.basicConfig(stream=sys.stderr, level=logging.INFO)
logger = logging.getLogger('wrolpi_mcp')

try:
    __version__ = version('wrolpi-mcp')
except PackageNotFoundError:
    __version__ = '0'

mcp = MCPServer(
    'WROLPi',
    version=__version__,
    instructions=(
        'WROLPi is an offline digital library containing videos, archived web pages, ebooks, Zim '
        'encyclopedias (Wikipedia, etc.), maps, and documents. '
        'Use search_files to find content of any kind, get_file for details, and read_content '
        'for captions, page text, the text of documents and ebooks, or comments. '
        'IMPORTANT: When presenting results to the user, ALWAYS include the "LINK" for every '
        'item. Never use the "Source URL"; only use the local WROLPi LINK. '
        'When calling tools, use the top-level ID (FileGroup ID).'
    ),
)

# Only the repo tools, for small models, which do worse the more tools they are offered.
repos_mcp = MCPServer(
    'WROLPi Repos',
    version=__version__,
    instructions=(
        'This WROLPi keeps offline copies of git repositories (source code). '
        'Find a repo with list_repos, see its files with browse_repo, find text in files with search_repo, '
        'and read a file with read_repo_file. Name repos by their name. '
        'IMPORTANT: When presenting results to the user, ALWAYS include the "LINK".'
    ),
)

READ_ONLY = ToolAnnotations(readOnlyHint=True)
# Changes the WROLPi (restarts its services) but deletes nothing; MCP clients ask before running it.
CHANGES_WROLPI = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False,
                                 openWorldHint=True)


def _error_detail(response: httpx.Response) -> str:
    """The WROLPi's own error text, when its body is a JSON error."""
    try:
        body = response.json()
    except ValueError:
        return ''
    if isinstance(body, dict):
        return ' '.join(str(body[k]) for k in ('code', 'message', 'error') if body.get(k))
    return ''


def _describe_failure(e: Exception) -> str | None:
    """A readable explanation of a failed WROLPi request, or None when the exception is not one.

    MCP clients show a model little more than the exception's str(), and httpx's timeout exceptions have
    an empty one, so a model would otherwise see only "Error executing tool" and no way forward."""
    if isinstance(e, httpx.TimeoutException):
        return (f'The WROLPi at {API_BASE_URL} did not answer within {TIMEOUT:.0f} seconds (WROLPI_TIMEOUT). '
                'It is probably still working on that request, so wait a little before retrying. '
                'Deep searches (deep=True) and searching every Zim at once are slow on a Raspberry Pi: '
                'retry without deep, lower the limit, or search one Zim with zim_id.')
    if isinstance(e, httpx.HTTPStatusError):
        resp = e.response
        detail = _error_detail(resp)
        return (f'The WROLPi answered {resp.status_code} for {resp.request.method} {resp.request.url.path}'
                + (f': {detail}' if detail else '') + '.')
    if isinstance(e, httpx.HTTPError):
        return (f'Could not reach the WROLPi at {API_BASE_URL} ({type(e).__name__}: {e}). '
                'Check WROLPI_API_URL (the same address the browser uses) and that the WROLPi is on.')
    if isinstance(e, render.PathError):
        return f'{e}. Use the path exactly as a search or listing gave it.'
    if isinstance(e, json.JSONDecodeError):
        return (f'The WROLPi at {API_BASE_URL} answered with something other than JSON, usually its fallback '
                'page while the API is down or restarting. Try again in a minute.')
    return None


def tool(fn=None, *, annotations: ToolAnnotations = READ_ONLY, servers: tuple = None):
    """Register an MCP tool (read-only unless `annotations` says otherwise) on `servers` (the full server unless
    given), whose WROLPi failures come back as plain text the model can act on."""
    if fn is None:
        return functools.partial(tool, annotations=annotations, servers=servers)

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        try:
            return await fn(*args, **kwargs)
        except Exception as e:
            described = _describe_failure(e)
            if described is None:
                raise
            logger.warning(f'{fn.__name__} failed: {type(e).__name__}: {e}')
            return described

    for server in servers or (mcp,):
        server.tool(annotations=annotations)(wrapper)
    return wrapper

# The maximum results any WROLPi search endpoint accepts.
MAX_LIMIT = 100
# Directory listings are paged by entry count so one big channel cannot fill the model's context.
LIST_PAGE_SIZE = 100
# Refuse to read files this large through read_file; real content is paged anyway.
MAX_TEXT_FILE_SIZE = 10 * 1024 * 1024
# The keys of /api/status worth showing a model (processes_stats etc. are huge).
STATUS_KEYS = ('version', 'dockerized', 'wrol_mode', 'flags', 'downloads', 'cpu_stats', 'load_stats',
               'memory_stats', 'drives_stats', 'local_time', 'update_available', 'git_branch')


def _limit(limit) -> int:
    try:
        return max(1, min(int(limit), MAX_LIMIT))
    except (TypeError, ValueError):
        return DEFAULT_LIMIT


def _offset(offset) -> int:
    try:
        return max(int(offset), 0)
    except (TypeError, ValueError):
        return 0


def _clean(body: dict) -> dict:
    return {k: v for k, v in body.items() if v not in (None, [], '')}


async def _get_or_none(path: str, params: dict | None = None):
    """GET, returning None when the item does not exist (WROLPi answers 404, or 400 for some models)."""
    try:
        return await api_get(path, params=params)
    except httpx.HTTPStatusError as e:
        if e.response.status_code in (400, 404):
            return None
        raise


# ---------------------------------------------------------------------------
# Library tools
# ---------------------------------------------------------------------------

async def _resolve_channel(channel: str):
    """A channel id or (partial) name -> (channel_id, error_text)."""
    if str(channel).isdigit():
        return int(channel), None
    data = await api_post('/api/collections/search', json=dict(kind='channel', search_str=channel))
    matches = data.get('collections') or []
    exact = [i for i in matches if (i.get('name') or '').lower() == channel.lower()]
    if len(exact) == 1:
        return exact[0]['id'], None
    if len(matches) == 1:
        return matches[0]['id'], None
    if not matches:
        return None, f'No channel matches "{channel}". Use list_collections(kind="channel") to see the channels.'
    names = ', '.join(f'{i.get("name")} (ID: {i.get("id")})' for i in matches[:20])
    return None, f'Several channels match "{channel}"; pass one of their IDs as channel: {names}'


@tool
async def search_files(
    query: str | None = None,
    kind: str | None = None,
    channel: str | None = None,
    domain: str | None = None,
    author: str | None = None,
    subject: str | None = None,
    tag_names: list[str] | None = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    deep: bool = False,
) -> str:
    """Search the whole library (videos, archived web pages, documents/ebooks) in one call.

    Args:
        query: Text to search for in titles (and, with deep=True, captions/page text).  Omit to browse
            the newest items.
        kind: Narrow to "video", "archive", or "doc".
        channel: A video channel name (or id); implies kind=video.
        domain: An archived site's domain, e.g. "example.com"; implies kind=archive.
        author: Document author (partial match); implies kind=doc.
        subject: Document subject (partial match); implies kind=doc.
        tag_names: Only items with these tags.
        limit: Maximum results (at most 100).
        offset: Pagination offset.
        deep: Also search inside captions, page text and descriptions.  Slower on a Raspberry Pi; use
            it when a title search finds nothing.
    """
    limit, offset = _limit(limit), _offset(offset)
    if channel:
        kind = 'video'
    elif domain:
        kind = 'archive'
    elif author or subject:
        kind = 'doc'

    common = dict(search_str=query, tag_names=tag_names, limit=limit, offset=offset, deep=deep)
    if kind == 'video':
        body = dict(common, headline=True)
        if channel:
            channel_id, error = await _resolve_channel(channel)
            if error:
                return error
            body['channel_id'] = channel_id
        data = await api_post('/api/videos/search', json=_clean(body))
    elif kind == 'archive':
        data = await api_post('/api/archive/search', json=_clean(dict(common, domain=domain, headline=True)))
    elif kind == 'doc':
        data = await api_post('/api/docs/search', json=_clean(dict(common, author=author, subject=subject)))
    elif kind:
        return 'Unknown kind; use "video", "archive", or "doc", or omit it to search everything.'
    else:
        data = await api_post('/api/files/search', json=_clean(dict(common, headline=True)))

    file_groups = data.get('file_groups') or []
    for fg in file_groups:
        _remember_kind(fg.get('id'), render.file_group_kind(fg))
    total = (data.get('totals') or {}).get('file_groups')
    return render.render_file_groups(file_groups, total, searched=bool(query))


KINDS = ('video', 'archive', 'doc')
KNOWN_KINDS_MAX = 10_000
# The kind of each item this server has shown.  An item is asked for on the route of its kind first: a WROLPi logs
# an error for every ID asked of a route of another kind.
_known_kinds: dict[int, str] = {}


def _remember_kind(file_group_id: int | None, kind: str | None):
    if file_group_id is None or kind not in KINDS:
        return
    _known_kinds.pop(file_group_id, None)
    _known_kinds[file_group_id] = kind
    while len(_known_kinds) > KNOWN_KINDS_MAX:
        del _known_kinds[next(iter(_known_kinds))]


def _kinds_to_try(file_group_id: int) -> list[str]:
    """Every kind, the kind this item was last seen as first (it is only a guess: IDs can be reused)."""
    known = _known_kinds.get(file_group_id)
    return [known] + [i for i in KINDS if i != known] if known else list(KINDS)


async def _get_detail(file_group_id: int, kind: str | None = None) -> tuple[str | None, dict | None, dict]:
    """Fetch the detail of one item, trying its known kind first, then the others.  Returns (kind, file_group,
    data)."""
    routes = {
        'video': f'/api/videos/{file_group_id}',
        'archive': f'/api/archive/{file_group_id}',
        'doc': f'/api/docs/{file_group_id}',
    }
    kinds = [kind] if kind in routes else _kinds_to_try(file_group_id)
    for k in kinds:
        data = await _get_or_none(routes[k], params={'skip_viewed': 'true'})
        if data and data.get('file_group'):
            _remember_kind(file_group_id, k)
            return k, data['file_group'], data
    return None, None, {}


@tool
async def get_file(file_group_id: int, kind: str | None = None) -> str:
    """Get details about one item of any kind (video, archived page, document) by its ID from search results.

    Args:
        file_group_id: The ID from search results.
        kind: "video", "archive", or "doc" if known (skips guessing).
    """
    found_kind, fg, data = await _get_detail(file_group_id, kind)
    if not fg:
        return f'No video, archived page, or document has ID {file_group_id}. Use search_files to find IDs.'
    item = render.format_file_group(fg, description_length=render.DETAIL_DESCRIPTION_LENGTH, detail=True,
                                    include_url=found_kind == 'archive', doc=data.get('doc'))
    if found_kind == 'doc':
        # None from a WROLPi which does not serve document text yet.
        outline = await _get_or_none(f'/api/docs/{file_group_id}/sections')
        if outline is not None:
            length = render.doc_length(outline)
            item['text'] = f'{length} (read_content)' if length else 'none readable'
    if found_kind == 'archive' and data.get('history'):
        item['history'] = data['history']
    return render.render_item(item)


@tool
async def read_content(file_group_id: int, part: str = 'text', offset: int = 0, section: int | None = None,
                       query: str | None = None, max_chars: int | None = None) -> str:
    """Read what an item says: a video's captions, an archived page's text, or the text of a document or
    ebook (part="text"), or a video's comments (part="comments").  Long content is returned in windows;
    continue the way the result tells you.

    A short document is returned whole.  A long document (PDF, EPUB) returns its outline instead: read it
    from a section, or search inside it with query.

    Args:
        file_group_id: The ID from search results.
        part: "text" (default) or "comments".
        offset: Character offset to continue reading from.  In a document it counts within the section given
            (it is ignored without section, unless the document is a single section).
        section: Documents only: where to start reading, a PDF's page number or an EPUB's section number from
            its outline.  That section and as many of the following as fit are returned.
        query: Documents only: search inside this one document.  Each matching section lists its matching
            passages with the offset to read each from (section and offset).
        max_chars: The most characters of content to return (a smaller window).  Ask for less than the default if
            results reach you cut short.
    """
    if part not in ('text', 'comments'):
        return 'part must be "text" or "comments".'

    window = render.window_chars(max_chars)
    if part == 'comments':
        data = await _get_or_none(f'/api/videos/{file_group_id}/comments')
        text = render.format_comments((data or {}).get('comments'))
        return page_text(text, offset, window) if text else f'No comments available for item {file_group_id}.'

    if query or section is not None:
        return await _read_doc(file_group_id, section, offset, query, window)

    readers = dict(video=_read_video_text, archive=_read_archive_page, doc=_read_doc_text)
    for kind in _kinds_to_try(file_group_id):
        text = await readers[kind](file_group_id, offset, window)
        if text is not None:
            _remember_kind(file_group_id, kind)
            return text

    return (f'No text available for item {file_group_id}: only videos with captions, archived pages and'
            f' documents can be read. Use get_file for its details and LINK.')


async def _read_video_text(file_group_id: int, offset: int, window: int) -> str | None:
    """The captions of a video, or None when the item is not a video."""
    captions = await _get_or_none(f'/api/videos/{file_group_id}/captions')
    if captions is None:
        return None
    text = render.format_caption_chunks(captions.get('captions'))
    if text:
        return page_text(text, offset, window)
    return f'Video {file_group_id} has no captions. Try get_file for its details, or part="comments".'


async def _read_archive_page(file_group_id: int, offset: int, window: int) -> str | None:
    """The text of an archived page, or None when the item is not an archive."""
    archive = await _get_or_none(f'/api/archive/{file_group_id}')
    if not archive or not archive.get('file_group'):
        return None
    text = await _read_archive_text(archive['file_group'])
    if text:
        return page_text(text, offset, window)
    return f'Archived page {file_group_id} has no readable text.'


async def _read_doc_text(file_group_id: int, offset: int, window: int) -> str | None:
    """A short document whole or the outline of a long one, or None when the item is not a document."""
    outline = await _get_or_none(f'/api/docs/{file_group_id}/sections')
    if outline is None:
        return None
    sections = outline.get('sections') or []
    if not sections:
        return (f'Document {file_group_id} has no readable text: it may be scanned images, or too large for'
                f' the WROLPi to have indexed. Use get_file for its details and LINK.')
    if len(sections) == 1:
        # The one section is the document, so an offset into it is an offset into the document.
        return await _read_doc(file_group_id, sections[0]['ordinal'], offset, window=window)
    # An offset counts within a section, so without a section there is nothing for it to continue.
    if (outline.get('total_size') or 0) > window:
        return render.render_doc_outline(file_group_id, outline)
    return await _read_doc(file_group_id, sections[0]['ordinal'], window=window)


# The sections a search inside a document returns, and the passages of each.  A document which is one section
# shows all the passages of it which are returned.
DOC_SEARCH_LIMIT = 10
DOC_SEARCH_MATCHES_LIMIT = 15


async def _read_doc(file_group_id: int, section: int | None, offset: int = 0, query: str | None = None,
                    window: int = render.MAX_CONTENT_CHARS) -> str:
    """Read a document from a section, or search inside it."""
    not_a_doc = (f'No document has ID {file_group_id}: section and query are only for documents.'
                 f' Use search_files to find IDs.')
    # A WROLPi answers 400 for an ID which is not a document; 404 means it does not have these routes.
    no_routes = (f'This WROLPi does not serve the text of documents (it needs an upgrade). Use get_file for the'
                 f' details and LINK of item {file_group_id}.')
    offset = _offset(offset)
    try:
        if query:
            data = await api_post(f'/api/docs/{file_group_id}/sections/search',
                                  json=dict(search_str=query, limit=DOC_SEARCH_LIMIT,
                                            matches_limit=DOC_SEARCH_MATCHES_LIMIT))
            return render.render_doc_search(file_group_id, query, data)
        # A section is continued alone; otherwise as many whole sections as fit in one window.
        max_size = 1 if offset else window
        data = await api_get(f'/api/docs/{file_group_id}/sections/{section}', params=dict(max_size=max_size))
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 400:
            return not_a_doc
        if e.response.status_code == 404:
            return no_routes
        raise
    if not data.get('sections'):
        return (f'No section {section} or later in document {file_group_id}. Call read_content without section'
                f' to see what it has.')
    return render.render_doc_sections(file_group_id, data, offset, window)


async def _read_archive_text(fg: dict) -> str | None:
    """The readable text of an archive: the readability text file, else the singlefile HTML stripped."""
    directory = (fg.get('directory') or '').rstrip('/')
    data = fg.get('data') or {}

    def path_of(name):
        if not name:
            return None
        return f'{directory}/{name}' if directory and '/' not in name else name

    if path := path_of(data.get('readability_txt_path')):
        try:
            return await api_get_text(render.media_url(path))
        except httpx.HTTPStatusError:
            pass
    if path := path_of(data.get('singlefile_path')) or fg.get('primary_path'):
        try:
            return render.html_to_text(await api_get_text(render.media_url(path)))
        except httpx.HTTPStatusError:
            pass
    return None


# ---------------------------------------------------------------------------
# Zim tools
# ---------------------------------------------------------------------------

@tool
async def search_zim(
    query: str,
    zim_id: int | None = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
) -> str:
    """Search the Zim encyclopedias (Wikipedia, Wiktionary, etc.).

    Without zim_id this searches the Zims that have "search by default" enabled; pass a zim_id
    (from list_zim_files) to search one specific Zim.  Read a result with get_zim_entry.

    Args:
        query: Text to search for.
        zim_id: ID of one Zim file to search; omit to search the default Zims.
        limit: Maximum results (per Zim when searching several).
        offset: Pagination offset.
    """
    body = dict(search_str=query, limit=_limit(limit), offset=_offset(offset))
    try:
        if zim_id is not None:
            data = await api_post(f'/api/zim/search/{zim_id}', json=body)
            zim = data.get('zim') or {}
            zim.setdefault('id', zim_id)
            results = [zim]
        else:
            data = await api_post('/api/zim/search', json=body)
            results = data.get('zims') or []
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            return f'Zim ID {zim_id} not found. Use list_zim_files to find valid Zim IDs.'
        raise
    return render.render_zim_search(results)


@tool
async def get_zim_entry(zim_id: int, entry_path: str, offset: int = 0) -> str:
    """Read a specific article/entry from a Zim file (e.g. a Wikipedia article) as plain text.

    Use search_zim first to find entry paths.

    Args:
        zim_id: ID of the Zim file.
        entry_path: Path to the entry within the Zim file (from search results).
        offset: Character offset to continue reading from.
    """
    link = render.zim_entry_link(zim_id, entry_path)
    try:
        html = await api_get_text(link)
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            return f'Zim ID {zim_id} has no entry "{entry_path}". Use search_zim to find entry paths.'
        raise
    text = render.html_to_text(html)
    return f'LINK: {absolute_link(link)}\n\n{page_text(text, offset)}'


@tool
async def list_zim_files() -> str:
    """List all available Zim encyclopedias (Wikipedia, Wiktionary, etc.).

    Returns Zim IDs needed for search_zim and get_zim_entry.
    """
    data = await api_get('/api/zim/')
    zims = data.get('zims') or []
    if not zims:
        return 'No Zim files found.'
    lines = []
    for zim in zims:
        metadata = zim.get('metadata') or {}
        parts = [
            f'ID: {zim.get("id")} | {metadata.get("title") or zim.get("path") or "Unknown"}',
            f'  Creator: {metadata.get("creator") or "Unknown"}',
            f'  Description: {metadata.get("description") or "N/A"}',
            f'  Size: {render.format_size(zim.get("size"))}',
            f'  Searched by default: {"yes" if zim.get("auto_search") else "no"}',
        ]
        lines.append('\n'.join(parts))
    return '\n\n'.join(lines)


# ---------------------------------------------------------------------------
# Browsing / listing tools
# ---------------------------------------------------------------------------

@tool
async def list_collections(
    kind: str | None = None,
    query: str | None = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
) -> str:
    """List collections (video channels, archived domains, playlists, document authors and subjects)
    in the library, paged.

    Args:
        kind: Filter by collection kind: "channel", "domain", "playlist", "author", "subject", or None for all.
        query: Match collection names containing this text.
        limit: Maximum results.
        offset: Pagination offset (from a previous listing's "next offset").
    """
    limit, offset = _limit(limit), _offset(offset)
    data = await api_post('/api/collections/search', json=_clean(dict(kind=kind, search_str=query)))
    collections = data.get('collections') or []
    total = len(collections)
    collections = collections[offset:offset + limit]
    if not collections:
        return 'No collections found.'
    lines = []
    for collection in collections:
        parts = [f'ID: {collection.get("id")} | {collection.get("name") or "Unnamed"} ({collection.get("kind") or "?"})']
        if collection.get('directory'):
            parts.append(f'  Directory: {collection["directory"]}')
        if collection.get('item_count'):
            parts.append(f'  Items: {collection["item_count"]}')
        if collection.get('description'):
            parts.append(f'  Description: {render.truncate(collection["description"], 200)}')
        lines.append('\n'.join(parts))
    lines.append(f'\nTotal: {total}')
    if offset + limit < total:
        lines.append(f'More available: call list_collections again with offset={offset + limit}')
    return '\n\n'.join(lines)


@tool
async def list_files(path: str = '', offset: int = 0) -> str:
    """List the directories and files inside one directory of the WROLPi media directory.

    Use this to explore how the library is organized on disk (e.g. "videos/", "archive/", a channel's
    directory).  Directories are listed first, then files.  Every entry's relative path can be passed
    back to list_files to descend.  Large directories are paged; call again with the returned offset.

    Args:
        path: Directory relative to the media directory (e.g. "videos/SomeChannel").  Empty for the top level.
        offset: Number of entries to skip (from a previous listing's "next offset").
    """
    path = path.strip('/')
    offset = _offset(offset)
    try:
        data = await api_post('/api/files/', json=dict(directories=[path] if path else []))
    except httpx.HTTPStatusError as e:
        # WROLPi answers 500 for a directory that does not exist.
        if e.response.status_code in (400, 404, 500):
            return f'No such directory: {path or "/"}'
        raise

    # The response is the whole tree down to the requested directory; walk to it.
    tree = data.get('files') or {}
    for name in [i for i in path.split('/') if i]:
        node = tree.get(f'{name}/')
        if not isinstance(node, dict):
            return f'No such directory: {path}'
        tree = node.get('children') or {}

    directories = sorted(k for k in tree if k.endswith('/'))
    files = sorted(k for k in tree if not k.endswith('/'))
    entries = [('dir', k) for k in directories] + [('file', k) for k in files]
    total = len(entries)
    window = entries[offset:offset + LIST_PAGE_SIZE]

    lines = [f'Directory: {path or "/"}']
    for kind, name in window:
        node = tree[name]
        if kind == 'dir':
            lines.append(f'  [dir]  {node.get("path") or name}')
        else:
            size = render.format_size(node.get('size'))
            lines.append(f'  [file] {node.get("path") or name}  ({node.get("mimetype") or "unknown"}, {size})')
    if not window:
        lines.append('  (empty)')
    lines.append(f'\nTotal entries: {total}')
    if offset + LIST_PAGE_SIZE < total:
        lines.append(f'More entries available: call list_files again with offset={offset + LIST_PAGE_SIZE}')
    return '\n'.join(lines)


@tool
async def read_file(path: str, offset: int = 0) -> str:
    """Read a plain-text file from the media directory by its relative path (from list_files).

    Args:
        path: File path relative to the media directory, e.g. "notes/todo.txt".  Text files only.
        offset: Character offset to continue reading from.
    """
    path = path.strip('/')
    try:
        info = (await api_post('/api/files/file', json=dict(file=path, skip_tracking=True))).get('file') or {}
    except httpx.HTTPStatusError as e:
        if e.response.status_code in (400, 404):
            return f'Could not read {path}: no such file'
        raise
    mimetype = info.get('mimetype') or ''
    if not (mimetype.startswith('text/') or mimetype in ('application/json', 'application/xml',
                                                          'application/x-yaml', 'application/yaml')):
        return f'Could not read {path}: not a text file ({mimetype or "unknown type"})'
    if (info.get('size') or 0) > MAX_TEXT_FILE_SIZE:
        return f'Could not read {path}: the file is too large ({render.format_size(info.get("size"))})'
    text = await api_get_text(render.media_url(path))
    return page_text(text, offset) if text else f'{path} is empty.'


@tool
async def list_tags() -> str:
    """List every tag in the library with how many files, Zim entries, channels, and domains carry it.

    Tag names can be passed as tag_names to the search tools.  Users tag what they care about, so this
    is a good map of their interests.  Also returns the most recently used tag names.
    """
    data = await api_get('/api/tag')
    tags = data.get('tags') or []
    if not tags:
        return 'No tags found.'
    lines = []
    for tag in tags:
        counts = ', '.join(f'{tag.get(key, 0)} {label}' for key, label in (
            ('file_group_count', 'files'), ('zim_entry_count', 'zim entries'),
            ('channel_count', 'channels'), ('domain_count', 'domains')) if tag.get(key))
        lines.append(f'  {tag.get("name")}' + (f'  ({counts})' if counts else '  (unused)'))
    text = f'Tags ({len(tags)}):\n' + '\n'.join(lines)
    try:
        recent = (await api_get('/api/tag/recent')).get('tag_names') or []
    except httpx.HTTPError:
        recent = []
    if recent:
        text += f'\n\nRecently used: {", ".join(recent)}'
    return text


@tool
async def list_downloads(status: str | None = None, limit: int = DEFAULT_LIMIT) -> str:
    """Read the WROLPi download queue: summary, recurring downloads (channels, feeds), and one-time downloads.

    Use this when the user asks what is downloading, what failed and why, or what is scheduled.
    Downloads cannot be started, stopped, or retried from here.

    Args:
        status: Only show downloads with this status: new, pending, failed, deferred, or complete.
        limit: Maximum recurring and one-time downloads to show (each).
    """
    limit = _limit(limit)
    data = await api_get('/api/download')
    try:
        summary = (await api_get('/api/status')).get('downloads') or {}
    except httpx.HTTPError:
        summary = {}
    lines = ['Summary: ' + (', '.join(f'{k}={v}' for k, v in summary.items()) or 'unavailable')]

    def wanted(download: dict) -> bool:
        return not status or download.get('status') == status

    def render_download(download: dict) -> str:
        parts = [f'  [{download.get("status")}] {download.get("url")}  (ID: {download.get("id")},'
                 f' {download.get("downloader")})']
        if download.get('frequency'):
            parts.append(f'      every {download["frequency"]}s, next: {download.get("next_download") or "unscheduled"}')
        if download.get('destination'):
            parts.append(f'      destination: {download["destination"]}')
        if download.get('tag_names'):
            parts.append(f'      tags: {", ".join(download["tag_names"])}')
        if download.get('error'):
            parts.append(f'      error: {render.truncate(str(download["error"]).strip(), render.DOWNLOAD_ERROR_LENGTH)}')
        return '\n'.join(parts)

    recurring = [i for i in data.get('recurring_downloads') or [] if wanted(i)][:limit]
    once = [i for i in data.get('once_downloads') or [] if wanted(i)][:limit]
    lines.append(f'\nRecurring downloads ({len(recurring)} shown):')
    lines.extend(render_download(i) for i in recurring) if recurring else lines.append('  none')
    lines.append(f'\nOne-time downloads ({len(once)} shown, {data.get("pending_once_downloads", 0)} pending):')
    lines.extend(render_download(i) for i in once) if once else lines.append('  none')
    return '\n'.join(lines)


@tool
async def get_map_overview() -> str:
    """Describe the maps on this WROLPi: downloaded map regions, whether each has a place-search index,
    subscribed regions, and the user's saved pins (with links)."""
    files = (await api_get('/api/map/files')).get('files') or []
    lines = ['Map files:']
    for file in files:
        index = 'searchable' if file.get('has_search_index') else 'no search index'
        lines.append(f'  {file.get("name") or file.get("path")}  ({render.format_size(file.get("size"))}, {index})')
    if not files:
        lines.append('  none')

    try:
        subscriptions = (await api_get('/api/map/subscribe')).get('subscriptions') or []
    except httpx.HTTPError:
        subscriptions = []
    names = [(i.get('name') or i.get('region') or str(i)) if isinstance(i, dict) else str(i) for i in subscriptions]
    lines.append(f'\nSubscribed regions: {", ".join(names) if names else "none"}')

    try:
        pins = (await api_get('/api/map/pins')).get('pins') or []
    except httpx.HTTPError:
        pins = []
    lines.append('\nPins:')
    for pin in pins:
        lines.append(f'  {pin.get("label") or "Unlabeled"}  ({pin.get("lat")}, {pin.get("lon")})'
                     f'  LINK: {absolute_link(render.map_link(pin.get("lat"), pin.get("lon")))}')
    if not pins:
        lines.append('  none')
    return '\n'.join(lines)


@tool
async def search_places(
    query: str,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    lat: float | None = None,
    lon: float | None = None,
) -> str:
    """Find towns, cities, and landmarks by name in the downloaded maps.  Each result links to the WROLPi map.

    Args:
        query: Place name (prefix match), e.g. "Portland".
        limit: Maximum results.
        offset: Pagination offset.
        lat: Latitude to rank nearby places first.
        lon: Longitude to rank nearby places first.
    """
    params = dict(q=query, limit=_limit(limit), offset=_offset(offset))
    if lat is not None and lon is not None:
        params.update(lat=lat, lon=lon)
    data = await api_get('/api/map/search', params=params)
    results = data.get('results') or []
    if not results:
        return 'No places found. The maps may have no search index (see get_map_overview).'
    lines = []
    for i, place in enumerate(results, 1):
        detail = ', '.join(str(place[k]) for k in ('kind', 'kind_detail', 'region') if place.get(k))
        if place.get('population'):
            detail += f', pop. {place["population"]:,}'
        lines.append(f'{i}. {place.get("name")}  ({detail})  at {place.get("lat")}, {place.get("lon")}'
                     f'  LINK: {absolute_link(render.map_link(place.get("lat"), place.get("lon")))}')
    lines.append(f'\nTotal matching: {data.get("total", len(results))}')
    return '\n'.join(lines)


@tool
async def get_statistics() -> str:
    """Get an overview of what content is stored in the WROLPi library.

    Returns counts and sizes for videos, archives, ebooks, Zim files, and other content.
    """
    data = await api_get('/api/statistics')
    return json.dumps(data, indent=2, default=str)


@tool
async def get_inventory(inventory_slug: str | None = None) -> str:
    """List the inventories (emergency supplies, food storage, etc.), or read one in full.

    Args:
        inventory_slug: The slug of one inventory to read with every item; omit to list them all.
    """
    inventories = (await api_get('/api/inventory/')).get('inventories') or []
    if inventory_slug:
        for inventory in inventories:
            if inventory.get('slug') == inventory_slug:
                return json.dumps(inventory, indent=2, default=str)
        return f'No inventory has slug "{inventory_slug}". Call get_inventory without a slug to list them.'
    if not inventories:
        return 'No inventories found.'
    lines = []
    for inventory in inventories:
        parts = [f'Slug: {inventory.get("slug")} | {inventory.get("name") or "Unnamed"}']
        if inventory.get('type'):
            parts.append(f'  Type: {inventory["type"]}')
        parts.append(f'  Items: {len(inventory.get("items") or [])}')
        lines.append('\n'.join(parts))
    lines.append(f'\nLINK: {absolute_link("/inventory")}')
    return '\n\n'.join(lines)


@tool
async def get_status() -> str:
    """Get WROLPi system status (version, mode, download summary, CPU, memory, disks, flags)."""
    data = await api_get('/api/status')
    lean = {k: data[k] for k in STATUS_KEYS if k in data}
    if isinstance(lean.get('version'), str):
        lean['version'] = lean['version'].strip()
    return json.dumps(lean, indent=2, default=str)


# ---------------------------------------------------------------------------
# Database tools (the WROLPi must set `allow_database_query: true` in wrolpi.yaml)
# ---------------------------------------------------------------------------

DATABASE_DISABLED_HINT = ('Database queries are disabled on this WROLPi. To enable them, set '
                          '`allow_database_query: true` in config/wrolpi.yaml in the media directory, then import '
                          'wrolpi.yaml on the WROLPi\'s Configs page (or restart the WROLPi). Until then, use the '
                          'other tools.')
# Rows a query returns by default; more fill a model's context quickly.
DEFAULT_QUERY_LIMIT = 100
MAX_QUERY_LIMIT = 1000


async def _database_request(method, path: str, **kwargs):
    """Call a database endpoint, or return the hint for enabling them when the WROLPi refuses (403)."""
    try:
        return await method(path, **kwargs)
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 403:
            return DATABASE_DISABLED_HINT
        raise


def _sql_cell(value) -> str:
    if value is None:
        return 'NULL'
    return str(value).replace('\\', '\\\\').replace('\n', '\\n').replace('|', '\\|')


@tool
async def get_database_schema() -> str:
    """Describe the WROLPi's SQLite database: every table and view, its columns, and its indexes.

    Call this before query_database.  "a_id INTEGER -> a.id" means the column joins to that table's column; join
    only along these.  Full-text search tables (FTS5) are listed with their definition.
    """
    data = await _database_request(api_get, '/api/db/schema')
    if isinstance(data, str):
        return data
    blocks = []
    for table in data.get('tables') or []:
        lines = [f'{table["name"]} ({table["type"]})']
        for column in table.get('columns') or []:
            flags = ' PRIMARY KEY' if column.get('primary_key') else ''
            flags += ' NOT NULL' if column.get('not_null') else ''
            flags += f' -> {column["references"]}' if column.get('references') else ''
            lines.append(f'  {column["name"]} {column.get("type") or ""}{flags}'.rstrip())
        for index in table.get('indexes') or []:
            unique = ' UNIQUE' if index.get('unique') else ''
            lines.append(f'  index {index["name"]}{unique} ({", ".join(index.get("columns") or [])})')
        if table.get('sql'):
            lines.append(f'  definition: {table["sql"]}')
        blocks.append('\n'.join(lines))
    return '\n\n'.join(blocks) or 'The database has no tables.'


@tool
async def query_database(sql: str, limit: int = DEFAULT_QUERY_LIMIT) -> str:
    """Run one read-only SQL statement against the WROLPi's SQLite database.

    Use SQLite syntax (json_each, FTS5 MATCH, strftime).  Only reads are allowed: SELECT, WITH, and
    introspection PRAGMAs such as table_info.  A query is stopped after a few seconds, so filter and
    aggregate in SQL rather than fetching whole tables.  Call get_database_schema first.  Rows have no
    links: pass a file_group id to get_file for one.

    Args:
        sql: A single SQL statement.
        limit: The most rows to return (1-1000).  Page with LIMIT/OFFSET in the SQL for more.
    """
    try:
        limit = max(1, min(int(limit), MAX_QUERY_LIMIT))
    except (TypeError, ValueError):
        limit = DEFAULT_QUERY_LIMIT
    data = await _database_request(api_post, '/api/db/query', json={'sql': sql, 'limit': limit})
    if isinstance(data, str):
        return data
    columns, rows = data.get('columns') or [], data.get('rows') or []
    if not columns:
        return 'The statement returned no columns.'
    lines = [' | '.join(columns)]
    lines.extend(' | '.join(_sql_cell(i) for i in row) for row in rows)
    footer = f'\n{len(rows)} row(s) in {data.get("elapsed", 0)} s.'
    if data.get('truncated'):
        footer += f' More rows exist: raise limit (max {MAX_QUERY_LIMIT}) or page with LIMIT/OFFSET.'
    return '\n'.join(lines) + footer


# ---------------------------------------------------------------------------
# Upgrade (through the WROLPi Controller, which Caddy serves at /controller)
# ---------------------------------------------------------------------------

UPGRADE_LOG_LINES = 40
# A plain git branch name.  The Controller writes it into an env file, so no whitespace or newlines.
BRANCH_PATTERN = re.compile(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,99}')


def _controller_detail(e: httpx.HTTPStatusError) -> str:
    try:
        return str(e.response.json().get('detail') or '')
    except ValueError:
        return ''


async def _current_branch() -> str | None:
    try:
        return (await api_get('/controller/api/scripts/branch')).get('branch') or None
    except httpx.HTTPStatusError:
        return None


@tool(annotations=CHANGES_WROLPI)
async def upgrade_wrolpi(branch: str | None = None) -> str:
    """Upgrade the WROLPi to the newest code of a git branch, then restart its services.

    Only for a WROLPi installed on a Raspberry Pi or Debian; a Docker WROLPi is upgraded by pulling new images.
    The upgrade runs in the background for several minutes and the WROLPi is unavailable meanwhile: call
    get_upgrade_status to follow it.  Only signed commits are installed.

    Args:
        branch: The git branch to install, e.g. "release" (stable) or "master" (development).  Omit to
            upgrade the branch the WROLPi already runs.
    """
    previous = await _current_branch()
    branch = (branch or previous or 'release').strip()
    if not BRANCH_PATTERN.fullmatch(branch) or '..' in branch:
        return f'"{branch}" is not a branch name. Use letters, digits, ".", "_", "-", and "/", e.g. "release".'
    try:
        await api_post('/controller/api/scripts/upgrade/start', json={'params': {'branch': branch}})
    except httpx.HTTPStatusError as e:
        detail = _controller_detail(e)
        if e.response.status_code == 501:
            return 'This WROLPi runs in Docker, which cannot upgrade itself. Pull new images and restart the containers.'
        if e.response.status_code == 400 and detail:
            return f'The upgrade did not start: {detail}. Call get_upgrade_status to see what is running.'
        raise
    switching = f' (switching from {previous})' if previous and previous != branch else ''
    return (f'Upgrade to branch "{branch}"{switching} started. It takes several minutes and restarts every WROLPi '
            f'service. Call get_upgrade_status in a minute or two to follow it.')


@tool
async def get_upgrade_status(lines: int = UPGRADE_LOG_LINES) -> str:
    """Report whether an upgrade is running, the installed branch and version, and the end of the upgrade log.

    Args:
        lines: How many of the last upgrade log lines to show (1-500).
    """
    try:
        lines = max(1, min(int(lines), 500))
    except (TypeError, ValueError):
        lines = UPGRADE_LOG_LINES
    try:
        status = await api_get('/controller/api/scripts/status')
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 501:
            return 'This WROLPi runs in Docker, which has no upgrade script.'
        raise
    running = status.get('running') and status.get('script_name') == 'upgrade'
    parts = []
    if running:
        parts.append(f'Upgrade RUNNING for {status.get("elapsed_seconds") or 0} s.')
    elif status.get('running'):
        parts.append(f'Another script is running: {status.get("script_name")}.')
    else:
        parts.append('No upgrade is running.')

    branch = await _current_branch()
    try:
        api_status = await api_get('/api/status')
        version = (api_status.get('version') or '').strip()
        parts.append(f'Branch: {branch or "unknown"} | Version: {version} | Commit: {api_status.get("current_commit")}')
    except (httpx.HTTPError, ValueError):
        # The API is down while an upgrade restarts it.
        parts.append(f'Branch: {branch or "unknown"} | The WROLPi API is not answering (normal during an upgrade).')

    output = (await api_get('/controller/api/scripts/upgrade/output', params={'lines': lines})).get('output') or ''
    parts.append(f'Last {lines} upgrade log lines:\n{output.strip() or "(empty)"}')
    return '\n'.join(parts)


# The repo tools are on the full server too.
list_repos, browse_repo, read_repo_file, search_repo = (tool(fn, servers=(mcp, repos_mcp)) for fn in repos.REPO_TOOLS)

# The servers by their HTTP path.
HTTP_SERVERS = {HTTP_PATH: mcp, REPOS_HTTP_PATH: repos_mcp}


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(prog='wrolpi-mcp', description='MCP server for a WROLPi library.')
    parser.add_argument('--transport', choices=('stdio', 'http'), default=TRANSPORT,
                        help='stdio: the MCP client launches this server.  http: serve clients over the network '
                             f'at http://HOST:PORT{HTTP_PATH} (default: WROLPI_MCP_TRANSPORT or stdio)')
    parser.add_argument('--host', default=HTTP_HOST, help='http address to listen on (default: %(default)s)')
    parser.add_argument('--port', type=int, default=HTTP_PORT, help='http port to listen on (default: %(default)s)')
    parser.add_argument('--tools', choices=('all', 'repos'), default=TOOLS,
                        help='stdio: offer every tool, or only the repo tools (for small models).  http serves both: '
                             f'{HTTP_PATH} and {REPOS_HTTP_PATH} (default: WROLPI_MCP_TOOLS or all)')
    args = parser.parse_args(argv)

    if args.transport == 'http':
        logger.info(f'Serving WROLPi {API_BASE_URL} at http://{args.host}:{args.port}{HTTP_PATH} '
                    f'(repo tools only: {REPOS_HTTP_PATH})')
        uvicorn.run(build_app(HTTP_SERVERS), host=args.host, port=args.port, log_level='info', proxy_headers=False)
    else:
        (repos_mcp if args.tools == 'repos' else mcp).run(transport='stdio')


if __name__ == '__main__':
    main()
