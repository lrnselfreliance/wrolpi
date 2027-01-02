import time
from datetime import datetime, timezone

import pytest
from sqlalchemy import event, text

from modules.docs.lib import find_passages, HIGHLIGHT_START, HIGHLIGHT_END, is_valid_author, split_authors, \
    get_or_create_author_collection, \
    get_or_create_subject_collection, normalize_author, normalize_subject, split_subjects, is_valid_subject, is_prose_subject, \
    search_authors_by_name, search_subjects_by_name, _search_docs, _fetch_section_hints
from modules.docs.models import Doc, DocSection
from wrolpi.files.models import FileGroup


def test_is_valid_author():
    """Author validation rejects junk values."""
    assert is_valid_author('John Smith')
    assert is_valid_author('J.K. Rowling')
    assert is_valid_author('Dr. Seuss')

    # Reject junk.
    assert not is_valid_author('')
    assert not is_valid_author(None)
    assert not is_valid_author('Administrator')
    assert not is_valid_author('administrator')
    assert not is_valid_author('Preferred Customer')
    assert not is_valid_author('Unknown')
    assert not is_valid_author('www.example.com')
    assert not is_valid_author('https://example.com')
    assert not is_valid_author('A')  # Too short.
    assert not is_valid_author('x' * 101)  # Too long.

    # Reject year ranges and pure numbers.
    assert not is_valid_author('1483-1546')
    assert not is_valid_author('1564-1616')
    assert not is_valid_author('-1938')
    assert not is_valid_author('1851-1915')
    assert not is_valid_author('1114690')
    assert not is_valid_author('1588-1679')

    # Reject strings with no letters.
    assert not is_valid_author('12345')
    assert not is_valid_author('---')


def test_split_authors():
    """Author strings with multiple authors are split correctly."""
    assert split_authors('John Smith') == ['John Smith']
    assert split_authors('John Smith; Jane Doe') == ['John Smith', 'Jane Doe']
    assert split_authors('John Smith & Jane Doe') == ['John Smith', 'Jane Doe']
    assert split_authors('') == []
    assert split_authors(None) == []


def test_normalize_author():
    """Author names are cleaned up before validation."""
    # Strip surrounding quotes.
    assert normalize_author('"Tony R. Kuphaldt"') == 'Tony R. Kuphaldt'
    assert normalize_author('"Mrs. D.A. Lincoln"') == 'Mrs. D.A. Lincoln'

    # Remove bracket suffixes.
    assert normalize_author('"Mrs. A. J. Barnes." [from old catalog]') == 'Mrs. A. J. Barnes'
    assert normalize_author('Catherine] [from old catalog]') == 'Catherine'
    assert normalize_author('1851-1915. [from old catalog]') == '1851-1915'
    assert normalize_author('"Mrs. John Sterling," [from old catalog] ed') == 'Mrs. John Sterling'

    # Remove trailing birth-death years.
    assert normalize_author('Caroline Althea (Stickney) 1843-1920') == 'Caroline Althea (Stickney)'
    assert normalize_author('1851-1917') == '1851-1917'  # All numeric, nothing to strip — normalization passes through.

    # Strip trailing period (but not initials).
    assert normalize_author('Carol Ann.') == 'Carol Ann'
    assert normalize_author('J.K.') == 'J.K.'  # Initials stay.
    assert normalize_author('Dr. Seuss') == 'Dr. Seuss'  # Mid-string period stays.

    # Surrounding parentheses.
    assert normalize_author('(Thomas Joseph Workman)') == 'Thomas Joseph Workman'
    assert normalize_author('(Roland)') == 'Roland'

    # Title-case normalization.
    assert normalize_author('john smith') == 'John Smith'
    assert normalize_author('JOHN SMITH') == 'John Smith'
    assert normalize_author('John Smith') == 'John Smith'
    assert normalize_author('j.k. rowling') == 'J.K. Rowling'

    # Empty/None.
    assert normalize_author('') is None
    assert normalize_author(None) is None
    assert normalize_author('   ') is None


def test_is_valid_subject():
    """Subject validation rejects junk values."""
    # Valid subjects.
    assert is_valid_subject('Farming')
    assert is_valid_subject('Computer Science')
    assert is_valid_subject('First Aid')
    assert is_valid_subject('Science, Technology and Society')

    # Reject empty/short/long.
    assert not is_valid_subject('')
    assert not is_valid_subject(None)
    assert not is_valid_subject('A')
    assert not is_valid_subject('x' * 151)

    # Reject pure numeric/codes.
    assert not is_valid_subject('00110001')
    assert not is_valid_subject('062447')
    assert not is_valid_subject('105642-01')
    assert not is_valid_subject('106763-01')

    # Reject date-like strings.
    assert not is_valid_subject('01/2004')
    assert not is_valid_subject('04/2005')
    assert not is_valid_subject('14 June 2006')

    # Reject HTML entities.
    assert not is_valid_subject('something &bull; else')

    # Reject URLs.
    assert not is_valid_subject('https://example.com')
    assert not is_valid_subject('www.example.com')

    # Reject junk names.
    assert not is_valid_subject('unknown')
    assert not is_valid_subject('n/a')


def test_normalize_subject():
    """Subject strings are cleaned up before validation."""
    # Strip whitespace.
    assert normalize_subject('  Farming  ') == 'Farming'

    # Decode HTML entities.
    assert normalize_subject('First &amp; Second') == 'First & Second'

    # Line breaks are never kept.
    assert normalize_subject('First\r\nAid  Kits') == 'First Aid Kits'

    # Long strings are not truncated, that would make them valid.
    assert not is_valid_subject(normalize_subject('x' * 200))

    # Title-case normalization.
    assert normalize_subject('science fiction') == 'Science Fiction'
    assert normalize_subject('SCIENCE FICTION') == 'Science Fiction'
    assert normalize_subject('fairy tales') == 'Fairy Tales'
    assert normalize_subject('Fairy Tales') == 'Fairy Tales'

    # Empty/None.
    assert normalize_subject('') is None
    assert normalize_subject(None) is None
    assert normalize_subject('   ') is None


def test_split_subjects():
    """Subject strings with multiple subjects are split correctly."""
    # Split on bare commas (no trailing space).
    assert split_subjects('First Aid,GENERAL PREP.,HEALTH') == ['First Aid', 'GENERAL PREP.', 'HEALTH']

    # Split on semicolons.
    assert split_subjects('Science; Technology') == ['Science', 'Technology']

    # Preserve commas followed by space (legitimate compound subjects).
    assert split_subjects('Science, Technology and Society') == ['Science, Technology and Society']

    # Empty/None.
    assert split_subjects('') == []
    assert split_subjects(None) == []


@pytest.mark.parametrize('subject', [
    'We describe a method\nto purify water',
    'We describe a method to purify water with sand ' * 4,
    'We describe a method to purify water. It needs only sand, and it works in every climate.',
    # A piece of this alone could be a subject.
    'We describe a method; it needs only sand, and it works in every climate that was tested. Costs are low.',
])
def test_is_prose_subject(subject):
    """An abstract is not a subject."""
    assert is_prose_subject(subject)


@pytest.mark.parametrize('subject', [
    None,
    '',
    'Farming',
    'Science, Technology and Society',
    'First Aid,GENERAL PREP.,HEALTH',
    'Farming;\nGardening;\nWater',
    'United States. Congress. House. Committee on Foreign Affairs',
    'St. Louis (Mo.) -- History',
    # Many subjects are long together.
    ';'.join(f'Subject number {i}' for i in range(20)),
])
def test_is_not_prose_subject(subject):
    assert not is_prose_subject(subject)


def test_get_or_create_author_collection(test_session):
    """Author collections are created and reused."""
    col1 = get_or_create_author_collection(test_session, 'John Smith')
    assert col1 is not None
    assert col1.name == 'John Smith'
    assert col1.kind == 'author'

    # Same author returns same collection.
    col2 = get_or_create_author_collection(test_session, 'John Smith')
    assert col1.id == col2.id

    # Different author creates new collection.
    col3 = get_or_create_author_collection(test_session, 'Jane Doe')
    assert col3.id != col1.id

    # Empty author returns None.
    assert get_or_create_author_collection(test_session, '') is None
    assert get_or_create_author_collection(test_session, None) is None


def test_get_or_create_subject_collection(test_session):
    """Subject collections are created and reused."""
    col1 = get_or_create_subject_collection(test_session, 'Farming')
    assert col1 is not None
    assert col1.name == 'Farming'
    assert col1.kind == 'subject'

    col2 = get_or_create_subject_collection(test_session, 'Farming')
    assert col1.id == col2.id

    assert get_or_create_subject_collection(test_session, '') is None


def test_get_or_create_subject_collection_case_insensitive(test_session):
    """Subject collections with different casing reuse the same collection."""
    col1 = get_or_create_subject_collection(test_session, 'Science Fiction')
    col2 = get_or_create_subject_collection(test_session, 'science fiction')
    col3 = get_or_create_subject_collection(test_session, 'SCIENCE FICTION')
    assert col1.id == col2.id == col3.id


def test_get_or_create_author_collection_case_insensitive(test_session):
    """Author collections with different casing reuse the same collection."""
    col1 = get_or_create_author_collection(test_session, 'John Smith')
    col2 = get_or_create_author_collection(test_session, 'john smith')
    col3 = get_or_create_author_collection(test_session, 'JOHN SMITH')
    assert col1.id == col2.id == col3.id


@pytest.mark.parametrize('get_or_create', [get_or_create_author_collection, get_or_create_subject_collection])
def test_get_or_create_collection_non_ascii(test_session, get_or_create):
    """A name beginning with a non-ASCII capital finds its existing collection."""
    col1 = get_or_create(test_session, 'Édouard Hospitalier')
    test_session.commit()
    col2 = get_or_create(test_session, 'Édouard Hospitalier')
    col3 = get_or_create(test_session, 'ÉDOUARD HOSPITALIER')
    assert col1.id == col2.id == col3.id


@pytest.mark.asyncio
async def test_search_authors_by_name(test_session):
    """Search for author collections by partial name."""
    get_or_create_author_collection(test_session, 'John Smith')
    get_or_create_author_collection(test_session, 'Jane Doe')
    get_or_create_author_collection(test_session, 'Johnny Appleseed')

    # Partial match.
    results = await search_authors_by_name(test_session, 'john')
    assert len(results) == 2
    names = [r['name'] for r in results]
    assert 'John Smith' in names
    assert 'Johnny Appleseed' in names

    # No match.
    results = await search_authors_by_name(test_session, 'nobody')
    assert len(results) == 0

    # Limit.
    results = await search_authors_by_name(test_session, 'j', limit=1)
    assert len(results) == 1


@pytest.mark.asyncio
async def test_search_subjects_by_name(test_session):
    """Search for subject collections by partial name."""
    get_or_create_subject_collection(test_session, 'Science Fiction')
    get_or_create_subject_collection(test_session, 'Computer Science')
    get_or_create_subject_collection(test_session, 'History')

    # Partial match.
    results = await search_subjects_by_name(test_session, 'science')
    assert len(results) == 2
    names = [r['name'] for r in results]
    assert 'Science Fiction' in names
    assert 'Computer Science' in names

    # No match.
    results = await search_subjects_by_name(test_session, 'nothing')
    assert len(results) == 0


def _make_doc_with_sections(test_session, test_directory, filename, mimetype, sections):
    """Build a FileGroup + Doc + DocSection rows for search tests.

    `sections` is a list of (ordinal, label, content) tuples. The section contents
    are also concatenated into the FileGroup's d_text so the top-level tsvector
    search can match the doc in the first place.
    """
    path = test_directory / filename
    path.write_bytes(b'')  # Placeholder; _search_docs doesn't read the file.
    fg = FileGroup.from_paths(test_session, path)
    fg.mimetype = mimetype
    fg.model = 'doc'
    fg.title = filename
    fg.a_text = filename
    fg.d_text = ' '.join(c for _, _, c in sections)
    test_session.flush()
    doc = Doc(file_group_id=fg.id, size=1)
    test_session.add(doc)
    test_session.flush()
    kind = 'pdf_page' if mimetype == 'application/pdf' else 'epub_spine'
    for ordinal, label, content in sections:
        test_session.add(DocSection(doc_id=doc.id, kind=kind, ordinal=ordinal,
                                    label=label, content=content))
    test_session.commit()
    return fg, doc


@pytest.mark.asyncio
async def test_search_docs_attaches_section_hint_epub(test_session, test_directory):
    """_search_docs returns a section_hint pointing at the matching spine item."""
    fg, _ = _make_doc_with_sections(test_session, test_directory,
                                    'alpha.epub', 'application/epub+zip', [
                                        (0, 'Introduction', 'preface about gardening'),
                                        (1, 'Chapter 1', 'a tale of mullen and his dog'),
                                        (2, 'Chapter 2', 'unrelated content about pottery'),
                                    ])

    # "mullen" is only in the document body (d_text), so a deep search is required to match it.
    results, total = _search_docs(test_session, search_str='mullen', mimetype='application/epub')
    assert total == 0, 'Document contents are not searched unless deep=True'

    results, total = _search_docs(test_session, search_str='mullen', mimetype='application/epub', deep=True)
    assert total == 1
    assert results[0]['id'] == fg.id
    hint = results[0]['section_hint']
    assert hint['kind'] == 'epub_spine'
    assert hint['ordinal'] == 1
    assert hint['label'] == 'Chapter 1'
    assert 'mullen' in hint['snippet'].lower()
    # The snippet uses our sentinel markers rather than raw HTML.
    assert '[[WROLPI_HL]]' in hint['snippet']


@pytest.mark.asyncio
async def test_search_docs_attaches_section_hint_pdf(test_session, test_directory):
    """_search_docs returns a section_hint pointing at the matching PDF page."""
    fg, _ = _make_doc_with_sections(test_session, test_directory,
                                    'beta.pdf', 'application/pdf', [
                                        (1, 'Page 1', 'cover page text'),
                                        (2, 'Page 2', 'nothing to see here'),
                                        (3, 'Page 3', 'here is where mullen shows up'),
                                    ])

    results, total = _search_docs(test_session, search_str='mullen', mimetype='application/pdf', deep=True)
    assert total == 1
    assert results[0]['id'] == fg.id
    hint = results[0]['section_hint']
    assert hint['kind'] == 'pdf_page'
    assert hint['ordinal'] == 3
    assert hint['label'] == 'Page 3'


@pytest.mark.asyncio
async def test_section_hints_read_only_the_page_sections(test_session, test_directory):
    """Hints are looked up among the sections of the requested FileGroups only.  The FTS match is limited to
    those sections' rowids, so a word that matches thousands of sections elsewhere in the library is not
    joined to every one of them (each join is a random read of a large section row)."""
    page_fg, _ = _make_doc_with_sections(test_session, test_directory, 'page.pdf', 'application/pdf', [
        (1, 'Page 1', 'cover page text'),
        (2, 'Page 2', 'here is where mullen shows up'),
    ])
    other_fg, _ = _make_doc_with_sections(test_session, test_directory, 'other.pdf', 'application/pdf', [
        (1, 'Page 1', 'mullen again'),
        (2, 'Page 2', 'and mullen once more'),
    ])

    statements = []
    engine = test_session.get_bind()

    def capture(conn, cursor, statement, parameters, context, executemany):
        if 'doc_section_fts' in statement:
            statements.append((statement, parameters))

    event.listen(engine, 'before_cursor_execute', capture)
    try:
        hints = _fetch_section_hints(test_session, [page_fg.id], 'mullen')
    finally:
        event.remove(engine, 'before_cursor_execute', capture)

    assert hints == {page_fg.id: dict(kind='pdf_page', ordinal=2, label='Page 2',
                                      snippet='here is where [[WROLPI_HL]]mullen[[/WROLPI_HL]] shows up')}
    assert other_fg.id not in hints

    [(statement, parameters)] = statements
    plan = test_session.connection().exec_driver_sql(f'EXPLAIN QUERY PLAN {statement}', parameters).fetchall()
    [fts_step] = [row[3] for row in plan if 'doc_section_fts VIRTUAL TABLE' in row[3]]
    # FTS5's index string names the rowid constraints after the MATCH: "M1><" is a range (rowid >= ? AND rowid <= ?),
    # "=M1" is one rowid, "M1" alone is every match in the library.  One range per doc: a lookup per section runs
    # the whole MATCH again for every section, which took seconds for a page of long PDFs even with a warm cache.
    index_string = fts_step.rsplit(':', 1)[-1]
    assert index_string.endswith('><') and '=' not in index_string, \
        f'The section match is not limited to a rowid range per doc: {plan}'


def test_section_hints_ignore_sections_of_other_docs(test_session, test_directory):
    """A doc's sections are looked up by their rowid range; another doc's section inside that range is not a hint."""
    first_fg, first = _make_doc_with_sections(test_session, test_directory, 'first.pdf', 'application/pdf', [
        (1, 'Page 1', 'cover page text'),
    ])
    other_fg, other = _make_doc_with_sections(test_session, test_directory, 'other.pdf', 'application/pdf', [
        (1, 'Page 1', 'mullen is here'),
    ])
    # The first doc's last section is added after the other doc's, so the other doc's section is inside its range.
    test_session.add(DocSection(doc_id=first.id, kind='pdf_page', ordinal=2, label='Page 2', content='nothing'))
    test_session.commit()

    assert _fetch_section_hints(test_session, [first_fg.id], 'mullen') == {}
    assert set(_fetch_section_hints(test_session, [first_fg.id, other_fg.id], 'mullen')) == {other_fg.id}


@pytest.mark.asyncio
async def test_search_docs_no_hint_when_no_query(test_session, test_directory):
    """Without a search query, results have no section_hint."""
    fg, _ = _make_doc_with_sections(test_session, test_directory,
                                    'gamma.pdf', 'application/pdf', [
                                        (1, 'Page 1', 'whatever'),
                                    ])
    results, _ = _search_docs(test_session, mimetype='application/pdf')
    assert results and results[0]['id'] == fg.id
    assert 'section_hint' not in results[0]


@pytest.mark.asyncio
async def test_search_docs_browse_walks_file_group_date_index(test_session, test_directory, doc_factory):
    """The unfiltered docs browse walks file_group's date index and probes doc's covering index: no file_group
    primary-key probe and no temp sort tree.  Ordering (NULLS LAST) and paging match the ORM path."""
    from modules.docs.lib import _doc_browse_sql

    docs = [doc_factory() for _ in range(3)]
    docs[0].file_group.published_datetime = None
    docs[1].file_group.published_datetime = datetime(2020, 1, 1, tzinfo=timezone.utc)
    docs[2].file_group.published_datetime = datetime(2021, 1, 1, tzinfo=timezone.utc)
    test_session.commit()

    sql = _doc_browse_sql('-published_datetime')
    plan = ' '.join(row[3] for row in test_session.execute(text(f'EXPLAIN QUERY PLAN {sql}'),
                                                            dict(limit=20, offset=0)).fetchall())
    assert 'file_group_published_datetime_idx' in plan, plan
    assert 'SEARCH d USING COVERING INDEX' in plan and '(file_group_id=?)' in plan, plan
    assert 'INTEGER PRIMARY KEY' not in plan, plan
    assert 'TEMP B-TREE' not in plan, plan

    # Newest first, NULL published dates last, same as the filtered ORM path.
    results, total = _search_docs(test_session, )
    assert total == 3
    assert [i['id'] for i in results] == [docs[2].file_group_id, docs[1].file_group_id, docs[0].file_group_id]

    # Paging still works on the fast path.
    results, total = _search_docs(test_session, limit=1, offset=1)
    assert total == 3
    assert [i['id'] for i in results] == [docs[1].file_group_id]

    # Filtered searches are unaffected.
    results, total = _search_docs(test_session, mimetype='application/pdf')
    assert total == 3


def test_find_passages_markers_in_text():
    """Text which itself has highlight markers is read in one pass: a start marker without an end is the end of
    the matches, however many there are."""
    highlighted = f'one {HIGHLIGHT_START}two{HIGHLIGHT_END} three ' + HIGHLIGHT_START * 200_000
    started = time.monotonic()
    matches, total = find_passages(highlighted)
    assert time.monotonic() - started < 5
    assert total == 1 and matches[0]['offset'] == 4
    assert find_passages('no matches') == ([], 0)
    assert find_passages(None) == ([], 0)


def test_find_passages_counts_search_words():
    """The passage with the most of the words searched for is first.  Another form of a word (a plural) is the
    same word: two forms of one word are not a better match than two of the words."""
    def mark(text_):
        for word in ('Departments', 'departments', 'department', 'fire', 'Fires'):
            text_ = text_.replace(f' {word}', f' {HIGHLIGHT_START}{word}{HIGHLIGHT_END}')
        return text_

    filler = 'Nothing of note is said in this sentence. ' * 10
    highlighted = mark(f'{filler} Departments and divisions of the police department. {filler}'
                       f' Do this for the local fire departments. {filler} Fires and fire are one word.')
    matches, total = find_passages(highlighted, words={'fire', 'department'})
    assert total == 3
    assert 'local [[WROLPI_HL]]fire[[/WROLPI_HL]] [[WROLPI_HL]]departments[[/WROLPI_HL]]' in matches[0]['snippet']
    # The others have one of the words each, and are in reading order.
    assert [i['offset'] for i in matches[1:]] == sorted(i['offset'] for i in matches[1:])
    assert 'police' in matches[1]['snippet']
