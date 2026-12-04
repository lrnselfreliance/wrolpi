"""Add file_group_statistics_idx so the file statistics are counted from an index.

The statistics summed json_array_length(files) and size over every file_group row.  A row holds the file's indexed
text, so on a large library reading every row from a cold disk cache took minutes.

Building the index reads every row once.

Revision ID: 2026_12_03_1200
Revises: 2026_12_01_1300
"""
from alembic import op

# revision identifiers, used by Alembic.
revision = '2026_12_03_1200'
down_revision = '2026_12_01_1300'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('CREATE INDEX IF NOT EXISTS file_group_statistics_idx'
               ' ON file_group (mimetype, size, json_array_length(files))')


def downgrade():
    op.execute('DROP INDEX IF EXISTS file_group_statistics_idx')
