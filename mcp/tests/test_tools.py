"""Each tool against mocked WROLPi endpoints: the right endpoint is called with the right body,
and the rendered text carries what a model needs (IDs, links, hints, continuation offsets)."""
import json

import httpx
import pytest
from httpx import Response

from wrolpi_mcp import server
from wrolpi_mcp.config import API_BASE_URL

from .conftest import ARCHIVE_FG, DOC_FG, VIDEO_FG, json_route, text_route

SEARCH_RESULT = {'file_groups': [VIDEO_FG, ARCHIVE_FG], 'totals': {'file_groups': 2}}
EMPTY_RESULT = {'file_groups': [], 'totals': {'file_groups': 0}}


async def test_tool_set():
    """The deliberate tool set: kind-generic library tools plus read-only listings."""
    tools = await server.mcp.list_tools()
    assert {i.name for i in tools} == {
        'search_files', 'get_file', 'read_content',
        'search_zim', 'get_zim_entry', 'list_zim_files',
        'list_collections', 'list_tags', 'list_files', 'read_file',
        'list_downloads', 'get_map_overview', 'search_places',
        'get_statistics', 'get_inventory', 'get_status',
        'get_database_schema', 'query_database',
        'upgrade_wrolpi', 'get_upgrade_status',
        'list_repos', 'browse_repo', 'read_repo_file', 'search_repo',
    }
    # Only the upgrade changes the WROLPi, so MCP clients ask before running it.
    assert {i.name for i in tools if not i.annotations.read_only_hint} == {'upgrade_wrolpi'}


async def test_search_files_global(api):
    route = json_route(api, 'POST', '/api/files/search', SEARCH_RESULT)
    text = await server.search_files(query='rain', tag_names=['water'], limit=5)
    body = json.loads(route.calls.last.request.content)
    assert body == {'search_str': 'rain', 'tag_names': ['water'], 'limit': 5, 'offset': 0, 'headline': True, 'deep': False}
    assert f'LINK: {API_BASE_URL}/videos/11' in text
    assert f'LINK: {API_BASE_URL}/archives/22' in text
    assert text.endswith('Total matching: 2')


async def test_search_files_deep_and_limits(api):
    route = json_route(api, 'POST', '/api/files/search', SEARCH_RESULT)
    await server.search_files(query='rain', deep=True, limit=5000, offset=-3)
    body = json.loads(route.calls.last.request.content)
    assert body['deep'] is True
    assert body['limit'] == server.MAX_LIMIT
    assert body['offset'] == 0


async def test_search_files_empty_hint(api):
    json_route(api, 'POST', '/api/files/search', EMPTY_RESULT)
    assert 'No matches' in await server.search_files(query='xyzzy')
    assert await server.search_files() == 'No results found.'


async def test_search_files_by_kind(api):
    videos = json_route(api, 'POST', '/api/videos/search', SEARCH_RESULT)
    archives = json_route(api, 'POST', '/api/archive/search', SEARCH_RESULT)
    docs = json_route(api, 'POST', '/api/docs/search', SEARCH_RESULT)
    await server.search_files(kind='video', query='a')
    await server.search_files(domain='example.com')
    await server.search_files(author='Smith', subject='Water', query='b')
    assert videos.called and archives.called and docs.called
    assert json.loads(archives.calls.last.request.content)['domain'] == 'example.com'
    assert json.loads(docs.calls.last.request.content) == \
           {'search_str': 'b', 'author': 'Smith', 'subject': 'Water', 'limit': 10, 'offset': 0, 'deep': False}
    assert 'Unknown kind' in await server.search_files(kind='zim')


async def test_search_files_channel_resolution(api):
    channels = json_route(api, 'POST', '/api/collections/search', {'collections': [
        {'id': 3, 'name': 'Example Channel', 'kind': 'channel'},
        {'id': 4, 'name': 'Example Channel Two', 'kind': 'channel'}]})
    videos = json_route(api, 'POST', '/api/videos/search', SEARCH_RESULT)

    # An exact name wins over a longer partial match.
    await server.search_files(channel='example channel', query='rain')
    assert json.loads(channels.calls.last.request.content) == {'kind': 'channel', 'search_str': 'example channel'}
    assert json.loads(videos.calls.last.request.content)['channel_id'] == 3

    # A numeric channel is an id and needs no lookup.
    await server.search_files(channel='4')
    assert json.loads(videos.calls.last.request.content)['channel_id'] == 4
    assert channels.call_count == 1

    # Ambiguous names list the candidates instead of guessing.
    text = await server.search_files(channel='Example')
    assert 'Several channels match' in text and '(ID: 3)' in text and '(ID: 4)' in text

    api.post('/api/collections/search').mock(return_value=Response(200, json={'collections': []}))
    assert 'No channel matches' in await server.search_files(channel='nothing')


async def test_get_file_tries_each_kind(api):
    api.get('/api/videos/22').mock(return_value=Response(404, json={'error': 'no'}))
    json_route(api, 'GET', '/api/archive/22', {'file_group': ARCHIVE_FG, 'history': [
        {'id': 21, 'title': 'Older snapshot', 'published_datetime': '2023-01-01T00:00:00+00:00'}]})
    text = await server.get_file(22)
    assert f'LINK: {API_BASE_URL}/archives/22' in text
    assert 'Source URL: https://example.com/rain' in text
    assert 'Earlier snapshots (1):' in text and '(ID: 21, 2023-01-01)' in text


async def test_get_file_doc_and_missing(api):
    docs = json_route(api, 'GET', '/api/docs/33', {'file_group': DOC_FG, 'doc': {'page_count': 9, 'subject': 'Water'}})
    api.get('/api/docs/33/sections').mock(return_value=Response(404, json={}))
    text = await server.get_file(33, kind='doc')
    assert 'Pages: 9' in text and 'Subject: Water' in text
    assert docs.calls.last.request.url.params['skip_viewed'] == 'true'

    api.get('/api/videos/99').mock(return_value=Response(404, json={}))
    api.get('/api/archive/99').mock(return_value=Response(404, json={}))
    # Docs answer 400 for an unknown id.
    api.get('/api/docs/99').mock(return_value=Response(400, json={}))
    assert 'No video, archived page, or document has ID 99' in await server.get_file(99)


async def test_read_content_captions_paged(api):
    chunks = [{'start_seconds': i, 'text': 'word ' * 20} for i in range(1000)]
    json_route(api, 'GET', '/api/videos/11/captions', {'captions': chunks})
    text = await server.read_content(11)
    assert text.startswith('[Showing characters 0-50,000 of 111,999. Continue with offset=50000.]\n\n[00:00:00] word')
    assert '[Truncated' in text and f'offset={server.render.MAX_CONTENT_CHARS}' in text
    # A call can ask for a smaller window.
    text = await server.read_content(11, max_chars=2_000)
    assert text.startswith('[Showing characters 0-2,000 of 111,999. Continue with offset=2000.]') and len(text) < 2_300
    more = await server.read_content(11, offset=server.render.MAX_CONTENT_CHARS)
    assert not more.startswith('[00:00:00]')

    json_route(api, 'GET', '/api/videos/12/captions', {'captions': None})
    assert 'has no captions' in await server.read_content(12)


async def test_read_content_comments(api):
    json_route(api, 'GET', '/api/videos/11/comments', {'comments': [{'author': 'x', 'text': 'nice', 'parent': 'root'}]})
    assert await server.read_content(11, part='comments') == 'x: nice'
    assert 'part must be' in await server.read_content(11, part='likes')


async def test_read_content_archive_text(api):
    api.get('/api/videos/22/captions').mock(return_value=Response(404, json={}))
    json_route(api, 'GET', '/api/archive/22', {'file_group': ARCHIVE_FG, 'history': []})
    readability = text_route(api, '/media/archive/example.com/2024-01-01-rain.readability.txt', 'Plain text.')
    assert await server.read_content(22) == 'Plain text.'
    assert readability.called

    # Without the readability text the singlefile HTML is stripped.
    api.get('/media/archive/example.com/2024-01-01-rain.readability.txt').mock(return_value=Response(404))
    text_route(api, '/media/archive/example.com/2024-01-01-rain.html', '<html><body><p>From HTML</p></body></html>')
    assert await server.read_content(22) == 'From HTML'

    # Not a video, an archived page or a document (or the WROLPi is too old to serve document text).
    api.get('/api/videos/33/captions').mock(return_value=Response(404, json={}))
    api.get('/api/archive/33').mock(return_value=Response(404, json={}))
    api.get('/api/docs/33/sections').mock(return_value=Response(404, json={}))
    assert 'only videos with captions, archived pages and documents' in await server.read_content(33)


def _not_video_or_archive(api, file_group_id: int):
    api.get(f'/api/videos/{file_group_id}/captions').mock(return_value=Response(404, json={}))
    api.get(f'/api/archive/{file_group_id}').mock(return_value=Response(404, json={}))


def _section(ordinal: int, content: str, label: str = None, kind: str = 'pdf_page') -> dict:
    label = label or (f'Page {ordinal}' if kind == 'pdf_page' else None)
    return {'ordinal': ordinal, 'label': label, 'kind': kind, 'size': len(content), 'content': content}


def _outline(*sections: dict) -> dict:
    sections = [{k: v for k, v in i.items() if k != 'content'} for i in sections]
    return {'sections': sections, 'total_size': sum(i['size'] for i in sections)}


async def test_read_content_short_doc(api):
    """A document which fits in one window is returned whole by the first call."""
    _not_video_or_archive(api, 33)
    pages = [_section(1, 'First page.'), _section(2, 'Second page.')]
    json_route(api, 'GET', '/api/docs/33/sections', _outline(*pages))
    read = json_route(api, 'GET', '/api/docs/33/sections/1', {'sections': pages, 'next_ordinal': None})

    text = await server.read_content(33)
    assert text == '--- Page 1 ---\nFirst page.\n\n--- Page 2 ---\nSecond page.\n\n[End of the document.]'
    assert read.calls.last.request.url.params['max_size'] == str(server.render.MAX_CONTENT_CHARS)

    # An offset counts within a section: without a section the document is still returned whole.
    assert await server.read_content(33, offset=5) == text
    assert read.calls.last.request.url.params['max_size'] == str(server.render.MAX_CONTENT_CHARS)


async def test_read_content_asks_only_the_route_of_a_known_kind(api):
    """An item this server has shown is read on the route of its kind: a WROLPi logs an error for an ID asked of
    the route of another kind."""
    videos = api.get(url__regex=r'/api/videos/\d+(/captions)?$').mock(return_value=Response(404, json={}))
    archives = api.get(url__regex=r'/api/archive/\d+$').mock(return_value=Response(404, json={}))
    json_route(api, 'POST', '/api/files/search', {'file_groups': [DOC_FG], 'totals': {'file_groups': 1}})
    pages = [_section(1, 'First page.')]
    json_route(api, 'GET', '/api/docs/33/sections', _outline(*pages))
    json_route(api, 'GET', '/api/docs/33/sections/1', {'sections': pages, 'next_ordinal': None})
    json_route(api, 'GET', '/api/docs/33', {'file_group': DOC_FG, 'doc': {}})

    await server.search_files(query='water')
    assert 'First page.' in await server.read_content(33)
    assert 'Water Storage Guide' in await server.get_file(33)
    assert not videos.called and not archives.called

    # An item which was not shown is found by trying each kind, and then remembered.
    json_route(api, 'GET', '/api/docs/34/sections', _outline(*pages))
    json_route(api, 'GET', '/api/docs/34/sections/1', {'sections': pages, 'next_ordinal': None})
    assert 'First page.' in await server.read_content(34)
    assert videos.call_count == 1 and archives.call_count == 1
    assert 'First page.' in await server.read_content(34)
    assert videos.call_count == 1 and archives.call_count == 1


async def test_read_content_known_kind_is_only_a_guess(api):
    """An ID can be another item later (a WROLPi's database was replaced): the other kinds are still tried."""
    server._remember_kind(11, 'doc')
    api.get('/api/docs/11/sections').mock(return_value=Response(400, json={}))
    json_route(api, 'GET', '/api/videos/11/captions', {'captions': [{'start': 0, 'text': 'hello there'}]})
    assert 'hello there' in await server.read_content(11)
    assert server._known_kinds[11] == 'video'


async def test_read_content_long_doc_outline(api):
    """A long document is not read by the first call: its outline says what there is to read, and how."""
    _not_video_or_archive(api, 44)
    big = 'x' * 40_000
    json_route(api, 'GET', '/api/docs/44/sections', _outline(
        _section(0, 'cover', 'Cover', 'epub_spine'),
        _section(1, big, 'Chapter 1', 'epub_spine'),
        # A chapter which the EPUB split into several files is one line.
        _section(2, big, 'Chapter 2', 'epub_spine'),
        _section(3, big, 'Chapter 2', 'epub_spine'),
        _section(4, 'the end', None, 'epub_spine'),
    ))
    text = await server.read_content(44)
    assert '5 sections, 120,012 characters' in text
    assert 'section=0: Cover (5 characters)' in text
    assert 'section=1: Chapter 1 (40,000 characters)' in text
    # `section` takes one number, so a range is not written as one.
    assert 'Sections 2-3 (section=2): Chapter 2 (80,000 characters)' in text
    assert 'section=4: Untitled (7 characters)' in text
    assert 'read_content(file_group_id=44, section=' in text and 'query=' in text
    # An offset without a section does not skip the outline.
    assert await server.read_content(44, offset=100) == text

    # The pages of a PDF are not listed one by one.
    _not_video_or_archive(api, 33)
    json_route(api, 'GET', '/api/docs/33/sections', _outline(
        *[_section(i, 'y' * 1000) for i in list(range(1, 4)) + list(range(5, 101))]))
    text = await server.read_content(33)
    assert '99 pages with text, 99,000 characters' in text
    assert 'Pages with text: 1-3, 5-100' in text
    assert 'Page 7' not in text
    assert 'section=<page number>' in text

    # A scanned PDF.
    _not_video_or_archive(api, 55)
    json_route(api, 'GET', '/api/docs/55/sections', {'sections': [], 'total_size': 0})
    assert 'has no readable text' in await server.read_content(55)


async def test_read_content_doc_section(api):
    """Reading from a section returns whole sections, and says where to continue."""
    pages = [_section(7, 'Seven.'), _section(8, 'Eight.')]
    read = json_route(api, 'GET', '/api/docs/33/sections/7', {'sections': pages, 'next_ordinal': 10})
    text = await server.read_content(33, section=7)
    # How to continue is said before the text too: a client may cut the end of a long result.
    more = '[Pages 7-8. Continue with read_content(file_group_id=33, section=10).]'
    assert text == f'{more}\n\n--- Page 7 ---\nSeven.\n\n--- Page 8 ---\nEight.\n\n{more}'
    assert read.calls.last.request.url.params['max_size'] == str(server.render.MAX_CONTENT_CHARS)

    chapters = [_section(2, 'Two.', 'Chapter 2', 'epub_spine'), _section(3, 'Three.', None, 'epub_spine')]
    json_route(api, 'GET', '/api/docs/44/sections/2', {'sections': chapters, 'next_ordinal': None})
    assert await server.read_content(44, section=2) == \
           '--- Section 2: Chapter 2 ---\nTwo.\n\n--- Section 3 ---\nThree.\n\n[End of the document.]'

    json_route(api, 'GET', '/api/docs/33/sections/500', {'sections': [], 'next_ordinal': None})
    assert 'No section 500 or later' in await server.read_content(33, section=500)

    api.get('/api/docs/99/sections/1').mock(return_value=Response(400, json={}))
    assert 'No document has ID 99' in await server.read_content(99, section=1)

    # An older WROLPi does not have the route: the ID may well be a document.
    api.get('/api/docs/98/sections/1').mock(return_value=Response(404, json={}))
    text = await server.read_content(98, section=1)
    assert 'No document has ID' not in text
    assert 'does not serve the text of documents' in text and 'get_file' in text


async def test_read_content_doc_many_short_sections(api):
    """The headers of many short pages do not make a read longer than one window: the rest is left for the next
    read, which continues at the first page not shown."""
    size = server.render.MAX_CONTENT_CHARS
    pages = [_section(i, 'y' * 10) for i in range(1, size // 10 + 1)]
    json_route(api, 'GET', '/api/docs/33/sections/1', {'sections': pages, 'next_ordinal': None})
    text = await server.read_content(33, section=1)
    assert len(text) < size + 200
    assert '[End of the document.]' not in text
    last = int(text.rsplit('--- Page ', 1)[1].split(' ')[0])
    assert 1 < last < len(pages)
    more = f'[Pages 1-{last}. Continue with read_content(file_group_id=33, section={last + 1}).]'
    assert text.startswith(more) and text.endswith(more)


async def test_read_content_doc_section_larger_than_a_window(api):
    """A section which does not fit in one window is continued with an offset into that section."""
    size = server.render.MAX_CONTENT_CHARS
    chapter = _section(5, 'a' * size + 'b' * 10, 'Chapter 1', 'epub_spine')
    read = json_route(api, 'GET', '/api/docs/44/sections/5', {'sections': [chapter], 'next_ordinal': 6})

    text = await server.read_content(44, section=5)
    # Where the window is and how to continue come first: a client may cut the end of a long result.
    assert text.startswith(f'[Showing characters 0-50,000 of the 50,010 of section 5. Continue with'
                           f' read_content(file_group_id=44, section=5, offset={size}).]\n\n'
                           f'--- Section 5: Chapter 1 ---\naaa')
    assert 'bbb' not in text
    assert text.endswith(f'Continue with read_content(file_group_id=44, section=5, offset={size}).]')

    text = await server.read_content(44, section=5, offset=size)
    assert text.startswith('[Showing characters 50,000-50,010 of the 50,010 of section 5.]\n\nbbbbbbbbbb\n')

    # A call can ask for a smaller window, anywhere in the section.
    text = await server.read_content(44, section=5, offset=3_000, max_chars=2_000)
    assert text.startswith('[Showing characters 3,000-5,000 of the 50,010 of section 5. Continue with'
                           ' read_content(file_group_id=44, section=5, offset=5000).]\n\naaa')
    assert text.count('a') < 2_100
    await server.read_content(44, section=5, max_chars=2_000)
    assert read.calls.last.request.url.params['max_size'] == '2000'
    text = await server.read_content(44, section=5, offset=size)
    assert text.endswith('[End of section 5. Continue with read_content(file_group_id=44, section=6).]')
    # Only the one section is fetched to continue it.
    assert read.calls.last.request.url.params['max_size'] == '1'


async def test_read_content_doc_without_sections(api):
    """A document which the WROLPi did not split (DOCX, ODT) is read as its indexed text."""
    _not_video_or_archive(api, 66)
    letter = _section(0, 'Dear reader.', None, 'text')
    json_route(api, 'GET', '/api/docs/66/sections', _outline(letter))
    json_route(api, 'GET', '/api/docs/66/sections/0', {'sections': [letter], 'next_ordinal': None})
    assert await server.read_content(66) == 'Dear reader.\n\n[End of the document.]'

    # A long one has nothing to outline: it is read a window at a time, by an offset into the document.
    size = server.render.MAX_CONTENT_CHARS
    _not_video_or_archive(api, 67)
    report = _section(0, 'a' * size + 'b' * 10, None, 'text')
    json_route(api, 'GET', '/api/docs/67/sections', _outline(report))
    json_route(api, 'GET', '/api/docs/67/sections/0', {'sections': [report], 'next_ordinal': None})
    text = await server.read_content(67)
    assert '.]\n\naaa' in text and 'too long to read at once' not in text
    assert f'read_content(file_group_id=67, section=0, offset={size})' in text
    assert '\n\nbbbbbbbbbb\n' in await server.read_content(67, offset=size)


async def test_read_content_doc_query(api):
    """A query searches inside one document and points at the sections to read."""
    search = json_route(api, 'POST', '/api/docs/33/sections/search', {'totals': {'sections': 31}, 'sections': [
        {'ordinal': 212, 'label': 'Page 212', 'kind': 'pdf_page',
         'snippet': '…store [[WROLPI_HL]]water[[/WROLPI_HL]] in\nfood-grade   barrels…'},
        {'ordinal': 3, 'label': 'Chapter 1', 'kind': 'epub_spine', 'snippet': 'clean [[WROLPI_HL]]water[[/WROLPI_HL]]'},
    ]})
    text = await server.read_content(33, query='water')
    assert json.loads(search.calls.last.request.content) == {
        'search_str': 'water', 'limit': server.DOC_SEARCH_LIMIT, 'matches_limit': server.DOC_SEARCH_MATCHES_LIMIT}
    assert '2 of 31 matching sections' in text
    assert '- section=212 (Page 212): …store **water** in food-grade barrels…' in text
    assert '- section=3 (Chapter 1): clean **water**' in text
    assert 'read_content(file_group_id=33, section=' in text

    json_route(api, 'POST', '/api/docs/33/sections/search', {'totals': {'sections': 0}, 'sections': []})
    text = await server.read_content(33, query='xyzzy')
    assert 'No section of document 33 matches' in text and 'can be searched' not in text

    api.post('/api/docs/99/sections/search').mock(return_value=Response(400, json={}))
    text = await server.read_content(99, query='water')
    assert 'No document has ID 99' in text and 'PDF' not in text

    api.post('/api/docs/98/sections/search').mock(return_value=Response(404, json={}))
    assert 'does not serve the text of documents' in await server.read_content(98, query='water')


async def test_get_file_doc_length(api):
    """A document's details say how much there is to read."""
    json_route(api, 'GET', '/api/docs/33', {'file_group': DOC_FG, 'doc': {'page_count': 9}})
    json_route(api, 'GET', '/api/docs/33/sections', _outline(_section(1, 'a' * 1500), _section(2, 'b' * 500)))
    text = await server.get_file(33, kind='doc')
    assert 'Text: 2 pages with text, 2,000 characters (read_content)' in text

    # A WROLPi which does not serve document text yet.
    api.get('/api/docs/33/sections').mock(return_value=Response(404, json={}))
    assert 'Text:' not in await server.get_file(33, kind='doc')


async def test_search_files_doc_section_hint(api):
    """A deep search says which section of a document matched, so it can be read directly."""
    hit = dict(DOC_FG, section_hint={'kind': 'pdf_page', 'ordinal': 12, 'label': 'Page 12',
                                     'snippet': 'a [[WROLPI_HL]]cistern[[/WROLPI_HL]]'})
    json_route(api, 'POST', '/api/files/search', {'file_groups': [hit], 'totals': {'file_groups': 1}})
    text = await server.search_files(query='cistern', deep=True)
    assert 'Best match: section=12 (Page 12): a **cistern**' in text


async def test_zim_tools(api):
    json_route(api, 'GET', '/api/zim/', {'zims': [
        {'id': 5, 'path': 'zims/wikipedia.zim', 'size': 3 * 1024 ** 3, 'auto_search': True,
         'metadata': {'title': 'Wikipedia', 'creator': 'Kiwix', 'description': 'All of it'}}]})
    text = await server.list_zim_files()
    assert 'ID: 5 | Wikipedia' in text and 'Size: 3.00 GB' in text and 'Searched by default: yes' in text

    search_all = json_route(api, 'POST', '/api/zim/search', {'zims': [
        {'id': 5, 'metadata': {'title': 'Wikipedia'}, 'estimate': 1,
         'search': [{'zim_id': 5, 'path': 'A/Rain', 'title': 'Rain', 'headline': 'wet'}]}]})
    text = await server.search_zim('rain', limit=3)
    assert json.loads(search_all.calls.last.request.content) == {'search_str': 'rain', 'limit': 3, 'offset': 0}
    assert f'LINK: {API_BASE_URL}/api/zim/5/entry/A/Rain' in text

    json_route(api, 'POST', '/api/zim/search/5', {'zim': {
        'metadata': {'title': 'Wikipedia'}, 'estimate': 1,
        'search': [{'path': 'A/Rain', 'title': 'Rain'}]}})
    assert 'Zim ID: 5 | Path: A/Rain' in await server.search_zim('rain', zim_id=5)
    api.post('/api/zim/search/6').mock(return_value=Response(404, json={}))
    assert 'Zim ID 6 not found' in await server.search_zim('rain', zim_id=6)

    text_route(api, '/api/zim/5/entry/A/Rain%20water', '<html><body><h1>Rain water</h1><p>Falls.</p></body></html>')
    text = await server.get_zim_entry(5, 'A/Rain water')
    assert text == f'LINK: {API_BASE_URL}/api/zim/5/entry/A/Rain%20water\n\nRain water\nFalls.'
    api.get('/api/zim/5/entry/nope').mock(return_value=Response(404))
    assert 'has no entry' in await server.get_zim_entry(5, 'nope')


async def test_list_collections_paged(api):
    collections = [{'id': i, 'name': f'Channel {i}', 'kind': 'channel', 'directory': f'videos/c{i}',
                    'item_count': i} for i in range(1, 6)]
    route = json_route(api, 'POST', '/api/collections/search', {'collections': collections})
    text = await server.list_collections(kind='channel', query='Chan', limit=2)
    assert json.loads(route.calls.last.request.content) == {'kind': 'channel', 'search_str': 'Chan'}
    assert 'ID: 1 | Channel 1 (channel)' in text and 'ID: 3' not in text
    assert 'Total: 5' in text and 'offset=2' in text
    text = await server.list_collections(kind='channel', limit=2, offset=4)
    assert 'ID: 5' in text and 'More available' not in text
    api.post('/api/collections/search').mock(return_value=Response(200, json={'collections': []}))
    assert await server.list_collections() == 'No collections found.'


async def test_list_tags(api):
    json_route(api, 'GET', '/api/tag', {'tags': [
        {'name': 'water', 'file_group_count': 3, 'zim_entry_count': 0, 'channel_count': 1, 'domain_count': 0},
        {'name': 'unused', 'file_group_count': 0}]})
    json_route(api, 'GET', '/api/tag/recent', {'tag_names': ['water']})
    text = await server.list_tags()
    assert 'Tags (2):' in text
    assert '  water  (3 files, 1 channels)' in text
    assert '  unused  (unused)' in text
    assert text.endswith('Recently used: water')


async def test_list_files_walks_tree(api):
    tree = {'files': {
        'videos/': {'path': 'videos/', 'children': {
            'Example Channel/': {'path': 'videos/Example Channel/', 'children': {
                'rain.mp4': {'path': 'videos/Example Channel/rain.mp4', 'size': 2 * 1024 ** 2, 'mimetype': 'video/mp4'},
                'notes.txt': {'path': 'videos/Example Channel/notes.txt', 'size': 12, 'mimetype': 'text/plain'},
                'sub/': {'path': 'videos/Example Channel/sub/'},
            }},
        }},
        'archive/': {'path': 'archive/'},
        'readme.txt': {'path': 'readme.txt', 'size': 5, 'mimetype': 'text/plain'},
    }}
    route = json_route(api, 'POST', '/api/files/', tree)
    text = await server.list_files('videos/Example Channel/')
    assert json.loads(route.calls.last.request.content) == {'directories': ['videos/Example Channel']}
    lines = text.splitlines()
    assert lines[0] == 'Directory: videos/Example Channel'
    assert lines[1] == '  [dir]  videos/Example Channel/sub/'
    assert '  [file] videes' not in text
    assert '  [file] videos/Example Channel/notes.txt  (text/plain, 12 B)' in text
    assert '  [file] videos/Example Channel/rain.mp4  (video/mp4, 2.0 MB)' in text
    assert 'Total entries: 3' in text

    top = await server.list_files()
    assert json.loads(route.calls.last.request.content) == {'directories': []}
    assert top.splitlines()[1:3] == ['  [dir]  archive/', '  [dir]  videos/']
    assert 'No such directory: videos/nope' == await server.list_files('videos/nope')
    api.post('/api/files/').mock(return_value=Response(500, json={}))
    assert 'No such directory' in await server.list_files('nope')


async def test_list_files_paged(api):
    children = {f'f{i:03d}.txt': {'path': f'd/f{i:03d}.txt', 'size': 1, 'mimetype': 'text/plain'} for i in range(150)}
    json_route(api, 'POST', '/api/files/', {'files': {'d/': {'path': 'd/', 'children': children}}})
    text = await server.list_files('d')
    assert 'f099.txt' in text and 'f100.txt' not in text
    assert f'offset={server.LIST_PAGE_SIZE}' in text
    text = await server.list_files('d', offset=100)
    assert 'f100.txt' in text and 'More entries' not in text


async def test_read_file(api):
    info = json_route(api, 'POST', '/api/files/file', {'file': {'path': 'notes/a b.txt', 'size': 5, 'mimetype': 'text/plain'}})
    text_route(api, '/media/notes/a%20b.txt', 'hello')
    assert await server.read_file('/notes/a b.txt') == 'hello'
    assert json.loads(info.calls.last.request.content) == {'file': 'notes/a b.txt', 'skip_tracking': True}

    json_route(api, 'POST', '/api/files/file', {'file': {'mimetype': 'video/mp4', 'size': 5}})
    assert 'not a text file' in await server.read_file('v.mp4')
    json_route(api, 'POST', '/api/files/file', {'file': {'mimetype': 'text/plain', 'size': server.MAX_TEXT_FILE_SIZE + 1}})
    assert 'too large' in await server.read_file('big.txt')
    api.post('/api/files/file').mock(return_value=Response(404, json={}))
    assert 'no such file' in await server.read_file('nope.txt')


async def test_list_downloads(api):
    json_route(api, 'GET', '/api/download', {
        'recurring_downloads': [
            {'id': 1, 'url': 'https://example.com/feed', 'status': 'complete', 'downloader': 'rss',
             'frequency': 3600, 'next_download': '2026-01-01T00:00:00+00:00', 'destination': 'videos/x',
             'tag_names': ['water']},
            {'id': 2, 'url': 'https://example.com/other', 'status': 'failed', 'downloader': 'rss',
             'frequency': 3600, 'error': 'Traceback ' + 'x' * 1000}],
        'once_downloads': [{'id': 3, 'url': 'https://example.com/v', 'status': 'pending', 'downloader': 'video'}],
        'pending_once_downloads': 1})
    json_route(api, 'GET', '/api/status', {'downloads': {'pending': 1, 'recurring': 2}})
    text = await server.list_downloads()
    assert text.startswith('Summary: pending=1, recurring=2')
    assert 'every 3600s, next: 2026-01-01T00:00:00+00:00' in text
    assert 'tags: water' in text
    assert 'One-time downloads (1 shown, 1 pending)' in text
    error_line = next(i for i in text.splitlines() if 'error:' in i)
    assert len(error_line) < server.render.DOWNLOAD_ERROR_LENGTH + 20

    text = await server.list_downloads(status='failed')
    assert '(ID: 2,' in text and '(ID: 1,' not in text and '(ID: 3,' not in text


async def test_map_tools(api):
    json_route(api, 'GET', '/api/map/files', {'files': [
        {'name': 'region.pmtiles', 'size': 1024 ** 3, 'has_search_index': True}]})
    json_route(api, 'GET', '/api/map/subscribe', {'subscriptions': [{'name': 'Utah'}]})
    json_route(api, 'GET', '/api/map/pins', {'pins': [{'label': 'Home', 'lat': 1.5, 'lon': -2.5}]})
    text = await server.get_map_overview()
    assert '  region.pmtiles  (1.00 GB, searchable)' in text
    assert 'Subscribed regions: Utah' in text
    assert f'  Home  (1.5, -2.5)  LINK: {API_BASE_URL}/map?lat=1.5&lon=-2.5&z=12' in text

    search = json_route(api, 'GET', '/api/map/search', {'results': [
        {'name': 'Portland', 'kind': 'locality', 'kind_detail': 'city', 'region': 'Oregon', 'population': 652503,
         'lat': 45.5, 'lon': -122.6}], 'total': 1})
    text = await server.search_places('Port', lat=45.0, lon=-122.0)
    assert dict(search.calls.last.request.url.params) == {'q': 'Port', 'limit': '10', 'offset': '0', 'lat': '45.0', 'lon': '-122.0'}
    assert '1. Portland  (locality, city, Oregon, pop. 652,503)  at 45.5, -122.6  LINK:' in text
    json_route(api, 'GET', '/api/map/search', {'results': [], 'total': 0})
    assert 'No places found' in await server.search_places('zzz')


async def test_inventory_status_statistics(api):
    json_route(api, 'GET', '/api/inventory/', {'inventories': [
        {'slug': 'food', 'name': 'Food Storage', 'type': 'food', 'items': [{'id': 1}, {'id': 2}]}]})
    text = await server.get_inventory()
    assert 'Slug: food | Food Storage' in text and 'Items: 2' in text and f'LINK: {API_BASE_URL}/inventory' in text
    assert json.loads(await server.get_inventory('food'))['slug'] == 'food'
    assert 'No inventory has slug "x"' in await server.get_inventory('x')

    json_route(api, 'GET', '/api/status', {'version': '0.28.7\n', 'wrol_mode': False, 'processes_stats': [1] * 500,
                                            'flags': {'db_up': True}})
    status = json.loads(await server.get_status())
    assert status == {'version': '0.28.7', 'wrol_mode': False, 'flags': {'db_up': True}}

    json_route(api, 'GET', '/api/statistics', {'file_statistics': {'video_count': 3}})
    assert json.loads(await server.get_statistics()) == {'file_statistics': {'video_count': 3}}


async def test_http_errors_are_explained(api):
    """A failed request comes back as text naming the status and the WROLPi's own error, not a bare exception."""
    api.post('/api/files/search').mock(return_value=Response(503, json={'code': 'DB_DOWN', 'message': 'no database'}))
    text = await server.search_files(query='x')
    assert '503' in text and 'DB_DOWN' in text and 'no database' in text


async def test_timeout_is_explained(api):
    """httpx timeouts have an empty str(); without translation a model sees only "Error executing tool"."""
    api.post('/api/zim/search').mock(side_effect=httpx.ReadTimeout('read timed out'))
    text = await server.search_zim(query='x')
    assert 'did not answer within' in text and 'WROLPI_TIMEOUT' in text and 'zim_id' in text

    api.post('/api/files/search').mock(side_effect=httpx.ReadTimeout(''))
    text = await server.search_files(query='x', deep=True)
    assert 'did not answer within' in text and 'deep' in text


async def test_connection_error_names_the_address(api):
    api.get('/api/statistics').mock(side_effect=httpx.ConnectError('connection refused'))
    text = await server.get_statistics()
    assert API_BASE_URL in text and 'WROLPI_API_URL' in text


async def test_non_json_answer_is_explained(api):
    """Caddy redirects to the fallback UI while the API is down: a 200 HTML page, not JSON."""
    api.get('/api/statistics').mock(return_value=Response(200, text='<html>fallback</html>'))
    text = await server.get_statistics()
    assert 'other than JSON' in text


async def test_unrelated_exceptions_still_raise(api):
    api.get('/api/statistics').mock(side_effect=RuntimeError('bug'))
    with pytest.raises(RuntimeError):
        await server.get_statistics()


SCHEMA = {'tables': [
    {'name': 'tag', 'type': 'table',
     'columns': [{'name': 'id', 'type': 'INTEGER', 'not_null': False, 'primary_key': True},
                 {'name': 'name', 'type': 'TEXT', 'not_null': True, 'primary_key': False},
                 {'name': 'parent_id', 'type': 'INTEGER', 'not_null': False, 'primary_key': False,
                  'references': 'tag.id'}],
     'indexes': [{'name': 'ix_tag_name', 'unique': True, 'columns': ['name']}]},
    {'name': 'file_group_fts', 'type': 'virtual', 'columns': [{'name': 'title', 'type': '', 'not_null': False,
                                                               'primary_key': False}],
     'indexes': [], 'sql': 'CREATE VIRTUAL TABLE file_group_fts USING fts5(title)'},
]}


async def test_get_database_schema(api):
    json_route(api, 'GET', '/api/db/schema', SCHEMA)
    text = await server.get_database_schema()
    assert text == (
        'tag (table)\n'
        '  id INTEGER PRIMARY KEY\n'
        '  name TEXT NOT NULL\n'
        '  parent_id INTEGER -> tag.id\n'
        '  index ix_tag_name UNIQUE (name)\n'
        '\n'
        'file_group_fts (virtual)\n'
        '  title\n'
        '  definition: CREATE VIRTUAL TABLE file_group_fts USING fts5(title)'
    )


async def test_query_database(api):
    route = json_route(api, 'POST', '/api/db/query', {
        'columns': ['id', 'title'], 'rows': [[1, 'Rain | water\nbarrels'], [2, None]],
        'row_count': 2, 'truncated': True, 'elapsed': 0.012})
    text = await server.query_database('SELECT id, title FROM file_group', limit=5000)
    assert json.loads(route.calls.last.request.content) == {
        'sql': 'SELECT id, title FROM file_group', 'limit': server.MAX_QUERY_LIMIT}
    lines = text.splitlines()
    assert lines[0] == 'id | title'
    # One row per line, even when a value holds the separator or a newline.
    assert lines[1] == '1 | Rain \\| water\\nbarrels'
    assert lines[2] == '2 | NULL'
    assert '2 row(s) in 0.012 s.' in text and 'More rows exist' in text


async def test_database_tools_disabled(api):
    """A WROLPi that has not opted in answers 403; the model is told how the user can enable it."""
    error = {'code': 'DATABASE_QUERY_DISABLED', 'message': 'Database queries are disabled.'}
    json_route(api, 'POST', '/api/db/query', error, status=403)
    json_route(api, 'GET', '/api/db/schema', error, status=403)
    for text in (await server.query_database('SELECT 1'), await server.get_database_schema()):
        assert text == server.DATABASE_DISABLED_HINT
        assert 'allow_database_query: true' in text


async def test_query_database_invalid_sql(api):
    """The WROLPi's SQLite error reaches the model so it can fix its SQL."""
    json_route(api, 'POST', '/api/db/query', {
        'code': 'INVALID_DATABASE_QUERY', 'error': 'no such table: nope'}, status=400)
    text = await server.query_database('SELECT * FROM nope')
    assert '400' in text and 'no such table: nope' in text


async def test_upgrade_wrolpi_branch(api):
    """The chosen branch is always sent, and the model learns it is switching branches."""
    json_route(api, 'GET', '/controller/api/scripts/branch', {'branch': 'master'})
    start = json_route(api, 'POST', '/controller/api/scripts/upgrade/start', {'success': True})
    text = await server.upgrade_wrolpi(branch='release')
    assert json.loads(start.calls.last.request.content) == {'params': {'branch': 'release'}}
    assert '"release" (switching from master) started' in text and 'get_upgrade_status' in text


async def test_upgrade_wrolpi_current_branch(api):
    """Without a branch, the current one is sent explicitly; the Controller would otherwise reuse the branch of
    the previous upgrade."""
    json_route(api, 'GET', '/controller/api/scripts/branch', {'branch': 'master'})
    start = json_route(api, 'POST', '/controller/api/scripts/upgrade/start', {'success': True})
    text = await server.upgrade_wrolpi()
    assert json.loads(start.calls.last.request.content) == {'params': {'branch': 'master'}}
    assert 'switching' not in text


async def test_upgrade_wrolpi_refused(api):
    json_route(api, 'GET', '/controller/api/scripts/branch', {'branch': 'master'})
    json_route(api, 'POST', '/controller/api/scripts/upgrade/start',
               {'detail': "Script 'upgrade' is already running"}, status=400)
    assert "already running" in await server.upgrade_wrolpi(branch='master')

    json_route(api, 'GET', '/controller/api/scripts/branch', {'detail': 'Docker'}, status=501)
    json_route(api, 'POST', '/controller/api/scripts/upgrade/start', {'detail': 'Docker'}, status=501)
    assert 'Docker' in await server.upgrade_wrolpi(branch='master')


async def test_get_upgrade_status(api):
    json_route(api, 'GET', '/controller/api/scripts/status',
               {'running': True, 'script_name': 'upgrade', 'elapsed_seconds': 75})
    json_route(api, 'GET', '/controller/api/scripts/branch', {'branch': 'master'})
    json_route(api, 'GET', '/api/status', {'version': '0.29.0-beta\n', 'current_commit': 'f2772068'})
    output = json_route(api, 'GET', '/controller/api/scripts/upgrade/output', {'output': 'Upgrading WROLPi from branch: master\n'})
    text = await server.get_upgrade_status(lines=10)
    assert output.calls.last.request.url.params['lines'] == '10'
    assert text.splitlines()[:2] == [
        'Upgrade RUNNING for 75 s.',
        'Branch: master | Version: 0.29.0-beta | Commit: f2772068',
    ]
    assert text.endswith('Upgrading WROLPi from branch: master')


async def test_get_upgrade_status_api_down(api):
    """The WROLPi API restarts during an upgrade; Caddy then answers with its HTML fallback page."""
    json_route(api, 'GET', '/controller/api/scripts/status', {'running': False})
    json_route(api, 'GET', '/controller/api/scripts/branch', {'branch': 'release'})
    api.get('/api/status').mock(return_value=Response(200, text='<html>fallback</html>'))
    json_route(api, 'GET', '/controller/api/scripts/upgrade/output', {'output': ''})
    text = await server.get_upgrade_status()
    assert 'No upgrade is running.' in text
    assert 'Branch: release | The WROLPi API is not answering' in text


@pytest.mark.parametrize('branch', ['master\nEVIL=1', '-x', 'a b', '../master', 'a..b', ''])
async def test_upgrade_wrolpi_rejects_bad_branch(api, branch):
    """The Controller writes the branch into an env file, so only plain branch names are sent."""
    json_route(api, 'GET', '/controller/api/scripts/branch', {'branch': 'master'})
    start = json_route(api, 'POST', '/controller/api/scripts/upgrade/start', {'success': True})
    text = await server.upgrade_wrolpi(branch=branch)
    if branch:
        assert 'is not a branch name' in text
        assert not start.called
    else:
        # Empty means the current branch.
        assert json.loads(start.calls.last.request.content) == {'params': {'branch': 'master'}}


async def test_paths_cannot_leave_their_route(api):
    """A "." or ".." segment is refused before any request: the HTTP client would collapse it, and the request
    would reach a route other than the one the tool reads."""
    # Dots inside a name are part of the name.
    text_route(api, '/api/zim/5/entry/A/St..%20Louis%20v1.2', '<p>fine</p>')
    assert 'fine' in await server.get_zim_entry(5, 'A/St.. Louis v1.2')

    everything = api.route().mock(return_value=Response(200, text='reached'))
    for entry_path in ('../../../settings', 'A/../../../../settings', './A', 'A/..'):
        text = await server.get_zim_entry(5, entry_path)
        assert 'cannot contain' in text and 'reached' not in text, entry_path
    assert not everything.called
