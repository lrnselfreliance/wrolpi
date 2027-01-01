"""Tests for the docs API."""
import json
from http import HTTPStatus
from unittest.mock import patch

import pytest

from modules.docs import _replace_doc_sections
from modules.docs.models import Doc, DocSection
from modules.docs.test.test_lib import _make_doc_with_sections
from wrolpi.conftest import production_like_sessions
from wrolpi.db import get_db_session
from wrolpi.files.models import FileGroup
from wrolpi.tags import Tag


@pytest.mark.asyncio
async def test_docs_statistics(async_client, test_session, test_directory, example_epub, refresh_files):
    """Doc statistics endpoint returns correct counts."""
    await refresh_files()

    request, response = await async_client.get('/api/docs/statistics')
    assert response.status_code == HTTPStatus.OK
    stats = response.json['statistics']
    assert stats['doc_count'] >= 1
    assert stats['epub_count'] >= 1


@pytest.mark.asyncio
async def test_docs_search(async_client, test_session, test_directory, example_epub, refresh_files):
    """Docs search endpoint works."""
    await refresh_files()

    content = dict(search_str='WROLPi')
    request, response = await async_client.post('/api/docs/search', content=json.dumps(content))
    assert response.status_code == HTTPStatus.OK
    assert len(response.json['file_groups']) >= 1


@pytest.mark.asyncio
async def test_docs_search_multi_word(async_client, test_session, test_directory, example_epub, refresh_files):
    """Docs search handles multi-word queries without tsquery syntax errors."""
    await refresh_files()

    # Multi-word search should not raise a syntax error.
    content = dict(search_str='primitive fire starting friction methods')
    request, response = await async_client.post('/api/docs/search', content=json.dumps(content))
    assert response.status_code == HTTPStatus.OK


@pytest.mark.asyncio
async def test_get_doc(async_client, test_session, test_directory, example_epub, refresh_files):
    """Single doc endpoint returns the doc."""
    await refresh_files()

    doc = test_session.query(Doc).first()
    assert doc

    request, response = await async_client.get(f'/api/docs/{doc.file_group_id}')
    assert response.status_code == HTTPStatus.OK
    assert response.json['file_group']


@pytest.mark.asyncio
@pytest.mark.parametrize('query', ['', '?skip_viewed=true'])
async def test_get_missing_doc(async_client, query):
    """An old link to a missing Doc is a normal 404, even when recording views."""
    with patch('wrolpi.api_utils.logger.error') as log_error:
        _, response = await async_client.get(f'/api/docs/123456{query}')

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert response.json['code'] == 'UNKNOWN_DOC'
    assert response.json['message'] == 'The document could not be found.'
    assert response.json['error'] == 'Doc with file_group_id 123456 not found'
    log_error.assert_not_called()


@pytest.mark.asyncio
async def test_get_doc_marks_viewed(async_client, test_session, doc_factory):
    """Getting a doc marks it viewed, unless skip_viewed is requested."""
    doc = doc_factory()
    file_group_id = doc.file_group_id
    test_session.commit()

    request, response = await async_client.get(f'/api/docs/{file_group_id}?skip_viewed=true')
    assert response.status_code == HTTPStatus.OK
    test_session.expire_all()
    assert test_session.query(Doc).filter_by(file_group_id=file_group_id).one().file_group.viewed is None

    request, response = await async_client.get(f'/api/docs/{file_group_id}')
    assert response.status_code == HTTPStatus.OK
    test_session.expire_all()
    assert test_session.query(Doc).filter_by(file_group_id=file_group_id).one().file_group.viewed is not None


@pytest.mark.asyncio
async def test_docs_search_by_tag(async_client, test_session, doc_factory, tag_factory):
    """Docs can be searched by tag."""
    tag = await tag_factory()
    doc = doc_factory()
    doc.file_group.add_tag(test_session, tag.name)
    test_session.commit()

    # Search with matching tag returns the doc.
    content = dict(tag_names=[tag.name])
    request, response = await async_client.post('/api/docs/search', content=json.dumps(content))
    assert response.status_code == HTTPStatus.OK
    assert response.json['totals']['file_groups'] == 1

    # Search with non-existent tag returns nothing.
    content = dict(tag_names=['nonexistent'])
    request, response = await async_client.post('/api/docs/search', content=json.dumps(content))
    assert response.status_code == HTTPStatus.OK
    assert response.json['totals']['file_groups'] == 0


@pytest.mark.asyncio
async def test_docs_search_orders(async_client, test_session, doc_factory):
    """Docs sort like the other searches: a `-` prefix is descending, and an unknown order is a 400."""
    import datetime
    utc = datetime.timezone.utc
    # Each order puts these in a different sequence than their ids, so an ignored order cannot pass.
    one = doc_factory(size=500)
    two = doc_factory(size=10)
    three = doc_factory(size=1000)
    for doc, year, title in ((one, 2022, 'mmm'), (two, 2024, 'aaa'), (three, 2020, 'zzz')):
        doc.file_group.published_datetime = datetime.datetime(year, 1, 1, tzinfo=utc)
        doc.file_group.title = doc.file_group.a_text = title
    test_session.commit()
    one, two, three = one.file_group_id, two.file_group_id, three.file_group_id

    async def search_ids(**body):
        request, response = await async_client.post('/api/docs/search', content=json.dumps(body))
        assert response.status_code == HTTPStatus.OK, response.json
        return [i['id'] for i in response.json['file_groups']]

    expected = {
        'size': [two, one, three],
        '-size': [three, one, two],
        'published_datetime': [three, one, two],
        '-published_datetime': [two, one, three],
        'title': [two, one, three],
        '-title': [three, one, two],
    }
    for order_by, ids in expected.items():
        assert await search_ids(order_by=order_by) == ids, order_by
        # A filtered search orders the same as the unfiltered browse.
        assert await search_ids(order_by=order_by, mimetype='application/pdf') == ids, order_by

    # Without an order, the newest Docs are first.
    assert await search_ids() == [two, one, three]

    request, response = await async_client.post('/api/docs/search', content=json.dumps(dict(order_by='bogus')))
    assert response.status_code == HTTPStatus.BAD_REQUEST


@pytest.mark.asyncio
async def test_docs_search_title_order(async_client, test_session, doc_factory):
    """Docs sort by the title the user sees, ignoring case; Docs without a title are last in both directions."""
    awls, alps, bobby, naturalist, untitled = (doc_factory() for _ in range(5))
    awls.file_group.title = awls.file_group.a_text = 'AWLS Cover'
    alps.file_group.title = alps.file_group.a_text = 'Alps Cover'
    bobby.file_group.title = bobby.file_group.a_text = 'bobby make believe'
    # A title with no indexed words: it must sort by its title, not last.
    naturalist.file_group.title = 'iNaturalist Field Book'
    naturalist.file_group.a_text = None
    untitled.file_group.title = None
    untitled.file_group.a_text = None
    test_session.commit()
    awls, alps, bobby, naturalist, untitled = (i.file_group_id for i in (awls, alps, bobby, naturalist, untitled))

    async def search_ids(**body):
        request, response = await async_client.post('/api/docs/search', content=json.dumps(body))
        assert response.status_code == HTTPStatus.OK, response.json
        return [i['id'] for i in response.json['file_groups']]

    assert await search_ids(order_by='title') == [alps, awls, bobby, naturalist, untitled]
    assert await search_ids(order_by='-title') == [naturalist, bobby, awls, alps, untitled]


@pytest.mark.asyncio
async def test_docs_search_stopwords(async_client, test_session, doc_factory):
    """Stopwords are dropped from a search; a search of only stopwords matches nothing (as Postgres did)."""
    solar, garden = doc_factory(), doc_factory()
    solar.file_group.title = solar.file_group.a_text = 'the solar panel'
    garden.file_group.title = garden.file_group.a_text = 'the garden'
    test_session.commit()

    async def search_ids(**body):
        request, response = await async_client.post('/api/docs/search', content=json.dumps(body))
        assert response.status_code == HTTPStatus.OK, response.json
        return [i['id'] for i in response.json['file_groups']]

    assert await search_ids(search_str='the') == []
    assert await search_ids(search_str='the solar') == [solar.file_group_id]


@pytest.mark.asyncio
async def test_docs_search_defaults_to_rank(async_client, test_session, doc_factory):
    """A Docs search without an order puts the most relevant Docs first."""
    import datetime
    utc = datetime.timezone.utc
    strong, weak = doc_factory(), doc_factory()
    strong.file_group.published_datetime = datetime.datetime(2020, 1, 1, tzinfo=utc)
    strong.file_group.title = strong.file_group.a_text = 'foo foo foo'
    # The weak match is newer, so date order would put it first.
    weak.file_group.published_datetime = datetime.datetime(2024, 1, 1, tzinfo=utc)
    weak.file_group.title = weak.file_group.a_text = 'foo bar baz qux quux corge grault garply'
    test_session.commit()

    async def search_ids(**body):
        request, response = await async_client.post('/api/docs/search', content=json.dumps(body))
        assert response.status_code == HTTPStatus.OK, response.json
        return [i['id'] for i in response.json['file_groups']]

    best_first = [strong.file_group_id, weak.file_group_id]
    assert await search_ids(search_str='foo') == best_first
    assert await search_ids(search_str='foo', order_by='rank') == best_first
    assert await search_ids(search_str='foo', order_by='-rank') == best_first[::-1]
    assert await search_ids(search_str='foo', order_by='-published_datetime') == best_first[::-1]


@pytest.mark.asyncio
async def test_docs_search_tag_names_and_any_tag(async_client, test_session, doc_factory, tag_factory):
    """Docs tag filtering matches the other searches: `tag_names` requires every tag, `any_tag` requires some tag."""
    tag1, tag2 = await tag_factory(), await tag_factory()
    one_tag, both_tags, untagged = doc_factory(), doc_factory(), doc_factory()
    one_tag.file_group.add_tag(test_session, tag1.id)
    both_tags.file_group.add_tag(test_session, tag1.id)
    both_tags.file_group.add_tag(test_session, tag2.id)
    test_session.commit()

    async def search_ids(**body):
        request, response = await async_client.post('/api/docs/search', content=json.dumps(body))
        assert response.status_code == HTTPStatus.OK, response.json
        assert response.json['totals']['file_groups'] == len(response.json['file_groups'])
        return {i['id'] for i in response.json['file_groups']}

    assert await search_ids(tag_names=[tag1.name]) == {one_tag.file_group_id, both_tags.file_group_id}
    # Only one Doc has both Tags.
    assert await search_ids(tag_names=[tag1.name, tag2.name]) == {both_tags.file_group_id}
    # Any Tag excludes only the untagged Doc.
    assert await search_ids(any_tag=True) == {one_tag.file_group_id, both_tags.file_group_id}
    assert await search_ids(any_tag=False) == {one_tag.file_group_id, both_tags.file_group_id,
                                               untagged.file_group_id}

    # Cannot search for any_tag, and tag names.
    content = dict(tag_names=[tag1.name], any_tag=True)
    request, response = await async_client.post('/api/docs/search', content=json.dumps(content))
    assert response.status_code == HTTPStatus.BAD_REQUEST


@pytest.mark.asyncio
async def test_delete_doc(async_client, test_session, test_directory, example_epub, refresh_files):
    """Docs can be deleted, including their on-disk files and FileGroup row."""
    from wrolpi.files.models import FileGroup
    await refresh_files()

    doc = test_session.query(Doc).first()
    assert doc
    file_group_id = doc.file_group_id
    paths = list(doc.file_group.my_paths())
    assert paths and all(p.is_file() for p in paths)

    body = json.dumps({'file_group_ids': [file_group_id]})
    request, response = await async_client.post('/api/files/delete_groups', content=body)
    assert response.status_code == HTTPStatus.NO_CONTENT

    # Doc, FileGroup, and on-disk files all removed.
    assert test_session.query(Doc).filter_by(file_group_id=file_group_id).one_or_none() is None
    assert test_session.query(FileGroup).filter_by(id=file_group_id).one_or_none() is None
    assert all(not p.exists() for p in paths)


@pytest.mark.asyncio
async def test_delete_doc_tagged_requires_force(async_client, test_session, doc_factory, tag_factory,
                                                await_switches):
    """The unified delete endpoint returns 409 for tagged docs until force=true is passed."""
    from wrolpi.files.models import FileGroup
    tag = await tag_factory()
    doc = doc_factory()
    doc.file_group.add_tag(test_session, tag.name)
    test_session.commit()
    file_group_id = doc.file_group_id
    paths = list(doc.file_group.my_paths())

    body = json.dumps({'file_group_ids': [file_group_id]})
    request, response = await async_client.post('/api/files/delete_groups', content=body)
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json['code'] == 'FILE_GROUP_IS_TAGGED'
    assert len(response.json['file_groups']) == 1
    assert response.json['file_groups'][0]['id'] == file_group_id
    assert tag.name in response.json['file_groups'][0]['tags']
    # Nothing was deleted.
    assert all(p.is_file() for p in paths)
    assert test_session.query(Doc).count() == 1

    # With force=true, the Doc is deleted.
    body = json.dumps({'file_group_ids': [file_group_id], 'force': True})
    request, response = await async_client.post('/api/files/delete_groups', content=body)
    assert response.status_code == HTTPStatus.NO_CONTENT
    assert all(not p.exists() for p in paths)
    assert test_session.query(Doc).count() == 0
    assert test_session.query(FileGroup).filter_by(id=file_group_id).one_or_none() is None
    await await_switches()


@pytest.mark.asyncio
async def test_delete_doc_atomic_when_some_tagged(async_client, test_session, doc_factory, tag_factory):
    """When deleting multiple Docs and any are tagged, NONE are deleted until force=true."""
    untagged = doc_factory()
    tagged = doc_factory()
    tag = await tag_factory()
    tagged.file_group.add_tag(test_session, tag.name)
    test_session.commit()
    untagged_paths = list(untagged.file_group.my_paths())
    tagged_paths = list(tagged.file_group.my_paths())

    body = json.dumps({'file_group_ids': [untagged.file_group_id, tagged.file_group_id]})
    request, response = await async_client.post('/api/files/delete_groups', content=body)
    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json['code'] == 'FILE_GROUP_IS_TAGGED'
    returned_ids = {fg['id'] for fg in response.json['file_groups']}
    assert returned_ids == {tagged.file_group_id}
    # Nothing was deleted.
    assert all(p.is_file() for p in untagged_paths)
    assert all(p.is_file() for p in tagged_paths)
    assert test_session.query(Doc).count() == 2


@pytest.mark.asyncio
async def test_get_doc_records_view_after_a_concurrent_write(async_client, test_session, doc_factory):
    """Viewing a doc still succeeds, and is recorded, when another connection commits during the request."""
    file_group_id = doc_factory().file_group_id
    test_session.commit()

    __json__ = FileGroup.__json__
    concurrent_writes = []

    def json_after_a_concurrent_write(self):
        # A download or refresh commits while the doc is being read.
        if not concurrent_writes:
            with get_db_session(commit=True) as session:
                session.add(Tag(name='concurrent', color='#000000'))
            concurrent_writes.append(True)
        return __json__(self)

    with production_like_sessions(test_session), \
            patch.object(FileGroup, '__json__', json_after_a_concurrent_write):
        request, response = await async_client.get(f'/api/docs/{file_group_id}')
    assert response.status_code == HTTPStatus.OK, response.json
    assert response.json['file_group']['viewed']

    test_session.rollback()  # End the test's own read snapshot to see the request's commit.
    assert test_session.query(FileGroup).filter_by(id=file_group_id).one().viewed is not None


def _epub_with_chapters(test_session, test_directory):
    return _make_doc_with_sections(test_session, test_directory, 'chapters.epub', 'application/epub+zip', [
        (0, 'Introduction', 'preface about gardening'),
        (1, 'Chapter 1', 'a tale of mullein and a dog'),
        (2, 'Chapter 2', 'pottery, and mullein again; mullein once more'),
    ])


@pytest.mark.asyncio
async def test_doc_sections_outline(async_client, test_session, test_directory):
    """The outline lists every section of a Doc in order with its size, but not its text."""
    fg, _ = _epub_with_chapters(test_session, test_directory)

    request, response = await async_client.get(f'/api/docs/{fg.id}/sections')
    assert response.status_code == HTTPStatus.OK, response.json
    assert response.json['sections'] == [
        dict(ordinal=0, label='Introduction', kind='epub_spine', size=len('preface about gardening')),
        dict(ordinal=1, label='Chapter 1', kind='epub_spine', size=len('a tale of mullein and a dog')),
        dict(ordinal=2, label='Chapter 2', kind='epub_spine',
             size=len('pottery, and mullein again; mullein once more')),
    ]
    assert response.json['total_size'] == sum(i['size'] for i in response.json['sections'])

    # Reading the outline is not viewing the Doc.
    test_session.expire_all()
    assert test_session.query(FileGroup).filter_by(id=fg.id).one().viewed is None

    request, response = await async_client.get('/api/docs/123456/sections')
    assert response.status_code == HTTPStatus.BAD_REQUEST


@pytest.mark.asyncio
async def test_doc_sections_read(async_client, test_session, test_directory):
    """Sections are read whole, starting at an ordinal, as many as fit in `max_size` characters."""
    fg, _ = _make_doc_with_sections(test_session, test_directory, 'pages.pdf', 'application/pdf', [
        (1, 'Page 1', 'a' * 10),
        (2, 'Page 2', 'b' * 10),
        # Page 3 had no text, so it has no section.
        (4, 'Page 4', 'c' * 10),
        (5, 'Page 5', 'd' * 10),
    ])

    async def read(ordinal, **params):
        request_, response_ = await async_client.get(f'/api/docs/{fg.id}/sections/{ordinal}', params=params)
        assert response_.status_code == HTTPStatus.OK, response_.json
        return [(i['ordinal'], i['content']) for i in response_.json['sections']], response_.json['next_ordinal']

    # Everything fits in the default size.
    assert await read(1) == ([(1, 'a' * 10), (2, 'b' * 10), (4, 'c' * 10), (5, 'd' * 10)], None)
    # Only whole sections are returned; the next ordinal continues the read.
    assert await read(1, max_size=25) == ([(1, 'a' * 10), (2, 'b' * 10)], 4)
    assert await read(4, max_size=25) == ([(4, 'c' * 10), (5, 'd' * 10)], None)
    # One section is returned even when it is larger than the size.
    assert await read(2, max_size=1) == ([(2, 'b' * 10)], 4)
    # A missing ordinal starts at the next section.
    assert await read(3, max_size=1) == ([(4, 'c' * 10)], 5)
    # Past the end.
    assert await read(6) == ([], None)

    request, response = await async_client.get(f'/api/docs/{fg.id}/sections/1')
    assert response.json['sections'][0] == dict(ordinal=1, label='Page 1', kind='pdf_page', size=10,
                                                content='a' * 10)

    request, response = await async_client.get(f'/api/docs/{fg.id}/sections/1?max_size=lots')
    assert response.status_code == HTTPStatus.BAD_REQUEST
    request, response = await async_client.get('/api/docs/123456/sections/1')
    assert response.status_code == HTTPStatus.BAD_REQUEST


@pytest.mark.asyncio
async def test_doc_sections_of_a_doc_without_sections(async_client, test_session, test_directory):
    """A Doc which was not split into sections (a DOCX) is read as one section of its indexed text."""
    fg, _ = _make_doc_with_sections(
        test_session, test_directory, 'letter.docx',
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document', [])
    fg.d_text = 'the text\nof the letter'
    test_session.commit()

    request, response = await async_client.get(f'/api/docs/{fg.id}/sections')
    assert response.status_code == HTTPStatus.OK, response.json
    assert response.json['sections'] == [dict(ordinal=0, label=None, kind='text', size=22)]
    assert response.json['total_size'] == 22

    request, response = await async_client.get(f'/api/docs/{fg.id}/sections/0')
    assert response.json['sections'] == [dict(ordinal=0, label=None, kind='text', size=22,
                                              content='the text\nof the letter')]
    assert response.json['next_ordinal'] is None
    request, response = await async_client.get(f'/api/docs/{fg.id}/sections/1')
    assert response.json['sections'] == []

    # Its indexed text is searched as that one section.
    body = json.dumps(dict(search_str='letter'))
    request, response = await async_client.post(f'/api/docs/{fg.id}/sections/search', content=body)
    assert response.status_code == HTTPStatus.OK, response.json
    assert response.json['totals'] == dict(sections=1)
    assert [(i['ordinal'], i['label'], i['kind']) for i in response.json['sections']] == [(0, None, 'text')]
    assert '[[WROLPI_HL]]letter[[/WROLPI_HL]]' in response.json['sections'][0]['snippet']
    # The title of the file is not its text.
    request, response = await async_client.post(f'/api/docs/{fg.id}/sections/search',
                                                content=json.dumps(dict(search_str='docx')))
    assert response.json == dict(sections=[], totals=dict(sections=0))
    request, response = await async_client.post(f'/api/docs/{fg.id}/sections/search',
                                                content=json.dumps(dict(search_str='letter', offset=1)))
    assert response.json == dict(sections=[], totals=dict(sections=1))

    # A Doc with no text at all has no sections.
    fg.d_text = None
    test_session.commit()
    request, response = await async_client.get(f'/api/docs/{fg.id}/sections')
    assert response.json == dict(sections=[], total_size=0)
    request, response = await async_client.get(f'/api/docs/{fg.id}/sections/0')
    assert response.json == dict(sections=[], next_ordinal=None)


@pytest.mark.asyncio
async def test_doc_sections_search(async_client, test_session, test_directory):
    """A search within a Doc returns only that Doc's matching sections, the best match first."""
    fg, _ = _epub_with_chapters(test_session, test_directory)
    # Another Doc matches the same word; its sections are not returned.
    other, _ = _make_doc_with_sections(test_session, test_directory, 'other.pdf', 'application/pdf', [
        (1, 'Page 1', 'mullein mullein mullein mullein'),
    ])

    async def search(file_group_id=fg.id, **body):
        request_, response_ = await async_client.post(f'/api/docs/{file_group_id}/sections/search',
                                                      content=json.dumps(body))
        assert response_.status_code == HTTPStatus.OK, response_.json
        return response_.json

    result = await search(search_str='mullein')
    assert [(i['ordinal'], i['label'], i['kind']) for i in result['sections']] == [
        (2, 'Chapter 2', 'epub_spine'), (1, 'Chapter 1', 'epub_spine')]
    assert result['totals'] == dict(sections=2)
    assert '[[WROLPI_HL]]mullein[[/WROLPI_HL]]' in result['sections'][0]['snippet']
    assert 'content' not in result['sections'][0]

    # Results are paged.
    result = await search(search_str='mullein', limit=1, offset=1)
    assert [i['ordinal'] for i in result['sections']] == [1]
    assert result['totals'] == dict(sections=2)

    # Search is websearch-style, like the other searches.
    assert [i['ordinal'] for i in (await search(search_str='mullein -dog'))['sections']] == [2]
    assert [i['ordinal'] for i in (await search(search_str='"about gardening"'))['sections']] == [0]

    assert await search(search_str='nothing') == dict(sections=[], totals=dict(sections=0))
    # Only punctuation is nothing to search for.
    assert await search(search_str='--') == dict(sections=[], totals=dict(sections=0))
    assert [i['ordinal'] for i in (await search(other.id, search_str='mullein'))['sections']] == [1]

    request, response = await async_client.post('/api/docs/123456/sections/search',
                                                content=json.dumps(dict(search_str='mullein')))
    assert response.status_code == HTTPStatus.BAD_REQUEST
    request, response = await async_client.post(f'/api/docs/{fg.id}/sections/search', content=json.dumps(dict()))
    assert response.status_code == HTTPStatus.BAD_REQUEST


@pytest.mark.asyncio
async def test_doc_sections_search_matches(async_client, test_session, test_directory):
    """A search within a Doc gives every passage of a section which matches, and where each is, so a book which is
    one long section can be searched and read around a match."""
    filler = 'Nothing of note is said in this sentence. ' * 40
    content = (f'{filler}Mullein grows in dry soil. {filler}Dry the leaves of mullein for a tea. {filler}'
               f'A tea is steeped for ten minutes. {filler}The mullein is in flower by July.')
    fg, _ = _make_doc_with_sections(test_session, test_directory, 'one.epub', 'application/epub+zip', [
        (0, None, 'Cover'),
        (1, 'All of it', content),
    ])

    async def search(**body):
        request_, response_ = await async_client.post(f'/api/docs/{fg.id}/sections/search',
                                                      content=json.dumps(body))
        assert response_.status_code == HTTPStatus.OK, response_.json
        return response_.json

    result = await search(search_str='mullein')
    section, = result['sections']
    assert (section['ordinal'], section['match_count']) == (1, 3)
    # The passages are in reading order, and each offset is where the matched word is in the text of the section.
    offsets = [i['offset'] for i in section['matches']]
    assert offsets == sorted(offsets) and len(offsets) == 3
    assert [content[i:i + 7].lower() for i in offsets] == ['mullein'] * 3
    assert '[[WROLPI_HL]]Mullein[[/WROLPI_HL]] grows in dry soil.' in section['matches'][0]['snippet']
    assert section['matches'][0]['snippet'].startswith('…') and section['matches'][0]['snippet'].endswith('…')
    assert 'ten minutes' not in ''.join(i['snippet'] for i in section['matches'])
    assert section['snippet'] == section['matches'][0]['snippet']

    # The passage which has every word of the search is first.
    result = await search(search_str='mullein tea')
    section, = result['sections']
    assert section['match_count'] == 4
    assert content[section['matches'][0]['offset']:].startswith('mullein for a tea.')
    assert '[[WROLPI_HL]]mullein[[/WROLPI_HL]] for a [[WROLPI_HL]]tea[[/WROLPI_HL]]' in section['matches'][0]['snippet']

    # A phrase is one match.
    result = await search(search_str='"dry soil"')
    match, = result['sections'][0]['matches']
    assert content[match['offset']:].startswith('dry soil')
    assert '[[WROLPI_HL]]dry soil[[/WROLPI_HL]]' in match['snippet']

    # The passages returned of a section are limited; the count is of all of them.
    result = await search(search_str='mullein', matches_limit=1)
    assert len(result['sections'][0]['matches']) == 1
    assert result['sections'][0]['match_count'] == 3


@pytest.mark.asyncio
async def test_doc_text_section_search_matches(async_client, test_session, test_directory):
    """The one `text` section of a Doc without sections gives its matching passages too."""
    fg, _ = _make_doc_with_sections(test_session, test_directory, 'letter.docx', 'application/msword', [])
    filler = 'Nothing of note is said here. ' * 30
    fg.d_text = f'A letter about mullein. {filler}More about mullein.'
    test_session.commit()

    request, response = await async_client.post(f'/api/docs/{fg.id}/sections/search',
                                                content=json.dumps(dict(search_str='mullein')))
    assert response.status_code == HTTPStatus.OK, response.json
    section, = response.json['sections']
    assert (section['ordinal'], section['kind'], section['match_count']) == (0, 'text', 2)
    assert [fg.d_text[i['offset']:i['offset'] + 7] for i in section['matches']] == ['mullein', 'mullein']


@pytest.mark.asyncio
async def test_doc_sections_size_matches_content(async_client, test_session, test_directory):
    """The size the outline gives for a section is the length of the text a read returns, even if the extracted
    text had a NUL character."""
    fg, doc = _make_doc_with_sections(test_session, test_directory, 'nul.epub', 'application/epub+zip', [])
    _replace_doc_sections(test_session, doc, [
        DocSection(kind='epub_spine', ordinal=0, label='Chapter 1', content='hello\x00world')])
    test_session.commit()

    request, response = await async_client.get(f'/api/docs/{fg.id}/sections')
    outline = response.json
    request, response = await async_client.get(f'/api/docs/{fg.id}/sections/0')
    content = response.json['sections'][0]['content']
    assert '\x00' not in content
    assert outline['sections'][0]['size'] == response.json['sections'][0]['size'] == len(content) == 11
    assert outline['total_size'] == 11
