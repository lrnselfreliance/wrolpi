import pathlib
from typing import Optional

from sqlalchemy import Column, Integer, BigInteger, ForeignKey, String, Text, Index, or_
from sqlalchemy.orm import Mapped, relationship, Session, joinedload

from wrolpi.common import loaded, ModelHelper, Base
from wrolpi.db import serializer
from wrolpi.files.models import FileGroup

EPUB_MIMETYPE = 'application/epub'
MOBI_MIMETYPE = 'application/x-mobipocket-ebook'

DOC_MIMETYPES = (
    'application/epub+zip',
    'application/x-mobipocket-ebook',
    'application/pdf',
    'application/msword',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'application/vnd.oasis.opendocument.text',
    'application/vnd.comicbook-rar',
    'application/vnd.comicbook+zip',
    'application/x-cbz',
    'application/x-cbr',
    'application/x-cbt',
    'application/x-cb7',
)


COMIC_BOOK_SUFFIXES = ('.cbz', '.cbr', '.cbt', '.cb7')


def mimetype_is_doc(mimetype: str) -> bool:
    """Check if a mimetype is a doc type that the Doc model handles."""
    return any(mimetype.startswith(mt) for mt in DOC_MIMETYPES)


class Doc(ModelHelper, Base):
    __tablename__ = 'doc'
    __table_args__ = (
        Index('doc_size_idx', 'size'),
    )

    id = Column(Integer, primary_key=True)
    size = Column(BigInteger)
    publisher = Column(String)
    language = Column(String)
    page_count = Column(Integer)
    subject = Column(String)
    description = Column(Text)
    # The length of the Doc's text at the start of `file_group.d_text`; the words after it are the rest of the Doc's
    # vocabulary (see `modules.docs.lib.missing_words`).  NULL until those words have been indexed.
    text_size = Column(Integer)

    file_group_id = Column(BigInteger, ForeignKey('file_group.id', ondelete='CASCADE'), nullable=False, unique=True)
    file_group: Mapped[FileGroup] = relationship('FileGroup')
    sections = relationship('DocSection', back_populates='doc',
                            cascade='all, delete-orphan',
                            passive_deletes=True)

    def __repr__(self):
        path = str(loaded(self, 'file_group', 'primary_path'))
        return f'<Doc id={loaded(self, "id")} path={repr(path)} file_group_id={loaded(self, "file_group_id")}>'

    @staticmethod
    def json_options() -> tuple:
        """Loader options for a query whose Docs will be serialized: `__json__` reads the FileGroup and its Tags."""
        return joinedload(Doc.file_group).selectinload(FileGroup.tag_files),

    @serializer
    def __json__(self) -> dict:
        d = self.file_group.__json__()
        if d.get('data'):
            # A copy: `d['data']` is the FileGroup's own `data`, which must keep its filenames.
            data = d['data'] = dict(d['data'])
            # `ebook_path` is a legacy key.
            for key in ('doc_path', 'cover_path', 'ebook_path'):
                if data.get(key):
                    data[key] = self.file_group.resolve_path(data[key])
        return d

    @staticmethod
    def get_by_path(session: Session, path) -> Optional['Doc']:
        return session.query(Doc).join(FileGroup).filter(FileGroup.primary_path == str(path)).one_or_none()

    @staticmethod
    def can_model(file_group: FileGroup) -> bool:
        if file_group.mimetype and mimetype_is_doc(file_group.mimetype):
            return True
        if file_group.primary_path and file_group.primary_path.suffix.lower() in COMIC_BOOK_SUFFIXES:
            return True
        return False

    @staticmethod
    def do_model(session: Session, file_group: FileGroup) -> 'Doc':
        from modules.docs import _model_doc
        doc = _model_doc(file_group, session)
        file_group.model = Doc.__tablename__
        file_group.indexed = True
        return doc

    @property
    def cover_file(self) -> Optional[dict]:
        posters = self.file_group.my_poster_files()
        if posters:
            return posters[0]
        return None

    @property
    def cover_path(self) -> Optional[pathlib.Path]:
        cover = self.cover_file
        if cover:
            return cover['path']
        return None

    def _hide_calibre_files(self, session: Session, file_group: FileGroup):
        """Delete FileGroups of the cover/metadata when this is a Calibre ebook directory.

        Uses the caller's session: the modeler already holds this item's write transaction, and SQLite has one
        writer, so a second session would wait out the busy timeout and fail with "database is locked"."""
        from modules.docs.lib import discover_calibre_cover
        path = file_group.primary_path
        if not discover_calibre_cover(path):
            raise ValueError(f'Refusing to hide Calibre files when we do not have a Calibre ebook directory!')

        metadata = path.parent / 'metadata.opf'
        cover = path.parent / 'cover.jpg'

        file_groups = session.query(FileGroup).filter(or_(
            FileGroup.primary_path == str(metadata),
            FileGroup.primary_path == str(cover),
        ))
        for fg in file_groups:
            session.delete(fg)


class DocSection(ModelHelper, Base):
    """A searchable sub-range of a Doc.

    For EPUB files, one row per spine item with `ordinal` as the 0-based spine index.
    For PDF files, one row per page with `ordinal` as the 1-based page number.
    Each row is indexed by the `doc_section_fts` FTS5 table for per-section full-text search,
    which lets us deep-link from a search result into a specific chapter or page.
    """
    __tablename__ = 'doc_section'
    __table_args__ = (
        Index('doc_section_doc_id_idx', 'doc_id', 'ordinal'),
        # The Doc of a section without reading its row: a search of `doc_section_fts` knows only section ids.
        Index('doc_section_id_doc_id_idx', 'id', 'doc_id'),
    )

    # SQLite requires exactly "INTEGER PRIMARY KEY" for the rowid alias (FTS5 content_rowid).
    id = Column(BigInteger().with_variant(Integer, 'sqlite'), primary_key=True)
    doc_id = Column(Integer, ForeignKey('doc.id', ondelete='CASCADE'), nullable=False)
    kind = Column(String, nullable=False)
    ordinal = Column(Integer, nullable=False)
    label = Column(String)
    # Full-text search over `content` is provided by the external-content FTS5 table
    # `doc_section_fts` (see `wrolpi.fts`).
    content = Column(Text)

    doc = relationship('Doc', back_populates='sections')

    def __repr__(self):
        return f'<DocSection id={loaded(self, "id")} doc_id={loaded(self, "doc_id")} kind={loaded(self, "kind")} ' \
               f'ordinal={loaded(self, "ordinal")}>'
