"""Docs with a section whose text was cut short are extracted again.

The text of a section was limited by its size in memory rather than its characters, and was cut by a fifth until it
fit: a long section of text which is not all Latin-1 was stored as little as 40,000 characters long.  A section
of a length it could have been cut to marks its FileGroup as not indexed, so the next refresh models the Doc
again and stores its sections whole.

Revision ID: 2026_12_31_1200
Revises: 2026_12_30_1200
"""
from alembic import op

# revision identifiers, used by Alembic.
revision = '2026_12_31_1200'
down_revision = '2026_12_30_1200'
branch_labels = None
depends_on = None


def upgrade():
    # A cut section was left 80% to 100% of the old limit in memory: 200,000 characters of one byte, 100,000 of
    # two, or 50,000 of four.  Text which is longer in UTF-8 than in characters may have been two or four bytes.
    op.execute('''
        UPDATE file_group SET indexed = 0
        WHERE id IN (
            SELECT d.file_group_id
            FROM doc_section ds JOIN doc d ON d.id = ds.doc_id
            WHERE length(ds.content) >= 159000
               OR ((length(ds.content) BETWEEN 79000 AND 100000 OR length(ds.content) BETWEEN 39000 AND 50000)
                   AND length(CAST(ds.content AS BLOB)) > length(ds.content))
        )
    ''')


def downgrade():
    pass
