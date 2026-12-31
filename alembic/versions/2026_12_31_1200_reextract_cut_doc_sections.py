"""Docs with a section whose text may have been cut short are extracted again.

The text of a section was limited by its size in memory rather than its characters, and was cut by a fifth until it
fit: a long section of text which is not all Latin-1 was stored as little as 40,000 characters long.  The length
of a stored section does not say whether it was cut (the cut can remove the wide characters which made it large),
so every section which is long enough to have been cut marks its FileGroup as not indexed.  The next refresh models
those Docs again and stores their sections whole.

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
    # The shortest text a cut could leave is a little under 40,000 characters: four bytes a character, 80% of
    # the old limit of 200,000 bytes.
    op.execute('''
        UPDATE file_group SET indexed = 0
        WHERE id IN (
            SELECT d.file_group_id
            FROM doc_section ds JOIN doc d ON d.id = ds.doc_id
            WHERE length(ds.content) >= 39000
        )
    ''')


def downgrade():
    pass
