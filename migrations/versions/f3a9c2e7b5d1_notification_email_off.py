"""Notification preferences: emails turned off per kind (only adds)

Revision ID: f3a9c2e7b5d1
Revises: d4b8f2a6c913
"""
from alembic import op
import sqlalchemy as sa

revision = 'f3a9c2e7b5d1'
down_revision = 'd4b8f2a6c913'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('notification_preference') as batch_op:
        batch_op.add_column(sa.Column('email_off', sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table('notification_preference') as batch_op:
        batch_op.drop_column('email_off')
