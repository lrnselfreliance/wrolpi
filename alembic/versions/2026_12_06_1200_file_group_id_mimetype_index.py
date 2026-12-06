"""Add file_group_id_mimetype_idx, so the Videos search tests each full-text match's mimetype from a small index
instead of reading every matched file_group row.

ANALYZE the new index so the count query chooses it without INDEXED BY.

Revision ID: 2026_12_06_1200
Revises: 2026_12_05_2000
"""
from alembic import op

# revision identifiers, used by Alembic.
revision = '2026_12_06_1200'
down_revision = '2026_12_05_2000'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('CREATE INDEX IF NOT EXISTS file_group_id_mimetype_idx ON file_group (id, mimetype)')
    op.execute('ANALYZE file_group_id_mimetype_idx')


def downgrade():
    op.execute('DROP INDEX IF EXISTS file_group_id_mimetype_idx')
