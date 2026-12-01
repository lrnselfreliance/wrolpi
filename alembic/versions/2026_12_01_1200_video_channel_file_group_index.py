"""Cover a Channel's Videos with indexes: video (channel_id, file_group_id) and
file_group (id, published_datetime, size, length).

A Channel's statistics find its Videos' FileGroups and sum their sizes and lengths, and a Video's neighbors are
found by the published dates of its Channel's Videos.  Reading those video and file_group rows is a scattered page
per Video; a Channel with thousands of Videos took seconds from a cold disk cache.  The video index replaces
video_channel_id_idx, whose lookups it also serves.

Revision ID: 2026_12_01_1200
Revises: 2026_10_30_1200
"""
from alembic import op

# revision identifiers, used by Alembic.
revision = '2026_12_01_1200'
down_revision = '2026_10_30_1200'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('CREATE INDEX IF NOT EXISTS video_channel_file_group_idx ON video (channel_id, file_group_id)')
    op.execute('DROP INDEX IF EXISTS video_channel_id_idx')
    op.execute('CREATE INDEX IF NOT EXISTS file_group_published_size_length_idx'
               ' ON file_group (id, published_datetime, size, length)')


def downgrade():
    op.execute('CREATE INDEX IF NOT EXISTS video_channel_id_idx ON video (channel_id)')
    op.execute('DROP INDEX IF EXISTS video_channel_file_group_idx')
    op.execute('DROP INDEX IF EXISTS file_group_published_size_length_idx')
