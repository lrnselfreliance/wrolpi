"""Lead file_group_statistics_idx with json_array_length(files), so it serves only the statistics scan.

Led by mimetype, SQLite chose it for mimetype lookups: a database analyzed before the index existed has no
statistics for it, so the planner guessed it was the most selective.  The newest-videos page then read and sorted
every video's row instead of reading one page from file_group_mimetype_effective_idx.

Revision ID: 2026_12_04_1200
Revises: 2026_12_03_1200
"""
from alembic import op

# revision identifiers, used by Alembic.
revision = '2026_12_04_1200'
down_revision = '2026_12_03_1200'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('DROP INDEX IF EXISTS file_group_statistics_idx')
    op.execute('CREATE INDEX file_group_statistics_idx ON file_group (json_array_length(files), mimetype, size)')


def downgrade():
    op.execute('DROP INDEX IF EXISTS file_group_statistics_idx')
    op.execute('CREATE INDEX file_group_statistics_idx ON file_group (mimetype, size, json_array_length(files))')
