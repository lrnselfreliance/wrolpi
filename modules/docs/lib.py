import html
import logging
import os
import pathlib
import re
from typing import List, Optional

from sqlalchemy import asc, desc, func, nullslast, text, column, bindparam, Integer, Float
from sqlalchemy.orm import Session

from wrolpi import fts
from wrolpi.collections.models import Collection
from wrolpi.collections.types import collection_type_registry
from wrolpi.errors import ValidationError, InvalidOrderBy
from wrolpi.files.lib import split_path_stem_and_suffix, get_mimetype, cached_search_total, \
    search_filter_cache_key
from wrolpi.tags import TagFile, tag_names_to_file_group_sub_select

logger =logging.getLogger(__name__)

# Register author and subject collection types.
collection_type_registry.register(
    'author',
    lambda n: bool(n and n.strip()),
    'Non-empty author name'
)

collection_type_registry.register(
    'subject',
    lambda n: bool(n and n.strip()),
    'Non-empty subject name'
)

# Junk author patterns to reject.
JUNK_AUTHORS = {
    'administrator', 'admin', 'unknown', 'preferred customer', 'user',
    'owner', 'default', 'none', 'n/a', 'na', 'test', 'root',
}

JUNK_SUBJECTS = {
    'unknown', 'n/a', 'na', 'none', 'test', 'default',
}

# Regex for URL-like strings.
URL_PATTERN = re.compile(r'https?://|www\.|\.com|\.org|\.net')

# Matches year ranges like 1483-1546, -1938, 1564-1616.
YEAR_RANGE_PATTERN = re.compile(r'^-?\d{0,4}-?\d{4}$')

# Matches bracket suffixes like [from old catalog].
BRACKET_SUFFIX_PATTERN = re.compile(r'\s*\]?\s*\[.*$')

# Matches trailing birth-death years like 1843-1920 at end of string.
TRAILING_YEARS_PATTERN = re.compile(r'\s+\d{4}-\d{4}$')

# Matches pure numeric/code patterns: 00110001, 062447, 105642-01, 01/2004.
NUMERIC_CODE_PATTERN = re.compile(r'^\d[\d\-/]*$')

# Matches date strings like "14 June 2006".
DATE_STRING_PATTERN = re.compile(r'^\d{1,2}\s+\w+\s+\d{4}$')

# Matches the end of a sentence which is followed by another.
SENTENCE_BREAK_PATTERN = re.compile(r'[.!?]\s+[^\W\d_]')

# A longer subject is not a subject heading.
MAX_SUBJECT_LENGTH = 150

# A subject heading with periods in it can have this many words, more are sentences.
MAX_HEADING_WORDS = 12

# Matches HTML entities like &bull; or &amp;
HTML_ENTITY_PATTERN = re.compile(r'&\w+;')

# Matches initials pattern like J.K. (used to avoid stripping trailing period).
INITIALS_PATTERN = re.compile(r'\.\w\.')


def normalize_author(author: str) -> Optional[str]:
    """Clean an author string before validation."""
    if not author or not author.strip():
        return None
    author = author.strip()

    # Remove bracket suffixes like [from old catalog].
    author = BRACKET_SUFFIX_PATTERN.sub('', author)

    # Strip surrounding quotes.
    if len(author) >= 2 and author[0] == '"' and author[-1] == '"':
        author = author[1:-1]
    # Also strip leading quote left after bracket removal.
    if author.startswith('"'):
        author = author[1:]

    # Remove surrounding parentheses.
    if len(author) >= 2 and author[0] == '(' and author[-1] == ')':
        author = author[1:-1]

    # Remove trailing birth-death years.
    author = TRAILING_YEARS_PATTERN.sub('', author)

    # Strip trailing period, but not if it's part of initials (e.g. J.K.).
    if author.endswith('.') and not INITIALS_PATTERN.search(author):
        author = author[:-1]

    # Strip trailing comma.
    author = author.rstrip(',')

    # Title-case for consistent casing.
    author = author.title()

    author = author.strip()
    return author if author else None


def normalize_subject(subject: str) -> Optional[str]:
    """Clean a subject string before validation."""
    if not subject or not subject.strip():
        return None
    subject = subject.strip()

    # Decode HTML entities.
    subject = html.unescape(subject)

    # A name never contains line breaks or runs of spaces.
    subject = ' '.join(subject.split())

    # Title-case for consistent casing.
    subject = subject.title()

    return subject if subject else None


# Matches pure digits.
PURE_DIGITS_PATTERN = re.compile(r'^\d+$')

# Matches any letter character.
HAS_LETTER_PATTERN = re.compile(r'[a-zA-Z]')


def is_valid_author(author: str) -> bool:
    """Check if an author string looks like a real author name."""
    if not author or not author.strip():
        return False
    author = author.strip()
    if len(author) > 100:
        return False
    if len(author) < 2:
        return False
    if author.lower() in JUNK_AUTHORS:
        return False
    if URL_PATTERN.search(author):
        return False
    # Reject pure year ranges and numbers.
    if YEAR_RANGE_PATTERN.match(author):
        return False
    if PURE_DIGITS_PATTERN.match(author):
        return False
    # Reject strings with no letter characters.
    if not HAS_LETTER_PATTERN.search(author):
        return False
    return True


def is_valid_subject(subject: str) -> bool:
    """Check if a subject string looks like a real subject."""
    if not subject or not subject.strip():
        return False
    subject = subject.strip()
    if len(subject) < 2:
        return False
    if len(subject) > MAX_SUBJECT_LENGTH:
        return False
    if subject.lower() in JUNK_SUBJECTS:
        return False
    if URL_PATTERN.search(subject):
        return False
    # Reject pure numeric/code patterns.
    if NUMERIC_CODE_PATTERN.match(subject):
        return False
    # Reject date strings.
    if DATE_STRING_PATTERN.match(subject):
        return False
    # Reject strings with HTML entities.
    if HTML_ENTITY_PATTERN.search(subject):
        return False
    return True


# Splits multiple authors on common separators.
AUTHOR_SPLIT_PATTERN = re.compile(r'[;&]|,\s*(?:and|&)\s*|,\s+')


def split_authors(author_str: str) -> List[str]:
    """Split an author string that may contain multiple authors."""
    if not author_str:
        return []
    # Split on common separators.
    authors = AUTHOR_SPLIT_PATTERN.split(author_str)
    return [a.strip() for a in authors if a.strip()]


# Splits multiple subjects on semicolons and bare commas.
SUBJECT_SPLIT_PATTERN = re.compile(r';|,(?!\s)')


def split_subjects(subject_str: str) -> List[str]:
    """Split a subject string that may contain multiple subjects."""
    if not subject_str:
        return []
    # Split on semicolons and bare commas (comma NOT followed by a space).
    subjects = SUBJECT_SPLIT_PATTERN.split(subject_str)
    return [s.strip() for s in subjects if s.strip()]


def is_prose_subject(subject_str: str) -> bool:
    """Return True if a Subject field holds prose, like an abstract, rather than subjects.

    This must be given the whole field: an abstract can contain semicolons, and its pieces may be short enough to
    look like subjects."""
    for subject in split_subjects(subject_str):
        if len(subject.splitlines()) > 1 or len(subject) > MAX_SUBJECT_LENGTH:
            return True
        # Headings like "United States. Congress. House" have periods too, but are short.
        if SENTENCE_BREAK_PATTERN.search(subject) and len(subject.split()) > MAX_HEADING_WORDS:
            return True
    return False


def get_or_create_author_collection(session: Session, author_name: str) -> Optional[Collection]:
    """Find or create a Collection for an author."""
    if not author_name or not author_name.strip():
        return None

    author_name = author_name.strip()
    collection = session.query(Collection).filter(
        # Both sides use SQLite's lower(), which folds only ASCII; Python's lower() would miss 'Édouard'.
        func.lower(Collection.name) == func.lower(author_name),
        Collection.kind == 'author',
    ).first()
    if not collection:
        collection = Collection(name=author_name, kind='author')
        session.add(collection)
        session.flush()
        logger.debug(f'Created author collection: {author_name}')
    return collection


def get_or_create_subject_collection(session: Session, subject_name: str) -> Optional[Collection]:
    """Find or create a Collection for a subject."""
    if not subject_name or not subject_name.strip():
        return None

    subject_name = subject_name.strip()
    collection = session.query(Collection).filter(
        # Both sides use SQLite's lower(), which folds only ASCII; Python's lower() would miss 'Édouard'.
        func.lower(Collection.name) == func.lower(subject_name),
        Collection.kind == 'subject',
    ).first()
    if not collection:
        collection = Collection(name=subject_name, kind='subject')
        session.add(collection)
        session.flush()
        logger.debug(f'Created subject collection: {subject_name}')
    return collection


async def search_authors_by_name(session: Session, name: str, limit: int = 5) -> List[dict]:
    """Search for author collections by partial name."""
    collections = session.query(Collection) \
        .filter(Collection.kind == 'author') \
        .filter(Collection.name.ilike(f'%{name}%')) \
        .order_by(asc(Collection.name)) \
        .limit(limit) \
        .all()
    return [{'id': c.id, 'name': c.name} for c in collections]


async def search_subjects_by_name(session: Session, name: str, limit: int = 5) -> List[dict]:
    """Search for subject collections by partial name."""
    collections = session.query(Collection) \
        .filter(Collection.kind == 'subject') \
        .filter(Collection.name.ilike(f'%{name}%')) \
        .order_by(asc(Collection.name)) \
        .limit(limit) \
        .all()
    return [{'id': c.id, 'name': c.name} for c in collections]


def discover_calibre_cover(ebook_path: pathlib.Path):
    """Calibre puts a cover file in a directory which contains only one ebook (but multiple formats of the ebook),
    this function will return the path of the cover if the ebook_path is in such a situation."""
    if not ebook_path.is_file():
        raise ValueError(f'Invalid ebook path {ebook_path}')

    paths = list(ebook_path.parent.iterdir())

    ebook_path_stem, _ = split_path_stem_and_suffix(ebook_path)

    cover = None
    for path in paths:
        stem, suffix = split_path_stem_and_suffix(path)
        if path.is_dir():
            # We don't care about sub directories.
            continue
        if stem == ebook_path_stem:
            # This is one of the formats of the ebook.
            continue
        if path.name == 'metadata.opf':
            # Metadata, this is expected in a Calibre book directory.
            continue
        if stem == 'cover' and get_mimetype(path).startswith('image/'):
            # Discovered the cover.
            cover = path
            continue
        # Some file that does not match the ebook stem, metadata, or cover.  This must not be a Calibre book directory.
        return None
    return cover


def get_statistics(session: Session) -> dict:
    """Get doc statistics."""
    from .models import Doc
    from wrolpi.files.models import FileGroup

    total = session.query(func.count(Doc.id)).scalar() or 0
    total_size = session.query(func.sum(Doc.size)).scalar() or 0

    epub_count = session.query(func.count(Doc.id)).join(FileGroup).filter(
        FileGroup.mimetype.startswith('application/epub')).scalar() or 0
    pdf_count = session.query(func.count(Doc.id)).join(FileGroup).filter(
        FileGroup.mimetype == 'application/pdf').scalar() or 0

    author_count = session.query(func.count(Collection.id)).filter(
        Collection.kind == 'author').scalar() or 0
    subject_count = session.query(func.count(Collection.id)).filter(
        Collection.kind == 'subject').scalar() or 0

    return dict(statistics=dict(
        doc_count=total,
        epub_count=epub_count,
        pdf_count=pdf_count,
        other_count=total - epub_count - pdf_count,
        total_size=total_size,
        author_count=author_count,
        subject_count=subject_count,
    ))


def _doc_response(doc) -> dict:
    """Build a JSON response dict for a Doc."""
    file_group = doc.file_group.__json__()
    return {
        'file_group': file_group,
        'doc': {
            'id': doc.id,
            'publisher': doc.publisher,
            'language': doc.language,
            'page_count': doc.page_count,
            'subject': doc.subject,
            'description': doc.description,
            'size': doc.size,
        }
    }


def _get_doc(session, file_group_id: int, skip_viewed: bool = False):
    from .models import Doc
    doc = session.query(Doc).options(*Doc.json_options()).filter_by(file_group_id=file_group_id).one_or_none()
    if not doc:
        raise ValidationError(f'Doc with file_group_id {file_group_id} not found')
    if not skip_viewed:
        doc.file_group.set_viewed()
    return doc


# The orders a Docs search accepts; a `-` prefix is descending, like the other searches.
DOC_ORDERS = ('rank', '-rank', 'published_datetime', '-published_datetime', 'size', '-size', 'title', '-title')

# ORDER BY clauses for the unfiltered docs browse.  Only orderings that walk a `file_group` index
# qualify; the rest keep the ORM query.
DOC_BROWSE_ORDERS = {
    '-published_datetime': 'fg.published_datetime DESC NULLS LAST, fg.id DESC',
}


def _doc_browse_sql(order_by: str) -> Optional[str]:
    """SQL for a page of FileGroup ids when browsing docs with no filters, or None when `order_by` has no fast path.

    CROSS JOIN pins file_group as the outer table: SQLite walks its index in sort order and probes doc's covering
    (file_group_id) index, so no file_group row is read for the sort key."""
    order = DOC_BROWSE_ORDERS.get(order_by)
    if not order:
        return None
    return f'''SELECT fg.id AS id FROM file_group fg CROSS JOIN doc d ON d.file_group_id = fg.id
        ORDER BY {order} LIMIT :limit OFFSET :offset'''


def _docs_match_sql(search_str: str, match: str, deep: bool) -> tuple[str, dict]:
    """The SELECT of the FileGroups (id, ts_rank) which match a Docs search, and its parameters.

    A long Doc is indexed as the start of its text and then only the words of the rest (see `missing_words`), so
    the FileGroup index cannot find a phrase past that start.  A deep search for phrases also takes the Docs which
    have every word of the search and have each phrase in a section."""
    sql = 'SELECT rowid AS id, -rank AS ts_rank FROM file_group_fts WHERE file_group_fts MATCH :fts_match'
    params = dict(fts_match=match)
    phrase_search = fts.phrase_search(search_str) if deep else None
    if not phrase_search:
        return sql, params

    # `+rowid`: without it FTS5 looks up each id on its own, which is far slower than checking the ids of the
    # matches against the (once computed) lists.
    with_phrases = []
    for number, phrase in enumerate(phrase_search.phrases):
        params[f'fts_phrase_{number}'] = phrase
        with_phrases.append(f'''
            SELECT d.file_group_id FROM doc_section_fts
            JOIN doc_section ds INDEXED BY doc_section_id_doc_id_idx ON ds.id = doc_section_fts.rowid
            JOIN doc d ON d.id = ds.doc_id
            WHERE doc_section_fts MATCH :fts_phrase_{number}''')
    params['fts_words'] = phrase_search.words
    sql = f'''{sql}
        UNION ALL
        SELECT rowid AS id, -rank AS ts_rank FROM file_group_fts
        WHERE file_group_fts MATCH :fts_words
          AND +rowid IN ({" INTERSECT ".join(with_phrases)})
          AND +rowid NOT IN (SELECT rowid FROM file_group_fts WHERE file_group_fts MATCH :fts_match)'''
    return sql, params


def _search_docs(session: Session, search_str=None, author=None, subject=None, language=None, mimetype=None,
                 limit=20, offset=0, order_by=None, tag_names=None, deep=False, any_tag=False):
    """Search Docs.  Without `order_by`, the most relevant Docs are first when searching, otherwise the newest."""
    from .models import Doc
    from wrolpi.files.models import FileGroup

    if order_by and order_by not in DOC_ORDERS:
        raise InvalidOrderBy(f'Invalid order_by {order_by}')

    # Deep search matches all FTS columns (including d_text, the document contents); the default matches only
    # the much smaller a/b/c columns.
    match = fts.translate_websearch(search_str, None if deep else fts.ABC_COLUMNS) if search_str else None
    if search_str and match is None:
        # Nothing to search (punctuation or stopwords only); match nothing, like an empty websearch_to_tsquery.
        return [], 0

    query = session.query(FileGroup).options(*FileGroup.json_options()).join(Doc, Doc.file_group_id == FileGroup.id)

    fts_sq = None
    if match is not None:
        fts_sql, fts_params = _docs_match_sql(search_str, match, deep)
        fts_sq = text(fts_sql) \
            .bindparams(**fts_params) \
            .columns(column('id', Integer), column('ts_rank', Float)) \
            .alias('fts')
        query = query.join(fts_sq, fts_sq.c.id == FileGroup.id)

    if author:
        query = query.filter(FileGroup.b_text.ilike(f'%{author}%'))

    if subject:
        query = query.filter(Doc.subject.ilike(f'%{subject}%'))

    if language:
        query = query.filter(Doc.language == language)

    if mimetype:
        query = query.filter(FileGroup.mimetype.startswith(mimetype))

    if any_tag and tag_names:
        raise ValidationError('Cannot use both tag_names and any_tag.')
    if tag_names:
        # A Doc must have every Tag, like the other searches.
        tags_sub_select, tags_params = tag_names_to_file_group_sub_select(tag_names, dict())
        tagged_fg_ids = text(tags_sub_select).bindparams(**tags_params) \
            .columns(column('file_group_id', Integer))
        query = query.filter(FileGroup.id.in_(tagged_fg_ids))
    elif any_tag:
        query = query.filter(FileGroup.id.in_(session.query(TagFile.file_group_id)))

    unfiltered = not (search_str or author or subject or language or mimetype or tag_names or any_tag)
    if unfiltered:
        total = cached_search_total(
            search_filter_cache_key('docs'),
            lambda: session.query(func.count(Doc.id)).scalar() or 0,
        )
    else:
        cache_key = search_filter_cache_key(
            'docs', search_str=search_str, author=author, subject=subject,
            language=language, mimetype=mimetype, tag_names=tag_names, deep=deep, any_tag=any_tag,
        )
        # Count before ORDER BY / LIMIT; cache by filters not page.
        total = cached_search_total(cache_key, lambda q=query: q.count())

    # Ordering.  Rank needs a search; without one, the newest Docs are first.
    if not order_by:
        order_by = 'rank' if fts_sq is not None else '-published_datetime'
    elif order_by in ('rank', '-rank') and fts_sq is None:
        order_by = '-published_datetime'
    direction = desc if order_by.startswith('-') else asc
    order_key = order_by.lstrip('-')
    if order_key == 'rank':
        # `rank` is the most relevant first (highest ts_rank), `-rank` the least relevant first.
        rank_direction = asc if order_by.startswith('-') else desc
        query = query.order_by(rank_direction(fts_sq.c.ts_rank), rank_direction(FileGroup.id))
    elif order_key == 'published_datetime':
        query = query.order_by(nullslast(direction(FileGroup.published_datetime)), direction(FileGroup.id))
    elif order_key == 'size':
        query = query.order_by(nullslast(direction(Doc.size)), direction(FileGroup.id))
    elif order_key == 'title':
        # The title the user sees, ignoring case (a_text is the indexed words, and may be empty).
        query = query.order_by(nullslast(direction(FileGroup.title.collate('NOCASE'))), direction(FileGroup.id))

    browse_sql = _doc_browse_sql(order_by) if unfiltered else None
    if browse_sql:
        fg_ids = [i for i, in session.execute(text(browse_sql), dict(limit=limit, offset=offset)).fetchall()]
        by_id = {fg.id: fg for fg in session.query(FileGroup).options(*FileGroup.json_options())
                 .filter(FileGroup.id.in_(fg_ids))} if fg_ids else {}
        file_groups = [by_id[i] for i in fg_ids]
    else:
        file_groups = query.offset(offset).limit(limit).all()
    fg_ids = [fg.id for fg in file_groups]
    results = [fg.__json__() for fg in file_groups]

    if search_str and fg_ids:
        hints = _fetch_section_hints(session, fg_ids, search_str)
        for r in results:
            hint = hints.get(r['id'])
            if hint:
                r['section_hint'] = hint

    return results, total


def _fetch_section_hints(session, file_group_ids, search_str):
    """For each matching Doc, return the best-ranking DocSection for `search_str`.

    Returns a mapping of file_group_id -> {kind, ordinal, label, snippet}.
    """
    if not file_group_ids:
        return {}

    match = fts.translate_websearch(search_str)
    if match is None:
        return {}

    # FTS5 auxiliary functions (snippet, rank) must be evaluated in the innermost SELECT that scans the
    # FTS table; the window function must live in a separate outer layer.
    # The match is limited to each requested doc's range of section rowids (read from covering indexes): a common
    # word matches thousands of sections elsewhere in the library, and joining each to its large row is slow cold.
    # One range per doc, not one lookup per section: FTS5 runs the whole MATCH again for every lookup.  A doc's
    # sections are inserted together, so the range rarely holds another doc's; `ds.doc_id` drops those.
    sql = text('''
        WITH page AS (
            SELECT s.doc_id AS doc_id, MIN(s.id) AS first_id, MAX(s.id) AS last_id
            FROM doc page_doc
            JOIN doc_section s ON s.doc_id = page_doc.id
            WHERE page_doc.file_group_id IN :ids
            GROUP BY s.doc_id
        )
        SELECT fg_id, kind, ordinal, label, snippet FROM (
            SELECT fg_id, kind, ordinal, label, snippet,
                   row_number() OVER (PARTITION BY fg_id
                                      ORDER BY fts_rank ASC, ordinal ASC) AS rn
            FROM (
                SELECT d.file_group_id AS fg_id,
                       ds.kind AS kind,
                       ds.ordinal AS ordinal,
                       ds.label AS label,
                       snippet(doc_section_fts, 0, '[[WROLPI_HL]]', '[[/WROLPI_HL]]', '…', 20) AS snippet,
                       doc_section_fts.rank AS fts_rank
                FROM page
                CROSS JOIN doc_section_fts
                JOIN doc_section ds ON ds.id = doc_section_fts.rowid
                JOIN doc d ON d.id = ds.doc_id
                WHERE doc_section_fts MATCH :q
                  AND doc_section_fts.rowid BETWEEN page.first_id AND page.last_id
                  AND ds.doc_id = page.doc_id
            )
        ) WHERE rn = 1
    ''').bindparams(bindparam('ids', expanding=True))
    rows = session.execute(sql, {'q': match, 'ids': list(file_group_ids)}).fetchall()
    hints = {}
    for row in rows:
        hints[row.fg_id] = {
            'kind': row.kind,
            'ordinal': row.ordinal,
            'label': row.label,
            'snippet': row.snippet,
        }
    return hints


# A word as the FTS5 unicode61 tokenizer splits text: a run of letters and digits.
DOC_WORD = re.compile(r'[^\W_]+')
# The most characters of missing words indexed for one Doc.
DOC_MISSING_WORDS_MAX_SIZE = 200_000
# Longer runs are not words anyone searches for (hashes, encoded data).
DOC_WORD_MAX_LENGTH = 40
# Indexed before each missing word.  The index knows words by their position, and punctuation has none: without a
# word between them, two missing words (or the end of the text and the first missing word) are a phrase to it.
DOC_MISSING_WORD_SEPARATOR = 'zq'


def missing_words(text_: str, contents) -> str:
    """Every word of `contents` (the text of each section of a Doc) which `text_` does not have, once each.

    Only the start of a long Doc is indexed as text.  With these words after it, a search finds the Doc by any
    word it has, however far into it.  Sorted, so the same Doc always gives the same words."""
    have = {i.lower() for i in DOC_WORD.findall(text_ or '')}
    missing, size = set(), 0
    for content in contents:
        for word in DOC_WORD.findall((content or '').lower()):
            if word in have or word in missing or len(word) > DOC_WORD_MAX_LENGTH:
                continue
            if size + len(word) + 1 > DOC_MISSING_WORDS_MAX_SIZE:
                return ' '.join(sorted(missing))
            missing.add(word)
            size += len(word) + 1
    return ' '.join(sorted(missing))


def text_with_missing_words(text_: str, contents) -> str:
    """The text a Doc is indexed with: its text, then the words of its sections which that text lacks.

    `DOC_MISSING_WORD_SEPARATOR` is before each of those words, so a phrase only matches in the text."""
    text_ = text_ or ''
    words = missing_words(text_, contents)
    if not words:
        return text_
    words = ' '.join(f'{DOC_MISSING_WORD_SEPARATOR} {i}' for i in words.split(' '))
    return f'{text_}\n{words}' if text_ else words


def index_missing_words(session: Session, doc_id: int):
    """Index the words of a Doc's sections which its indexed text lacks, for a Doc modeled before those words were
    indexed.  Its sections are read from the database: the file is not extracted again."""
    row = session.execute(text('''
        SELECT fg.id AS file_group_id, fg.d_text AS d_text
        FROM doc d JOIN file_group fg ON fg.id = d.file_group_id
        WHERE d.id = :doc_id AND d.text_size IS NULL
    '''), dict(doc_id=doc_id)).one_or_none()
    if row is None:
        return
    text_ = row.d_text or ''
    contents = session.execute(text('SELECT content FROM doc_section WHERE doc_id = :doc_id ORDER BY ordinal'),
                               dict(doc_id=doc_id))
    indexed = text_with_missing_words(text_, (i.content for i in contents))
    if indexed != text_:
        session.execute(text('UPDATE file_group SET d_text = :d_text WHERE id = :id'),
                        dict(d_text=indexed, id=row.file_group_id))
    session.execute(text('UPDATE doc SET text_size = :text_size WHERE id = :doc_id'),
                    dict(text_size=len(text_), doc_id=doc_id))


# The most characters of sections returned by one read when the request does not say.
DOC_SECTIONS_DEFAULT_SIZE = 50_000
DOC_SECTIONS_MAX_SIZE = 1_000_000

# The kind of the one section of a Doc which was not split into sections: its indexed text.
TEXT_SECTION_KIND = 'text'


def _get_doc_id(session: Session, file_group_id: int) -> int:
    """The id of the Doc of a FileGroup, without loading either."""
    doc_id = session.execute(text('SELECT id FROM doc WHERE file_group_id = :file_group_id'),
                             dict(file_group_id=file_group_id)).scalar()
    if doc_id is None:
        raise ValidationError(f'Doc with file_group_id {file_group_id} not found')
    return doc_id


def _doc_has_sections(session: Session, doc_id: int) -> bool:
    return session.execute(text('SELECT 1 FROM doc_section WHERE doc_id = :doc_id LIMIT 1'),
                           dict(doc_id=doc_id)).scalar() is not None


def _doc_indexed_text(session: Session, file_group_id: int) -> Optional[str]:
    """The text a Doc was indexed with.  This is all the text there is of a Doc without sections (DOCX, ODT, ...);
    it was cut at `FILE_MAX_TEXT_SIZE` and its lines were wrapped."""
    return session.execute(text('SELECT d_text FROM file_group WHERE id = :file_group_id'),
                           dict(file_group_id=file_group_id)).scalar() or None


def get_doc_outline(session: Session, file_group_id: int) -> dict:
    """The sections of a Doc in reading order, with the size of each in characters but without its text.

    An EPUB has a section per spine item (0-based), a PDF has a section per page which has text (1-based)."""
    doc_id = _get_doc_id(session, file_group_id)
    rows = session.execute(text('''
        SELECT ordinal, label, kind, length(content) AS size
        FROM doc_section
        WHERE doc_id = :doc_id
        ORDER BY ordinal
    '''), dict(doc_id=doc_id)).fetchall()
    sections = [dict(ordinal=i.ordinal, label=i.label, kind=i.kind, size=i.size or 0) for i in rows]
    if not sections and (indexed_text := _doc_indexed_text(session, file_group_id)):
        sections = [dict(ordinal=0, label=None, kind=TEXT_SECTION_KIND, size=len(indexed_text))]
    return dict(sections=sections, total_size=sum(i['size'] for i in sections))


def read_doc_sections(session: Session, file_group_id: int, ordinal: int,
                      max_size: int = DOC_SECTIONS_DEFAULT_SIZE) -> dict:
    """The text of consecutive sections of a Doc, from the first section at or after `ordinal`.

    Only whole sections are returned: as many as fit in `max_size` characters, but always one.  `next_ordinal` is
    where the next read continues, or None after the last section."""
    doc_id = _get_doc_id(session, file_group_id)
    max_size = max(1, min(max_size, DOC_SECTIONS_MAX_SIZE))

    if not _doc_has_sections(session, doc_id):
        sections = []
        if ordinal <= 0 and (indexed_text := _doc_indexed_text(session, file_group_id)):
            sections = [dict(ordinal=0, label=None, kind=TEXT_SECTION_KIND, size=len(indexed_text),
                             content=indexed_text)]
        return dict(sections=sections, next_ordinal=None)

    # The rows are read one at a time, so a read near the start of a large book does not load the rest of it.
    result = session.execute(text('''
        SELECT ordinal, label, kind, content
        FROM doc_section
        WHERE doc_id = :doc_id AND ordinal >= :ordinal
        ORDER BY ordinal
    '''), dict(doc_id=doc_id, ordinal=ordinal))
    sections, size, next_ordinal = [], 0, None
    try:
        for row in result:
            content = row.content or ''
            if sections and size + len(content) > max_size:
                next_ordinal = row.ordinal
                break
            size += len(content)
            sections.append(dict(ordinal=row.ordinal, label=row.label, kind=row.kind, size=len(content),
                                 content=content))
    finally:
        result.close()
    return dict(sections=sections, next_ordinal=next_ordinal)


# The markers around each matched word in a snippet.
HIGHLIGHT_START, HIGHLIGHT_END = '[[WROLPI_HL]]', '[[/WROLPI_HL]]'
# Matched words this many characters or less after the first of a passage are in that passage.
DOC_MATCH_PASSAGE_SIZE = 200
# The characters of text given before and after the matched words of a passage.
DOC_MATCH_CONTEXT = 120
DOC_SECTION_MATCHES_DEFAULT = 3
DOC_SECTION_MATCHES_MAX = 50


def _passage_snippet(content: str, hits: List[tuple]) -> str:
    """The text around the matched words (`hits`, the start and end of each) of one passage, cut at spaces, with
    each matched word between the highlight markers."""
    start, end = max(hits[0][0] - DOC_MATCH_CONTEXT, 0), min(hits[-1][1] + DOC_MATCH_CONTEXT, len(content))
    if start and (space := content.find(' ', start, hits[0][0])) != -1:
        start = space + 1
    if end < len(content) and (space := content.rfind(' ', hits[-1][1], end)) != -1:
        end = space
    parts, position = ['…'] if start else [], start
    for hit_start, hit_end in hits:
        parts.extend((content[position:hit_start], HIGHLIGHT_START, content[hit_start:hit_end], HIGHLIGHT_END))
        position = hit_end
    parts.append(content[position:end])
    if end < len(content):
        parts.append('…')
    return ''.join(parts)


# A matched word is a form of the search word it shares at least this many first characters with.
DOC_WORD_FORM_PREFIX = 3


def _searched_word(matched: str, words) -> str:
    """The word of a search which `matched` is a form of (the index matches "departments" for "department"), or
    `matched` itself.  It is the search word which shares the most first characters with it."""
    best, best_size = matched, 0
    for word in words:
        size = len(os.path.commonprefix((matched, word)))
        if size > best_size and size >= min(DOC_WORD_FORM_PREFIX, len(matched), len(word)):
            best, best_size = word, size
    return best


def find_passages(highlighted: str, limit: int = DOC_SECTION_MATCHES_DEFAULT,
                  words=None) -> tuple[List[dict], int]:
    """The passages of a text which match a search, and how many there are.  `highlighted` is the whole text
    with every matched word between the highlight markers (FTS5 `highlight()`), `words` the lowercase words
    searched for.

    Matched words close together are one passage.  Each has the `offset` of its first matched word in the text
    (without markers) and a `snippet`.  The passages with the most of the words searched for are first: all the
    words of a search together are a better match than one of them repeated, in any of its forms.  Then they are
    in reading order."""
    words = words or ()
    highlighted = highlighted or ''
    # One pass over the text, which may be millions of characters and may itself have a marker in it: a start
    # marker with no end marker after it ends the scan.
    parts, hits, size, position = [], [], 0, 0
    while (start := highlighted.find(HIGHLIGHT_START, position)) != -1:
        end = highlighted.find(HIGHLIGHT_END, start)
        if end == -1:
            break
        before, hit = highlighted[position:start], highlighted[start + len(HIGHLIGHT_START):end]
        size += len(before)
        hits.append((size, size + len(hit)))
        size += len(hit)
        parts.extend((before, hit))
        position = end + len(HIGHLIGHT_END)
    if not hits:
        return [], 0
    parts.append(highlighted[position:])
    content = ''.join(parts)

    passages = [[hits[0]]]
    for hit in hits[1:]:
        if hit[0] - passages[-1][0][0] <= DOC_MATCH_PASSAGE_SIZE:
            passages[-1].append(hit)
        else:
            passages.append([hit])
    total = len(passages)

    def different_words(passage) -> int:
        # A matched phrase is one highlight of several words.
        matched = {j for a, b in passage for j in DOC_WORD.findall(content[a:b].lower())}
        return len({_searched_word(j, words) for j in matched})

    passages.sort(key=lambda i: (-different_words(i), i[0][0]))
    return [dict(offset=i[0][0], snippet=_passage_snippet(content, i)) for i in passages[:limit]], total


def _search_words(search_str: str) -> set:
    return set(DOC_WORD.findall((search_str or '').lower()))


def _section_match(row, matches_limit: int, words) -> dict:
    matches, total = find_passages(row.highlighted, matches_limit, words)
    return dict(ordinal=row.ordinal, label=row.label, kind=row.kind, snippet=matches[0]['snippet'] if matches else '',
                matches=matches, match_count=total)


def _search_doc_indexed_text(session: Session, file_group_id: int, search_str: str, offset: int = 0,
                             matches_limit: int = DOC_SECTION_MATCHES_DEFAULT) -> tuple[List[dict], int]:
    """Search the one `text` section of a Doc without sections: the text its FileGroup was indexed with."""
    match = fts.translate_websearch(search_str, ('d_text',))
    where = 'FROM file_group_fts WHERE file_group_fts MATCH :q AND rowid = :file_group_id'
    params = dict(q=match, file_group_id=file_group_id)
    if session.execute(text(f'SELECT 1 {where}'), params).first() is None:
        return [], 0
    if offset:
        return [], 1
    row = session.execute(text(f'''
        SELECT 0 AS ordinal, NULL AS label, '{TEXT_SECTION_KIND}' AS kind,
               highlight(file_group_fts, 3, '{HIGHLIGHT_START}', '{HIGHLIGHT_END}') AS highlighted
        {where}
    '''), params).first()
    return [_section_match(row, matches_limit, _search_words(search_str))], 1


def search_doc_sections(session: Session, file_group_id: int, search_str: str, limit: int = 20, offset: int = 0,
                        matches_limit: int = DOC_SECTION_MATCHES_DEFAULT) -> tuple[List[dict], int]:
    """Search the text of one Doc.  Returns its matching sections, the best match first, and how many sections
    match.  Each has its matching passages (`matches`, at most `matches_limit` of its `match_count`): the
    `offset` of a passage is where its first matched word is in the text of the section, so a read can start
    there.  `snippet` is that of the best passage.

    The sections are those the outline and read give, so a Doc without sections is searched as its one `text`
    section."""
    doc_id = _get_doc_id(session, file_group_id)
    matches_limit = max(1, min(matches_limit, DOC_SECTION_MATCHES_MAX))
    match = fts.translate_websearch(search_str)
    if match is None:
        return [], 0

    # The match is limited to the range of this Doc's section rowids (read from a covering index): a common word
    # matches thousands of sections elsewhere in the library.  A doc's sections are inserted together, so the range
    # rarely holds another doc's; `ds.doc_id` drops those.
    first_id, last_id = session.execute(
        text('SELECT MIN(id), MAX(id) FROM doc_section WHERE doc_id = :doc_id'), dict(doc_id=doc_id)).one()
    if first_id is None:
        return _search_doc_indexed_text(session, file_group_id, search_str, offset, matches_limit)

    params = dict(q=match, doc_id=doc_id, first_id=first_id, last_id=last_id)
    where = '''
        FROM doc_section_fts
        JOIN doc_section ds ON ds.id = doc_section_fts.rowid
        WHERE doc_section_fts MATCH :q
          AND doc_section_fts.rowid BETWEEN :first_id AND :last_id
          AND ds.doc_id = :doc_id
    '''
    section_ids = session.execute(text(f'''
        SELECT ds.id
        {where}
        ORDER BY doc_section_fts.rank ASC, ds.ordinal ASC
        LIMIT :limit OFFSET :offset
    '''), dict(params, limit=limit, offset=offset)).scalars().all()
    words = _search_words(search_str)
    # The text of one section at a time: a section can be millions of characters, and only its passages are kept.
    sections = []
    for section_id in section_ids:
        row = session.execute(text(f'''
            SELECT ds.ordinal AS ordinal, ds.label AS label, ds.kind AS kind,
                   highlight(doc_section_fts, 0, '{HIGHLIGHT_START}', '{HIGHLIGHT_END}') AS highlighted
            FROM doc_section_fts
            JOIN doc_section ds ON ds.id = doc_section_fts.rowid
            WHERE doc_section_fts MATCH :q AND doc_section_fts.rowid = :section_id
        '''), dict(q=match, section_id=section_id)).one()
        sections.append(_section_match(row, matches_limit, words))
    total = session.execute(text(f'SELECT COUNT(*) {where}'), params).scalar()
    return sections, total
