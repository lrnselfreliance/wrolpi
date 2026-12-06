"""Replace file_group_id_mimetype_idx with file_group_id_mimetype_date_idx, which also covers the date, so the
Archives search reads each full-text match's date from the index instead of its file_group row.

Revision ID: 2026_12_06_1400
Revises: 2026_12_06_1300
"""
from alembic import op

# revision identifiers, used by Alembic.
revision = '2026_12_06_1400'
down_revision = '2026_12_06_1300'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('CREATE INDEX IF NOT EXISTS file_group_id_mimetype_date_idx'
               ' ON file_group (id, mimetype, effective_datetime)')
    op.execute('DROP INDEX IF EXISTS file_group_id_mimetype_idx')
    op.execute('ANALYZE file_group_id_mimetype_date_idx')


def downgrade():
    op.execute('CREATE INDEX IF NOT EXISTS file_group_id_mimetype_idx ON file_group (id, mimetype)')
    op.execute('DROP INDEX IF EXISTS file_group_id_mimetype_date_idx')
    op.execute('ANALYZE file_group_id_mimetype_idx')
