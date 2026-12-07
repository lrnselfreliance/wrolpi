"""Drop indexes that no query uses, or whose columns lead a wider index that serves the same lookups.

Every index is written on each insert and update of its table (`file_group` on every refresh), so an index no query
reads only costs writes and space.

Revision ID: 2026_12_06_1600
Revises: 2026_12_06_1500
"""
from alembic import op

# revision identifiers, used by Alembic.
revision = '2026_12_06_1600'
down_revision = '2026_12_06_1500'
branch_labels = None
depends_on = None

# (index, table, columns)
INDEXES = (
    # Never filtered or sorted on.
    ('file_group_author_idx', 'file_group', ['author']),
    ('file_group_modification_datetime_idx', 'file_group', ['modification_datetime']),
    # The Videos page orders by view count from video_statistics_idx.
    ('video_view_count_idx', 'video', ['view_count']),
    # channel_collection_summary_idx covers these columns; Channels are sorted by the client.
    ('channel_minimum_frequency_idx', 'channel', ['minimum_frequency']),
    ('channel_total_size_idx', 'channel', ['total_size']),
    ('channel_video_count_idx', 'channel', ['video_count']),
    # Collections are listed by name, and sorted by the client.
    ('idx_collection_item_count', 'collection', ['item_count']),
    ('idx_collection_total_size', 'collection', ['total_size']),
    # Items are ordered within one collection (idx_collection_item_collection_position).
    ('idx_collection_item_position', 'collection_item', ['position']),
    # collection_id leads idx_collection_item_collection_position and the (collection_id, file_group_id) constraint.
    ('idx_collection_item_collection_id', 'collection_item', ['collection_id']),
    # collection_id leads download_collection_frequency_idx.
    ('idx_download_collection_id', 'download', ['collection_id']),
)


def upgrade():
    for name, _, _ in INDEXES:
        op.execute(f'DROP INDEX IF EXISTS {name}')


def downgrade():
    for name, table, columns in INDEXES:
        op.create_index(name, table, columns, if_not_exists=True)
