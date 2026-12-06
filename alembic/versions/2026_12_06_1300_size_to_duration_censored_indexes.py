"""Add file_group_size_to_duration_idx and file_group_censored_idx, so the Videos ordered by size per second, and
the censored Videos, read a small index instead of every video's file_group row.

Revision ID: 2026_12_06_1300
Revises: 2026_12_06_1200
"""
from alembic import op

# revision identifiers, used by Alembic.
revision = '2026_12_06_1300'
down_revision = '2026_12_06_1200'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('CREATE INDEX IF NOT EXISTS file_group_size_to_duration_idx ON file_group'
               ' (CASE WHEN length > 0 THEN CAST(size AS REAL) / length ELSE size END, mimetype)'
               ' WHERE size IS NOT NULL AND length IS NOT NULL')
    op.execute('CREATE INDEX IF NOT EXISTS file_group_censored_idx ON file_group (effective_datetime, mimetype)'
               ' WHERE censored = TRUE')
    op.execute('ANALYZE file_group_size_to_duration_idx')
    op.execute('ANALYZE file_group_censored_idx')


def downgrade():
    op.execute('DROP INDEX IF EXISTS file_group_censored_idx')
    op.execute('DROP INDEX IF EXISTS file_group_size_to_duration_idx')
