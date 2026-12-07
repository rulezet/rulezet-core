"""rule.locked_fields: fields set by hand ("|platforms|malware|") that the automatic detection
(on save and in the bulk jobs) leaves alone

Revision ID: d4b8f2a6c913
Revises: c3a7e5d91b42
Create Date: 2026-12-07
"""
from alembic import op
import sqlalchemy as sa

revision = 'd4b8f2a6c913'
down_revision = 'c3a7e5d91b42'
branch_labels = None
depends_on = None


def upgrade():
    # nullable, no default: instant on a 600 000-row table (no rewrite)
    with op.batch_alter_table('rule', schema=None) as batch_op:
        batch_op.add_column(sa.Column('locked_fields', sa.String(length=100), nullable=True))


def downgrade():
    with op.batch_alter_table('rule', schema=None) as batch_op:
        batch_op.drop_column('locked_fields')
