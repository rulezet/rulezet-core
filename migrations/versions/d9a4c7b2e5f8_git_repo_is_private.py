"""git sources: is_private (the host could not find it, or an admin said so) — only adds a column

Revision ID: d9a4c7b2e5f8
Revises: c6f2a8e4d1b7
"""
from alembic import op
import sqlalchemy as sa

revision = 'd9a4c7b2e5f8'
down_revision = 'c6f2a8e4d1b7'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('github_repo') as batch:
        batch.add_column(sa.Column('is_private', sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.create_index('ix_github_repo_is_private', ['is_private'])


def downgrade():
    with op.batch_alter_table('github_repo') as batch:
        batch.drop_index('ix_github_repo_is_private')
        batch.drop_column('is_private')
