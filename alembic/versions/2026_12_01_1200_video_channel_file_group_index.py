"""Cover a Channel's Videos with an index of (channel_id, file_group_id).

A Channel's statistics find its Videos' FileGroups.  video rows carry their ffprobe_json, so reading
`file_group_id` from each row of a Channel with thousands of Videos took seconds from a cold disk cache.
This index replaces video_channel_id_idx, whose lookups it also serves.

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


def downgrade():
    op.execute('CREATE INDEX IF NOT EXISTS video_channel_id_idx ON video (channel_id)')
    op.execute('DROP INDEX IF EXISTS video_channel_file_group_idx')
