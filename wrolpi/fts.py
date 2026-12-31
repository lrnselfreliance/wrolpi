"""SQLite FTS5 full-text search for WROLPi.

This module owns everything FTS5: the DDL for the external-content tables and their sync
triggers, the websearch → FTS5 query translator, SQL fragment builders used by the search
call sites, and headline/snippet helpers.

No other module may contain FTS5 syntax (MATCH, bm25, snippet, highlight).

Design notes:
  * `file_group_fts` mirrors `file_group.a_text..d_text` (external content, so the text is
    stored once).  `content_rowid` requires `file_group.id` to be a true rowid alias
    ("INTEGER PRIMARY KEY" exactly) — see the model.
  * Ranking uses bm25 weights 10/4/2/1 which reproduce Postgres' A/B/C/D tsvector weighting.
    FTS5 `rank` is smaller-is-better (negative); this module always exposes `-rank AS ts_rank`
    so consumers keep the "higher is better" contract of `ts_rank`.
  * The "fast" search path (previously the `textsearch_abc` column) is a column filter that
    excludes `d_text`; the "deep" path searches all columns.
"""
import contextlib
import dataclasses
import re
import sqlite3
from typing import List, Optional, Tuple

from wrolpi.schema_ddl import execute_sql

# The fast (non-deep) path searches these columns only.
ABC_COLUMNS = ('a_text', 'b_text', 'c_text')

# Reproduces ts_rank's default weights {D=0.1, C=0.2, B=0.4, A=1.0} (scaled x10), in FTS5
# column order (a_text..d_text).  Must have exactly one weight per FTS column.
FILE_GROUP_BM25_WEIGHTS = 'bm25(10.0, 4.0, 2.0, 1.0)'

TOKENIZER = 'porter unicode61'

# External-content FTS5 tables + the triggers that keep them in sync.
#
# The 'delete' command rows in the triggers must reproduce the OLD values exactly; never use
# INSERT OR REPLACE on file_group/doc_section (its implicit delete corrupts the FTS index),
# always ON CONFLICT ... DO UPDATE.
FTS_DDL = [
    f'''
    CREATE VIRTUAL TABLE IF NOT EXISTS file_group_fts USING fts5(
        a_text, b_text, c_text, d_text,
        content='file_group',
        content_rowid='id',
        tokenize='{TOKENIZER}'
    )
    ''',
    # Persist the weighted rank so bare `ORDER BY rank` uses the A/B/C/D weighting.
    f'''
    INSERT INTO file_group_fts(file_group_fts, rank) VALUES('rank', '{FILE_GROUP_BM25_WEIGHTS}')
    ''',
    '''
    CREATE TRIGGER IF NOT EXISTS file_group_fts_ai AFTER INSERT ON file_group BEGIN
        INSERT INTO file_group_fts(rowid, a_text, b_text, c_text, d_text)
        VALUES (new.id, new.a_text, new.b_text, new.c_text, new.d_text);
    END
    ''',
    '''
    CREATE TRIGGER IF NOT EXISTS file_group_fts_ad AFTER DELETE ON file_group BEGIN
        INSERT INTO file_group_fts(file_group_fts, rowid, a_text, b_text, c_text, d_text)
        VALUES ('delete', old.id, old.a_text, old.b_text, old.c_text, old.d_text);
    END
    ''',
    '''
    CREATE TRIGGER IF NOT EXISTS file_group_fts_au
    AFTER UPDATE OF a_text, b_text, c_text, d_text ON file_group BEGIN
        INSERT INTO file_group_fts(file_group_fts, rowid, a_text, b_text, c_text, d_text)
        VALUES ('delete', old.id, old.a_text, old.b_text, old.c_text, old.d_text);
        INSERT INTO file_group_fts(rowid, a_text, b_text, c_text, d_text)
        VALUES (new.id, new.a_text, new.b_text, new.c_text, new.d_text);
    END
    ''',
    f'''
    CREATE VIRTUAL TABLE IF NOT EXISTS doc_section_fts USING fts5(
        content,
        content='doc_section',
        content_rowid='id',
        tokenize='{TOKENIZER}'
    )
    ''',
    '''
    CREATE TRIGGER IF NOT EXISTS doc_section_fts_ai AFTER INSERT ON doc_section BEGIN
        INSERT INTO doc_section_fts(rowid, content) VALUES (new.id, new.content);
    END
    ''',
    '''
    CREATE TRIGGER IF NOT EXISTS doc_section_fts_ad AFTER DELETE ON doc_section BEGIN
        INSERT INTO doc_section_fts(doc_section_fts, rowid, content) VALUES ('delete', old.id, old.content);
    END
    ''',
    '''
    CREATE TRIGGER IF NOT EXISTS doc_section_fts_au AFTER UPDATE OF content ON doc_section BEGIN
        INSERT INTO doc_section_fts(doc_section_fts, rowid, content) VALUES ('delete', old.id, old.content);
        INSERT INTO doc_section_fts(rowid, content) VALUES (new.id, new.content);
    END
    ''',
]

# A Repo's name outranks a mention in its README.
REPOSITORY_BM25_WEIGHTS = 'bm25(10.0, 1.0)'

# Installed only once the `repository` table exists (see `schema_ddl.install_raw_ddl`); the baseline migration
# runs before that table is created.
REPOSITORY_FTS_DDL = [
    f'''
    CREATE VIRTUAL TABLE IF NOT EXISTS repository_fts USING fts5(
        search_name, readme_text,
        content='repository',
        content_rowid='id',
        tokenize='{TOKENIZER}'
    )
    ''',
    f'''
    INSERT INTO repository_fts(repository_fts, rank) VALUES('rank', '{REPOSITORY_BM25_WEIGHTS}')
    ''',
    '''
    CREATE TRIGGER IF NOT EXISTS repository_fts_ai AFTER INSERT ON repository BEGIN
        INSERT INTO repository_fts(rowid, search_name, readme_text)
        VALUES (new.id, new.search_name, new.readme_text);
    END
    ''',
    '''
    CREATE TRIGGER IF NOT EXISTS repository_fts_ad AFTER DELETE ON repository BEGIN
        INSERT INTO repository_fts(repository_fts, rowid, search_name, readme_text)
        VALUES ('delete', old.id, old.search_name, old.readme_text);
    END
    ''',
    '''
    CREATE TRIGGER IF NOT EXISTS repository_fts_au AFTER UPDATE OF search_name, readme_text ON repository BEGIN
        INSERT INTO repository_fts(repository_fts, rowid, search_name, readme_text)
        VALUES ('delete', old.id, old.search_name, old.readme_text);
        INSERT INTO repository_fts(rowid, search_name, readme_text)
        VALUES (new.id, new.search_name, new.readme_text);
    END
    ''',
]

# FTS5 shadow tables (and the virtual tables themselves); excluded from alembic autogenerate.
FTS_TABLE_PREFIXES = ('file_group_fts', 'doc_section_fts', 'repository_fts')


_ITEM_RE = re.compile(r'-?"[^"]*"?|\S+')
_WORD_RE = re.compile(r'\w+', re.UNICODE)

# Postgres' english stopword list (snowball `english.stop`), which `websearch_to_tsquery('english', ...)` dropped
# from every query.  FTS5 indexes these words, so unquoted terms drop them at query time: a stopword matches most
# of the library, which made it slow (its doclist is read in full) and narrowed results to files that happen to
# contain it.  Quoted phrases keep them.
STOPWORDS = frozenset('''
    i me my myself we our ours ourselves you your yours yourself yourselves he him his himself she her hers herself
    it its itself they them their theirs themselves what which who whom this that these those am is are was were be
    been being have has had having do does did doing a an the and but if or because as until while of at by for with
    about against between into through during before after above below to from up down in out on off over under
    again further then once here there when where why how all any both each few more most other some such no nor
    not only own same so than too very s t can will just don should now
'''.split())


def _render_phrase(words: List[str]) -> str:
    """Render sanitized words as a (safe) FTS5 phrase: every term is double-quoted."""
    return '"' + ' '.join(words) + '"'


def _render_runs(runs: List[List[str]]) -> str:
    """Render one search item: a single run of words is a phrase; several runs (split where a stopword was dropped)
    are ANDed, because the dropped stopword is still indexed between them, so they are not adjacent."""
    if len(runs) == 1:
        return _render_phrase(runs[0])
    return '(' + ' AND '.join(_render_phrase(run) for run in runs) + ')'


def _drop_stopwords(words: List[str]) -> List[List[str]]:
    """Split `words` into the runs of words between stopwords, e.g. mother-in-law -> [['mother'], ['law']]."""
    runs = [[]]
    for word in words:
        if word.lower() in STOPWORDS:
            if runs[-1]:
                runs.append([])
        else:
            runs[-1].append(word)
    return [run for run in runs if run]


def translate_websearch(search_str: Optional[str], columns: Optional[Tuple[str, ...]] = None) -> Optional[str]:
    """Translate a websearch-style query (Postgres `websearch_to_tsquery` semantics) to FTS5.

    Supported semantics: bare words are ANDed, "double quotes" form phrases, `-term` excludes,
    a bare OR separates groups.  Unquoted `STOPWORDS` are dropped, as Postgres did.  All user tokens end up inside double-quotes so no FTS5 syntax
    can be injected; the output either parses or is None (nothing usable to search).

    Punctuation is stripped from terms (`C++` -> `"C"`, `e.g.` -> the phrase `"e g"`).  This is
    NOT lossy relative to the index: the unicode61 tokenizer strips the same punctuation when
    indexing, so `C++` is stored as the token `c` — exactly as Postgres's `websearch_to_tsquery`
    ('C++' -> 'c') and `to_tsvector` did.  Punctuation is unsearchable under either engine's
    default tokenizer; matching it literally would require a custom FTS5 tokenizer.

    `columns` restricts matching to the given FTS columns (the fast/abc path).

    >>> translate_websearch('two words')
    '(("two" AND "words"))'
    >>> translate_websearch('"a phrase" -excluded')
    '((("a phrase") NOT "excluded"))'
    >>> translate_websearch('cat OR dog')
    '(("cat")) OR (("dog"))'
    >>> translate_websearch('the cat') == translate_websearch('cat')
    True
    """
    rendered_groups = []
    for group in _websearch_groups(search_str):
        positives = [_render_runs(runs) for negated, runs in group if not negated]
        negatives = [_render_runs(runs) for negated, runs in group if negated]
        if not positives:
            # FTS5 NOT is binary; a group with only negatives is not expressible.  Postgres
            # would match "everything not containing the term" -- accepted divergence: skip.
            continue
        expr = '(' + ' AND '.join(positives) + ')'
        for negative in negatives:
            expr = f'({expr} NOT {negative})'
        rendered_groups.append(expr)

    if not rendered_groups:
        return None

    result = ' OR '.join(f'({group})' for group in rendered_groups)
    if columns:
        result = '{' + ' '.join(columns) + '} : (' + result + ')'
    return result


def _websearch_groups(search_str: Optional[str]) -> List[List[Tuple[bool, List[List[str]]]]]:
    """Lex a websearch-style query into its OR-separated groups.  A group is a list of items; an item is
    (negated, runs), each run a list of adjacent words (see `_drop_stopwords`)."""
    if not search_str or not search_str.strip():
        return []

    # Lex into items: quoted phrases (optionally negated) or bare tokens.
    items = []  # (negated: bool, runs: List[List[str]])
    for token in _ITEM_RE.findall(search_str):
        negated = token.startswith('-')
        if negated:
            token = token[1:]
        words = _WORD_RE.findall(token)
        if token.startswith('"') or (not negated and token.lower() == 'or'):
            # A quoted phrase keeps its stopwords; a bare OR is an operator, handled below.
            runs = [words] if words else []
        else:
            runs = _drop_stopwords(words)
        if not runs:
            continue  # pure punctuation, or only stopwords
        items.append((negated, runs))

    if not items:
        return []

    # Split on OR (websearch: a bare, un-negated, unquoted "or"; we accept any lone "or" token).
    groups: List[List[Tuple[bool, List[List[str]]]]] = [[]]
    for negated, runs in items:
        if not negated and len(runs) == 1 and [word.lower() for word in runs[0]] == ['or']:
            if groups[-1]:
                groups.append([])
            continue
        groups[-1].append((negated, runs))

    return [group for group in groups if group]


@dataclasses.dataclass
class PhraseSearch:
    """A search which is only words and phrases, with at least one phrase."""
    words: str  # FTS5 match of every word of the search, wherever it is: the phrases are broken up.
    phrases: List[str]  # FTS5 match of each phrase.


def phrase_search(search_str: Optional[str]) -> Optional[PhraseSearch]:
    """The words and the phrases of a search, for an index which has the words of a text but not their order.

    None when the search has no phrase, or has an OR or an exclusion: only a search which is every word AND every
    phrase can be answered as "has all the words, and has each phrase".

    >>> phrase_search('"root cellar" potatoes')
    PhraseSearch(words='"root" AND "cellar" AND "potatoes"', phrases=['"root cellar"'])
    >>> phrase_search('root cellar') is None
    True
    """
    groups = _websearch_groups(search_str)
    if len(groups) != 1 or any(negated for negated, runs in groups[0]):
        return None
    runs = [run for negated, item_runs in groups[0] for run in item_runs]
    phrases = [_render_phrase(run) for run in runs if len(run) > 1]
    if not phrases:
        return None
    words = ' AND '.join(_render_phrase([word]) for run in runs for word in run)
    return PhraseSearch(words=words, phrases=phrases)


@dataclasses.dataclass
class FileGroupSearch:
    """SQL fragments for joining file_group against its FTS5 table.

    Use in a query like:
        SELECT fg.id, {rank_select} FROM file_group fg {join} WHERE {where} ORDER BY 2 DESC
    """
    join: str  # JOIN clause linking file_group_fts to file_group (aliased fg)
    where: str  # MATCH condition
    rank_select: str  # positive higher-is-better rank, SELECTable as ts_rank
    params: dict  # bind parameters used by the fragments


def file_group_search(search_str: str, deep: bool = False,
                      fg_alias: str = 'fg', param_name: str = 'fts_match') -> Optional[FileGroupSearch]:
    """Build the FTS5 join/where/rank fragments for a file_group search.

    Returns None when there is nothing usable to search; callers must then treat the request
    like an empty search (no rank column, no MATCH condition)."""
    columns = None if deep else ABC_COLUMNS
    match = translate_websearch(search_str, columns=columns)
    if match is None:
        return None
    return FileGroupSearch(
        join=f'JOIN file_group_fts fts ON fts.rowid = {fg_alias}.id',
        where=f'fts.file_group_fts MATCH :{param_name}',
        rank_select='-fts.rank AS ts_rank',
        params={param_name: match},
    )


def file_group_search_join(search_str: str, deep: bool = False, headlines: bool = False,
                           fg_alias: str = 'fg', param_name: str = 'fts_match',
                           start: str = '<b>', stop: str = '</b>', tokens: int = 16,
                           paged: bool = False) -> Optional[FileGroupSearch]:
    """Subquery-join form of `file_group_search`.

    SQLite refuses FTS5 auxiliary functions (snippet) in a query that also uses window functions
    (e.g. COUNT(*) OVER()), so the rank and snippets are computed inside a subquery and joined.
    The returned `join` both filters (INNER JOIN on the MATCH) and provides `fts.ts_rank` (and
    `fts.b_headline`/`c_headline`/`d_headline` when `headlines`); `where` is empty.

    `paged` ranks and pages inside the subquery (`:limit`/`:offset`), so only that page is joined to file_group and
    snippets are computed for that page only.  Use it only when nothing else filters the matches; the caller's
    query must not apply the offset again."""
    columns = None if deep else ABC_COLUMNS
    match = translate_websearch(search_str, columns=columns)
    if match is None:
        return None
    snippet_selects = ''
    if headlines:
        snippet_selects = (f", snippet(file_group_fts, 1, '{start}', '{stop}', '…', {tokens}) AS b_headline"
                           f", snippet(file_group_fts, 2, '{start}', '{stop}', '…', {tokens}) AS c_headline"
                           f", snippet(file_group_fts, 3, '{start}', '{stop}', '…', {tokens}) AS d_headline")
    page = ' ORDER BY rank LIMIT :limit OFFSET :offset' if paged else ''
    join = (f'JOIN (SELECT rowid, -rank AS ts_rank{snippet_selects} FROM file_group_fts '
            f'WHERE file_group_fts MATCH :{param_name}{page}) fts ON fts.rowid = {fg_alias}.id')
    return FileGroupSearch(join=join, where='', rank_select='fts.ts_rank AS ts_rank',
                           params={param_name: match})


def repository_search_join(search_str: str, alias: str = 'r', param_name: str = 'repo_match',
                           start: str = '<b>', stop: str = '</b>', tokens: int = 16) -> Optional[FileGroupSearch]:
    """Join `repository` (aliased `alias`) to its FTS5 matches.  Provides `fts.ts_rank` and `fts.readme_headline`.

    Returns None when there is nothing usable to search."""
    match = translate_websearch(search_str)
    if match is None:
        return None
    join = (f"JOIN (SELECT rowid, -rank AS ts_rank, "
            f"snippet(repository_fts, 1, '{start}', '{stop}', '…', {tokens}) AS readme_headline "
            f"FROM repository_fts WHERE repository_fts MATCH :{param_name}) fts ON fts.rowid = {alias}.id")
    return FileGroupSearch(join=join, where='', rank_select='fts.ts_rank AS ts_rank', params={param_name: match})


def file_group_headline_selects(start: str = '<b>', stop: str = '</b>', tokens: int = 16) -> str:
    """SELECT fragments producing the b/c/d headline columns from the joined FTS table.

    `title_headline` is not produced here: `title` is not an FTS column; use `headline_texts`
    on the result rows (matches the old ts_headline-over-title behavior)."""
    return f''',
           snippet(file_group_fts, 1, '{start}', '{stop}', '…', {tokens}) AS b_headline,
           snippet(file_group_fts, 2, '{start}', '{stop}', '…', {tokens}) AS c_headline,
           snippet(file_group_fts, 3, '{start}', '{stop}', '…', {tokens}) AS d_headline'''


def headline_texts(entries: List[Optional[str]], search_str: str,
                   start: str = '<b>', stop: str = '</b>', tokens: int = 8) -> List[Tuple[str, float]]:
    """Highlight `search_str` matches in ad-hoc strings; returns [(headline, rank), ...].

    Replaces Postgres `ts_headline`/`ts_rank` over arbitrary content (Zim search results,
    FileGroup titles).  Uses a throwaway in-memory FTS5 table so stemming matches the real
    search index.  Non-matching entries yield the start of the text with rank 0."""

    def _lead(text: Optional[str]) -> str:
        words = (text or '').split()
        return ' '.join(words[:tokens])

    results = [(_lead(text), 0.0) for text in entries]

    match = translate_websearch(search_str)
    if match is None or not entries:
        return results

    with contextlib.closing(sqlite3.connect(':memory:')) as conn:
        conn.execute(f"CREATE VIRTUAL TABLE h USING fts5(content, tokenize='{TOKENIZER}')")
        conn.executemany('INSERT INTO h(rowid, content) VALUES (?, ?)',
                         [(idx, text or '') for idx, text in enumerate(entries)])
        curs = conn.execute(
            f"SELECT rowid, snippet(h, 0, ?, ?, '…', ?), rank FROM h WHERE h MATCH ?",
            (start, stop, tokens, match))
        for rowid, headline, rank in curs.fetchall():
            results[rowid] = (headline, -rank)

    return results


def rebuild_fts(conn):
    """Rebuild the FTS5 indexes from their content tables (e.g. after a bulk import).

    `conn` may be a SQLAlchemy Connection, a raw `sqlite3.Connection`, or a cursor."""
    execute_sql(conn, "INSERT INTO file_group_fts(file_group_fts) VALUES('rebuild')")
    execute_sql(conn, "INSERT INTO doc_section_fts(doc_section_fts) VALUES('rebuild')")


def fts_integrity_ok(curs) -> bool:
    """Verify the FTS5 indexes match their content tables."""
    try:
        curs.execute("INSERT INTO file_group_fts(file_group_fts, rank) VALUES('integrity-check', 1)")
        curs.execute("INSERT INTO doc_section_fts(doc_section_fts, rank) VALUES('integrity-check', 1)")
        return True
    except sqlite3.DatabaseError:
        return False
    except Exception as e:
        # SQLAlchemy-wrapped DatabaseError.
        if 'malformed' in str(e) or 'corrupt' in str(e).lower():
            return False
        raise
