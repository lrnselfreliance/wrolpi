"""Add minimum_frequency and url to channel_collection_summary_idx so it covers the Channel list.

A channel row stores its yt-dlp info_json (up to megabytes).  The Channel list read every channel row; from
a cold disk cache that was seconds even when only the start of each row was read.

Revision ID: 2026_12_01_1300
Revises: 2026_12_01_1200
"""
from alembic import op

# revision identifiers, used by Alembic.
revision = '2026_12_01_1300'
down_revision = '2026_12_01_1200'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('DROP INDEX IF EXISTS channel_collection_summary_idx')
    op.execute('CREATE INDEX channel_collection_summary_idx'
               ' ON channel (collection_id, video_count, total_size, minimum_frequency, url)')


def downgrade():
    op.execute('DROP INDEX IF EXISTS channel_collection_summary_idx')
    op.execute('CREATE INDEX channel_collection_summary_idx ON channel (collection_id, video_count, total_size)')
