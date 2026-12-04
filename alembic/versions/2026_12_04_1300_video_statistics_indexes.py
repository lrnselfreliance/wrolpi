"""Cover the Video statistics with indexes: add video_statistics_idx, and censored and url to
file_group_published_size_length_idx.

The Video statistics read every video row (ffprobe_json) and its file_group row (indexed text); from a cold disk
cache that took minutes on a large library.

Revision ID: 2026_12_04_1300
Revises: 2026_12_04_1200
"""
from alembic import op

# revision identifiers, used by Alembic.
revision = '2026_12_04_1300'
down_revision = '2026_12_04_1200'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('CREATE INDEX IF NOT EXISTS video_statistics_idx ON video (file_group_id, have_comments, comments_failed)')
    op.execute('DROP INDEX IF EXISTS file_group_published_size_length_idx')
    op.execute('CREATE INDEX file_group_published_size_length_idx'
               ' ON file_group (id, published_datetime, size, length, censored, url)')


def downgrade():
    op.execute('DROP INDEX IF EXISTS file_group_published_size_length_idx')
    op.execute('CREATE INDEX file_group_published_size_length_idx'
               ' ON file_group (id, published_datetime, size, length)')
    op.execute('DROP INDEX IF EXISTS video_statistics_idx')
