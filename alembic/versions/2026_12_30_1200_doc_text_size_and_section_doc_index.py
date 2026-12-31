"""A Doc records how much of its indexed text is its own text (doc.text_size), and a doc_section's Doc can be read
from an index (doc_section_id_doc_id_idx): a phrase search of the sections maps each matching section to its Doc.

Revision ID: 2026_12_30_1200
Revises: 2026_12_29_1200
"""
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '2026_12_30_1200'
down_revision = '2026_12_29_1200'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('doc', sa.Column('text_size', sa.Integer(), nullable=True))
    op.execute('CREATE INDEX IF NOT EXISTS doc_section_id_doc_id_idx ON doc_section (id, doc_id)')
    op.execute('ANALYZE doc_section_id_doc_id_idx')


def downgrade():
    op.execute('DROP INDEX IF EXISTS doc_section_id_doc_id_idx')
    with op.batch_alter_table('doc') as batch_op:
        batch_op.drop_column('text_size')
