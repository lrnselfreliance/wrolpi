import datetime
import subprocess
import sys
import zipfile
from types import SimpleNamespace

import pytest
from ebooklib import epub

from modules.docs.extractors import extract_epub, extract_pdf, extract_metadata, extract_docx, extract_odt, \
    extract_doc, extract_cbz, DocMetadata
from wrolpi.files.models import FileGroup


@pytest.mark.asyncio
async def test_extract_epub(test_session, test_directory, example_epub):
    """Metadata can be extracted from an EPUB file."""
    metadata = extract_epub(example_epub)
    assert metadata.title == 'WROLPi Test Book'
    assert metadata.author == 'roland'
    assert metadata.text  # Has text content.
    assert metadata.cover_bytes  # Has a cover image.


@pytest.mark.parametrize(('publication_dates', 'modified', 'expected'), [
    (['1998-06-01'], '2020-07-08T09:10:11Z', '1998-06-01T00:00:00+00:00'),
    ([], '2020-07-08T09:10:11Z', '2020-07-08T09:10:11+00:00'),
    (['2001-02-03T04:05:06-05:00'], None, '2001-02-03T04:05:06-05:00'),
    (['invalid', '1998'], None, '1998-01-01T00:00:00+00:00'),
    (['invalid'], '2020-07-08T09:10:11Z', '2020-07-08T09:10:11+00:00'),
    (['invalid'], 'invalid', None),
    ([], None, None),
])
def test_extract_epub_published_date(tmp_path, publication_dates, modified, expected):
    epub_path = tmp_path / 'dates.epub'
    date_metadata = ''.join(f'<dc:date>{value}</dc:date>' for value in publication_dates)
    if modified:
        date_metadata += f'<meta property="dcterms:modified">{modified}</meta>'
    with zipfile.ZipFile(epub_path, 'w') as archive:
        archive.writestr('mimetype', 'application/epub+zip')
        archive.writestr('META-INF/container.xml', '''
          <container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
            <rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles>
          </container>
        ''')
        archive.writestr('content.opf', f'''
          <package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
            <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
              <dc:identifier id="id">synthetic</dc:identifier>
              <dc:title>Dates Test</dc:title>
              <dc:language>en</dc:language>
              {date_metadata}
            </metadata>
            <manifest><item id="chapter" href="chapter.xhtml" media-type="application/xhtml+xml"/></manifest>
            <spine><itemref idref="chapter"/></spine>
          </package>
        ''')
        archive.writestr('chapter.xhtml', '<html><body><p>Synthetic chapter.</p></body></html>')

    metadata = extract_metadata(SimpleNamespace(mimetype='application/epub+zip', primary_path=epub_path))
    assert metadata.title == 'Dates Test'
    assert 'Synthetic chapter.' in metadata.text
    assert metadata.published_date == (datetime.datetime.fromisoformat(expected) if expected else None)


@pytest.mark.asyncio
async def test_extract_epub_sections(test_session, test_directory, example_epub):
    """extract_epub produces one DocSection per spine item with ascending ordinals."""
    metadata = extract_epub(example_epub)
    assert metadata.sections, 'EPUB should produce at least one section'
    assert all(s.kind == 'epub_spine' for s in metadata.sections)
    # Ordinals should be 0..N-1 and strictly ascending.
    ordinals = [s.ordinal for s in metadata.sections]
    assert ordinals == list(range(len(metadata.sections)))
    # Every section has a label.
    assert all(s.label for s in metadata.sections)


@pytest.mark.asyncio
async def test_extract_epub_ordinals_match_reading_spine_order(test_session, test_directory, tmp_path):
    """Section ordinals must index the EPUB *reading spine*, not the full manifest.

    The JS viewer (epub.html) resolves a deep-linked section via `spine.get(n)`,
    which is only defined for items in the spine. Two ways `get_items_of_type
    (ITEM_DOCUMENT)` diverges from the spine:

    1. An EPUB 3 book lists a `nav.xhtml` (properties=nav) in the manifest but
       excludes it from the spine — doc count > spine count.
    2. The spine declares items in a different order than the manifest, so
       enumerating ITEM_DOCUMENT gives scrambled ordinals even when counts match.

    This test constructs a minimal EPUB exhibiting both conditions and asserts the
    extracted sections are in spine order (by matching spine-only content).
    """
    from ebooklib import epub as epub_lib

    book = epub_lib.EpubBook()
    book.set_identifier('spine-test')
    book.set_title('Spine Test')
    book.set_language('en')

    # Three chapters whose spine order is INTENTIONALLY different from the
    # manifest add order, so ITEM_DOCUMENT (manifest) and spine indices diverge.
    c_first = epub_lib.EpubHtml(title='Opens first', file_name='c_first.xhtml', lang='en')
    c_first.content = '<html><head></head><body><p>OPEN_MARKER</p></body></html>'
    c_middle = epub_lib.EpubHtml(title='Opens middle', file_name='c_middle.xhtml', lang='en')
    c_middle.content = '<html><head></head><body><p>MIDDLE_MARKER</p></body></html>'
    c_last = epub_lib.EpubHtml(title='Opens last', file_name='c_last.xhtml', lang='en')
    c_last.content = '<html><head></head><body><p>LAST_MARKER</p></body></html>'

    # Manifest insertion order: last, first, middle — deliberately scrambled.
    book.add_item(c_last)
    book.add_item(c_first)
    book.add_item(c_middle)

    # EPUB 3 nav (in manifest but NOT in the reading spine). This makes
    # ITEM_DOCUMENT iteration include a doc the viewer's spine.get() won't.
    book.toc = (c_first, c_middle, c_last)
    book.add_item(epub_lib.EpubNcx())
    book.add_item(epub_lib.EpubNav())

    # Spine order: first, middle, last (different from manifest order). Nav excluded.
    book.spine = [c_first, c_middle, c_last]

    epub_path = tmp_path / 'spine_order.epub'
    epub_lib.write_epub(str(epub_path), book)

    from modules.docs.extractors import extract_epub
    metadata = extract_epub(epub_path)

    # Sections must be in spine order: first, middle, last — and must NOT include nav.
    contents = [s.content for s in metadata.sections]
    assert len(contents) == 3, f'Expected 3 spine sections, got {len(contents)}: {contents!r}'
    assert 'OPEN_MARKER' in contents[0], f'ordinal 0 should be the first spine item; got {contents[0]!r}'
    assert 'MIDDLE_MARKER' in contents[1], f'ordinal 1 should be the middle spine item; got {contents[1]!r}'
    assert 'LAST_MARKER' in contents[2], f'ordinal 2 should be the last spine item; got {contents[2]!r}'
    # And none of them should be the nav file.
    assert not any('epub:type' in c for c in contents), 'nav.xhtml must not be a section'


def test_extract_epub_long_section_is_whole(tmp_path):
    """A book which is one long chapter file is stored whole, whatever characters it has.  (A limit on the size
    of the text in memory cut text with a character outside Latin-1 to less than half of it.)"""
    paragraph = '<p>The handbook’s first lesson is patience — observe before acting.</p>'
    book = epub.EpubBook()
    book.set_identifier('long')
    book.set_title('Long')
    book.set_language('en')
    chapter = epub.EpubHtml(title='All of it', file_name='c9.xhtml', lang='en')
    chapter.content = f'<html><body>{paragraph * 4000}<p>The last word is zymurgy.</p></body></html>'
    book.add_item(chapter)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.toc = (chapter,)
    book.spine = [chapter]
    epub_path = tmp_path / 'long.epub'
    epub.write_epub(str(epub_path), book)

    metadata = extract_epub(epub_path)
    section, = metadata.sections
    assert len(section.content) > 200_000
    assert section.content.count('patience') == 4000
    assert section.content.rstrip().endswith('zymurgy.')


def test_resolve_spine_labels_carries_forward_across_split_chapters():
    """When a chapter spans multiple spine items (common in Calibre conversions),
    sections after the TOC-anchored one inherit the chapter label instead of
    falling back to a generic 'Section N'.

    This models real-world books like 'Mountain States Medicinal Plants' where each
    plant's chapter is split across ~5 spine items but the TOC only anchors the first.
    """
    from modules.docs.extractors import _resolve_spine_labels

    href_to_label = {
        'text/mullein_0.xhtml': 'Mullein',
        'text/yarrow_0.xhtml': 'Yarrow',
    }
    # (file_name, get_name) tuples in spine order.
    hrefs = [
        ('front.xhtml', 'front.xhtml'),
        ('text/mullein_0.xhtml', 'text/mullein_0.xhtml'),
        ('text/mullein_1.xhtml', 'text/mullein_1.xhtml'),
        ('text/mullein_2.xhtml', 'text/mullein_2.xhtml'),
        ('text/yarrow_0.xhtml', 'text/yarrow_0.xhtml'),
        ('text/yarrow_1.xhtml', 'text/yarrow_1.xhtml'),
    ]
    labels = _resolve_spine_labels(hrefs, href_to_label)

    # Front matter has no TOC anchor yet — falls back.
    assert labels[0] == 'Section 1'
    # mullein_0 is the TOC-anchored entry for 'Mullein'; the next two inherit it.
    assert labels[1:4] == ['Mullein', 'Mullein', 'Mullein']
    # yarrow_0 flips the carry-forward to the next chapter.
    assert labels[4:6] == ['Yarrow', 'Yarrow']


def test_build_epub_toc_label_map_strips_fragments_and_walks_nested():
    """_build_epub_toc_label_map handles fragments and nested (Section, [children])
    tuples, taking the first label that wins for a given href."""
    from modules.docs.extractors import _build_epub_toc_label_map

    class FakeLink:
        def __init__(self, href, title):
            self.href = href
            self.title = title

    toc = (
        FakeLink('chap1.xhtml', 'Chapter One'),
        # A nested (Section, [children]) tuple — children should be walked.
        (FakeLink('chap2.xhtml', 'Part Two'), [
            FakeLink('chap2.xhtml#sub-a', 'Sub A'),
            FakeLink('chap3.xhtml', 'Chapter Three'),
        ]),
        FakeLink('chap1.xhtml', 'Chapter One Duplicate'),  # first wins
    )
    result = _build_epub_toc_label_map(toc)
    assert result['chap1.xhtml'] == 'Chapter One'
    assert result['chap2.xhtml'] == 'Part Two'  # fragment stripped; first wins
    assert result['chap3.xhtml'] == 'Chapter Three'


@pytest.mark.asyncio
async def test_extract_pdf(test_session, test_directory, example_pdf):
    """Metadata can be extracted from a PDF file."""
    metadata = extract_pdf(example_pdf)
    # PDF may or may not have title metadata; at minimum it should return something.
    assert metadata is not None
    assert isinstance(metadata, DocMetadata)


@pytest.mark.asyncio
async def test_extract_pdf_metadata(test_session, test_directory, example_pdf):
    """PDF extractor extracts page count, date, cover, and text."""
    metadata = extract_pdf(example_pdf)
    assert metadata.title == 'WROLPi Test PDF'
    assert metadata.author == 'roland'
    assert metadata.page_count == 3
    assert metadata.published_date is not None
    assert metadata.cover_bytes
    assert metadata.text


@pytest.mark.asyncio
async def test_extract_pdf_sections(test_session, test_directory, example_pdf):
    """extract_pdf produces one DocSection per page with 1-based ordinals."""
    metadata = extract_pdf(example_pdf)
    assert metadata.sections, 'PDF should produce at least one section'
    assert all(s.kind == 'pdf_page' for s in metadata.sections)
    # Pages are 1-indexed; the test PDF has 3 pages.
    assert [s.ordinal for s in metadata.sections] == [1, 2, 3]
    assert all(s.label == f'Page {s.ordinal}' for s in metadata.sections)


@pytest.mark.asyncio
async def test_extract_docx(test_session, test_directory, example_docx):
    """DOCX extractor extracts text content."""
    metadata = extract_docx(example_docx)
    assert isinstance(metadata, DocMetadata)
    assert metadata.title == 'Word Document'
    assert metadata.text
    assert 'Example Word Document' in metadata.text


@pytest.mark.asyncio
async def test_extract_odt(test_session, test_directory, example_odt):
    """ODT extractor extracts title and text."""
    metadata = extract_odt(example_odt)
    assert metadata.title is not None
    assert metadata.text
    assert 'Test Header' in metadata.text


@pytest.mark.asyncio
async def test_extract_doc(test_session, test_directory, example_doc):
    """DOC extractor extracts title from filename and text if catdoc/textutil available."""
    metadata = extract_doc(example_doc)
    assert metadata.title  # At minimum, title from filename.


@pytest.mark.asyncio
async def test_extract_cbz(test_session, test_directory, example_cbz):
    """CBZ extractor extracts cover image."""
    metadata = extract_cbz(example_cbz)
    assert metadata.cover_bytes is not None
    assert len(metadata.cover_bytes) > 0


@pytest.mark.asyncio
async def test_extract_cbz_comicinfo(test_session, test_directory, example_cbz_metadata):
    """CBZ extractor reads ComicInfo.xml metadata."""
    metadata = extract_cbz(example_cbz_metadata)
    assert metadata.title == 'Bobby Make-Believe #1'
    assert metadata.author == 'Frank King'
    assert metadata.publisher == 'Chicago Tribune'
    assert metadata.description == 'Bobby Make-Believe is a comic strip by Frank King.'
    assert metadata.language == 'en'
    assert metadata.subject == 'Comic Strip'
    assert metadata.page_count == 4
    assert metadata.published_date.year == 1915
    assert metadata.published_date.month == 6
    assert metadata.published_date.day == 15
    assert metadata.cover_bytes is not None


@pytest.mark.asyncio
async def test_extract_cbt(test_session, test_directory, example_cbt):
    """CBT (TAR) extractor extracts cover image."""
    metadata = extract_cbz(example_cbt)
    assert metadata.cover_bytes is not None
    assert len(metadata.cover_bytes) > 0


@pytest.mark.asyncio
async def test_extract_cbr(test_session, test_directory, example_cbr):
    """CBR (RAR) extractor extracts cover image."""
    metadata = extract_cbz(example_cbr)
    assert metadata.cover_bytes is not None
    assert len(metadata.cover_bytes) > 0


@pytest.mark.asyncio
async def test_extract_cb7(test_session, test_directory, example_cb7):
    """CB7 (7z) extractor extracts cover image."""
    metadata = extract_cbz(example_cb7)
    assert metadata.cover_bytes is not None
    assert len(metadata.cover_bytes) > 0


@pytest.mark.asyncio
async def test_extract_metadata_cbt(test_session, test_directory, example_cbt):
    """extract_metadata dispatches CBT files to the comic extractor."""
    fg = FileGroup.from_paths(test_session, example_cbt)
    test_session.flush()
    metadata = extract_metadata(fg)
    assert metadata.cover_bytes is not None
    assert len(metadata.cover_bytes) > 0


@pytest.mark.asyncio
async def test_extract_metadata_cb7(test_session, test_directory, example_cb7):
    """extract_metadata dispatches CB7 files to the comic extractor."""
    fg = FileGroup.from_paths(test_session, example_cb7)
    test_session.flush()
    metadata = extract_metadata(fg)
    assert metadata.cover_bytes is not None
    assert len(metadata.cover_bytes) > 0


@pytest.mark.asyncio
async def test_extract_metadata_dispatches(test_session, test_directory, example_epub):
    """extract_metadata dispatches to the correct extractor based on mimetype."""
    fg = FileGroup.from_paths(test_session, example_epub)
    test_session.flush()

    metadata = extract_metadata(fg)
    assert metadata.title == 'WROLPi Test Book'
    assert metadata.author == 'roland'


def test_api_startup_does_not_import_pymupdf():
    """pymupdf imports onnxruntime (~2s on a Pi 4); only extracting a PDF may import it.  A subprocess, because
    importing `main` registers listeners on the shared app."""
    code = 'import sys, main; print(sorted(i for i in ("pymupdf", "onnxruntime") if i in sys.modules))'
    result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == '[]'
