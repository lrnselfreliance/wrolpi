"""A deep search finds a Doc by any of its words and phrases, not only those at the start of a long Doc."""
from unittest.mock import patch

import pytest

from modules.docs import doc_missing_words_job, enqueue_missing_words_job, MISSING_WORDS_JOB
from modules.docs import lib
from modules.docs.extractors import DocMetadata, DocSection as ExtractedSection
from modules.docs.lib import missing_words, text_with_missing_words, _search_docs
from modules.docs.models import Doc
from modules.docs.test.test_lib import _make_doc_with_sections
from wrolpi import fts
from wrolpi.files.lib import search_files
from wrolpi.jobs import get_jobs, wait_for_job, COMPLETE


def test_missing_words():
    """Only the words the text lacks, once each whatever their case, in sorted order."""
    assert missing_words('The quick fox', ['the quick brown fox', 'Jumps over the LAZY dog; the dog jumps']) \
           == 'brown dog jumps lazy over'
    assert missing_words('all of it', ['all of it']) == ''
    assert missing_words('', []) == ''
    assert missing_words(None, [None, 'word']) == 'word'
    # Words are what the search index would make of the text.
    assert missing_words('', ["don't re-use snake_case v1.2"]) == '2 case don re snake t use v1'
    assert missing_words('', ['Ünïcode naïve']) == 'naïve ünïcode'
    # A long run of letters and digits is not a word.
    assert missing_words('', ['short ' + 'a' * 41]) == 'short'

    # In the indexed text a separator is before every missing word, so no two of them (and not the end of the text
    # and the first of them) are next to each other.
    assert text_with_missing_words('The quick fox', ['the brown fox jumps']) == 'The quick fox\nzq brown zq jumps'
    assert text_with_missing_words('The quick fox', ['quick fox']) == 'The quick fox'
    assert text_with_missing_words('', ['only sections']) == 'zq only zq sections'
    assert text_with_missing_words(None, []) == ''


def test_missing_words_are_limited():
    """A Doc with an enormous vocabulary indexes the first of its words, up to a size."""
    words = [f'word{i:07}' for i in range(100)]
    with patch.object(lib, 'DOC_MISSING_WORDS_MAX_SIZE', 120):
        assert missing_words('', [' '.join(reversed(words))]) == ' '.join(sorted(words[-10:]))


def test_phrase_search():
    """A search of only words and phrases is split into all of its words, and its phrases."""
    assert fts.phrase_search('"root cellar" potatoes') == fts.PhraseSearch(
        words='"root" AND "cellar" AND "potatoes"', phrases=['"root cellar"'])
    assert fts.phrase_search('"liberty of Greece" "high altitude"') == fts.PhraseSearch(
        words='"liberty" AND "of" AND "Greece" AND "high" AND "altitude"',
        phrases=['"liberty of Greece"', '"high altitude"'])
    # A hyphenated word is a phrase, like `translate_websearch` makes it.
    assert fts.phrase_search('wi-fi').phrases == ['"wi fi"']
    # Without a phrase there is nothing the words alone do not find.
    assert fts.phrase_search('root cellar') is None
    assert fts.phrase_search('"cellar"') is None
    assert fts.phrase_search('mother-in-law') is None
    assert fts.phrase_search('') is None and fts.phrase_search(None) is None
    # An OR or an exclusion is not "all of the words and each of the phrases".
    assert fts.phrase_search('"root cellar" OR potatoes') is None
    assert fts.phrase_search('"root cellar" -potatoes') is None
    assert fts.phrase_search('potatoes -"root cellar"') is None


def _model_long_doc(test_directory, refresh_files, name='long.pdf', text='Storing food at home.', pages=None):
    """Refresh a PDF whose extracted text is `text`, the start of what its pages hold."""
    pages = pages or ['Storing food at home.', 'A root cellar keeps potatoes cool.', 'Mullein grows on dry ground.']
    (test_directory / name).write_bytes(b'%PDF-1.4 not really a pdf')
    metadata = DocMetadata(title='Food', text=text, sections=[
        ExtractedSection(kind='pdf_page', ordinal=n, label=f'Page {n}', content=page)
        for n, page in enumerate(pages, 1)])
    return patch('modules.docs.extract_metadata', return_value=metadata)


@pytest.mark.asyncio
async def test_modeler_indexes_missing_words(async_client, test_session, test_directory, refresh_files):
    """A modeled Doc is indexed with its text and then the words of its sections which that text lacks."""
    with _model_long_doc(test_directory, refresh_files):
        await refresh_files()

    doc = test_session.query(Doc).one()
    assert doc.file_group.d_text == 'Storing food at home.\n' + ' '.join(
        f'zq {i}' for i in 'a cellar cool dry ground grows keeps mullein on potatoes root'.split())
    assert doc.text_size == len('Storing food at home.')

    # A word past the start of the text is found by a deep search, and only by a deep search.
    results, total = _search_docs(test_session, search_str='mullein', deep=True)
    assert total == 1 and results[0]['id'] == doc.file_group_id
    assert results[0]['section_hint']['ordinal'] == 3
    assert _search_docs(test_session, search_str='mullein')[1] == 0
    assert _search_docs(test_session, search_str='potatoes mullein food', deep=True)[1] == 1
    assert _search_docs(test_session, search_str='tomatoes', deep=True)[1] == 0

    # Nothing is left for the Job to do.
    enqueue_missing_words_job()
    assert not [i for i in get_jobs() if i['name'] == MISSING_WORDS_JOB]


@pytest.mark.asyncio
async def test_deep_search_finds_phrase_past_the_text(async_client, test_session, test_directory, refresh_files):
    """A phrase which is past the indexed text of a Doc is found in its sections."""
    with _model_long_doc(test_directory, refresh_files):
        await refresh_files()
    fg_id = test_session.query(Doc).one().file_group_id
    # Another Doc has the words, but not next to each other.
    with _model_long_doc(test_directory, refresh_files, name='other.pdf', text='Storing food.',
                         pages=['Storing food.', 'The cellar door. A root vegetable. Potatoes.']):
        await refresh_files()

    def search(search_str, deep=True):
        results, total = _search_docs(test_session, search_str=search_str, deep=deep)
        assert total == len(results)
        return [i['id'] for i in results]

    assert len(search('root cellar')) == 2
    assert search('"root cellar"') == [fg_id]
    assert search('"root cellar"', deep=False) == []
    # The best matching section is where the phrase is.
    results, _ = _search_docs(test_session, search_str='"root cellar"', deep=True)
    assert results[0]['section_hint']['ordinal'] == 2
    # A phrase at the start of the text is found once.
    assert search('"storing food"') and len(search('"storing food"')) == 2
    assert search('"storing food at home"') == [fg_id]
    # Words and several phrases: the Doc has all of them, wherever they are.
    assert search('"root cellar" mullein') == [fg_id]
    assert search('"root cellar" "dry ground" food') == [fg_id]
    assert search('"root cellar" tomatoes') == []
    assert search('"root cellar" "wet ground"') == []
    # Words in the order of the phrase, but not next to each other.
    assert search('"cellar potatoes"') == []


@pytest.mark.asyncio
async def test_missing_words_are_not_phrases(async_client, test_session, test_directory, refresh_files):
    """The missing words are indexed one after another, but no search finds them as a phrase: the Doc does not have
    those phrases."""
    with _model_long_doc(test_directory, refresh_files):
        await refresh_files()
    fg_id = test_session.query(Doc).one().file_group_id

    def docs(search_str):
        return [i['id'] for i in _search_docs(test_session, search_str=search_str, deep=True)[0]]

    def files(search_str):
        return [i['id'] for i in search_files(test_session, search_str, 20, 0, deep=True)[0]]

    for search in (docs, files):
        # Neighbors in the sorted words, and the end of the text with the first of the words.
        for phrase in ('"cool dry"', '"ground grows"', '"mullein on"', '"a cellar"', '"home a"', '"potatoes root"'):
            assert search(phrase) == [], phrase
        # Each of those words is found.
        assert search('cool dry ground grows mullein potatoes root') == [fg_id]
        # Excluding a phrase the Doc does not have does not exclude the Doc.
        assert search('potatoes -"cool dry"') == [fg_id]
    # A phrase of the text is found by both searches, a phrase past it only by the Docs search.
    assert docs('"storing food"') == files('"storing food"') == [fg_id]
    assert docs('"root cellar"') == [fg_id]
    assert files('"root cellar"') == []


@pytest.mark.asyncio
async def test_missing_words_job(async_client, test_session, test_directory):
    """Docs modeled before the missing words were indexed get them from their stored sections."""
    old, old_doc = _make_doc_with_sections(test_session, test_directory, 'old.pdf', 'application/pdf', [
        (1, 'Page 1', 'Storing food at home.'), (2, 'Page 2', 'A root cellar keeps potatoes cool.')])
    old.d_text = 'Storing food at home.'
    text_only, text_only_doc = _make_doc_with_sections(
        test_session, test_directory, 'letter.odt', 'application/vnd.oasis.opendocument.text', [])
    text_only.d_text = 'Dear reader.'
    empty, empty_doc = _make_doc_with_sections(test_session, test_directory, 'scan.pdf', 'application/pdf', [])
    empty.d_text = None
    test_session.commit()
    assert old_doc.text_size is None
    assert _search_docs(test_session, search_str='potatoes', deep=True)[1] == 0

    # The modeler queues the Job once.
    enqueue_missing_words_job()
    enqueue_missing_words_job()
    job, = [i for i in get_jobs() if i['name'] == MISSING_WORDS_JOB]
    assert (await wait_for_job(job['id']))['status'] == COMPLETE

    test_session.expire_all()
    assert old.d_text == 'Storing food at home.\nzq a zq cellar zq cool zq keeps zq potatoes zq root'
    assert old_doc.text_size == len('Storing food at home.')
    assert (text_only.d_text, text_only_doc.text_size) == ('Dear reader.', len('Dear reader.'))
    assert (empty.d_text, empty_doc.text_size) == (None, 0)
    assert _search_docs(test_session, search_str='potatoes', deep=True)[1] == 1
    assert _search_docs(test_session, search_str='"root cellar"', deep=True)[1] == 1

    # Done Docs are not done again: a second run changes nothing and no Job is queued.
    await doc_missing_words_job()
    test_session.expire_all()
    assert old.d_text == 'Storing food at home.\nzq a zq cellar zq cool zq keeps zq potatoes zq root'
    enqueue_missing_words_job()
    assert len([i for i in get_jobs() if i['name'] == MISSING_WORDS_JOB]) == 1
