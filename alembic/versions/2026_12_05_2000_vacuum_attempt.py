"""Remember the last attempt to vacuum the database, so the dashboard stops suggesting a global refresh that
would not help.

Revision ID: 2026_12_05_2000
Revises: 2026_12_05_1200
"""
import sqlalchemy as sa
from alembic import op

from wrolpi.dates import TZDateTime

# revision identifiers, used by Alembic.
revision = '2026_12_05_2000'
down_revision = '2026_12_05_1200'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('wrolpi_flag') as batch_op:
        batch_op.add_column(sa.Column('vacuum_attempted_at', TZDateTime(), nullable=True))
        batch_op.add_column(sa.Column('vacuum_outcome', sa.String(), nullable=True))
        batch_op.add_column(sa.Column('vacuum_score_before', sa.Float(), nullable=True))
        batch_op.add_column(sa.Column('vacuum_score_after', sa.Float(), nullable=True))


def downgrade():
    with op.batch_alter_table('wrolpi_flag') as batch_op:
        batch_op.drop_column('vacuum_score_after')
        batch_op.drop_column('vacuum_score_before')
        batch_op.drop_column('vacuum_outcome')
        batch_op.drop_column('vacuum_attempted_at')
