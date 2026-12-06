"""Store each Zim's metadata, and the size of the file it was read from, so listing Zims does not open them.

Revision ID: 2026_12_06_1500
Revises: 2026_12_06_1400
"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '2026_12_06_1500'
down_revision = '2026_12_06_1400'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('zim') as batch_op:
        batch_op.add_column(sa.Column('metadata_json', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('metadata_size', sa.BigInteger(), nullable=True))


def downgrade():
    with op.batch_alter_table('zim') as batch_op:
        batch_op.drop_column('metadata_size')
        batch_op.drop_column('metadata_json')
