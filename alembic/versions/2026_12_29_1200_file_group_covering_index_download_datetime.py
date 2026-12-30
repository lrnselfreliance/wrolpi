"""Add download_datetime to file_group_published_size_length_idx, so the Video statistics count downloads by their
download date without reading every file_group row.

ANALYZE the recreated index: dropping it dropped its statistics row.

Revision ID: 2026_12_29_1200
Revises: 2026_12_06_1600
"""
from alembic import op

# revision identifiers, used by Alembic.
revision = '2026_12_29_1200'
down_revision = '2026_12_06_1600'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('DROP INDEX IF EXISTS file_group_published_size_length_idx')
    op.execute('CREATE INDEX file_group_published_size_length_idx'
               ' ON file_group (id, published_datetime, size, length, censored, url, download_datetime)')
    op.execute('ANALYZE file_group_published_size_length_idx')


def downgrade():
    op.execute('DROP INDEX IF EXISTS file_group_published_size_length_idx')
    op.execute('CREATE INDEX file_group_published_size_length_idx'
               ' ON file_group (id, published_datetime, size, length, censored, url)')
    op.execute('ANALYZE file_group_published_size_length_idx')
