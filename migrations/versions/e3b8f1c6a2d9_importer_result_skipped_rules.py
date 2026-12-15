"""importer_result.skipped_rules: the rules an import skipped (already in Rulezet), with the rule they match

Revision ID: e3b8f1c6a2d9
Revises: d9a4c7b2e5f8
Create Date: 2026-12-15
"""
from alembic import op
import sqlalchemy as sa

revision = 'e3b8f1c6a2d9'
down_revision = 'd9a4c7b2e5f8'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('importer_result', schema=None) as batch_op:
        batch_op.add_column(sa.Column('skipped_rules', sa.JSON(), nullable=True))


def downgrade():
    with op.batch_alter_table('importer_result', schema=None) as batch_op:
        batch_op.drop_column('skipped_rules')
