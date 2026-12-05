"""Add view_count to video_statistics_idx, so the Videos page can order by view count without reading every
(wide) video row.

ANALYZE the recreated index: without its statistics row SQLite looks up each Video by the unique file_group_id index
and reads the row anyway.  It reads only the index.

Revision ID: 2026_12_05_1200
Revises: 2026_12_04_1300
"""
from alembic import op

# revision identifiers, used by Alembic.
revision = '2026_12_05_1200'
down_revision = '2026_12_04_1300'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('DROP INDEX IF EXISTS video_statistics_idx')
    op.execute('CREATE INDEX video_statistics_idx ON video (file_group_id, have_comments, comments_failed, view_count)')
    op.execute('ANALYZE video_statistics_idx')


def downgrade():
    op.execute('DROP INDEX IF EXISTS video_statistics_idx')
    op.execute('CREATE INDEX video_statistics_idx ON video (file_group_id, have_comments, comments_failed)')
