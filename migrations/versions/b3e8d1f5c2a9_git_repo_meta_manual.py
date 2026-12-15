"""git sources: fields of the host details set by hand by an admin — only adds a column

Revision ID: b3e8d1f5c2a9
Revises: a7c4e9d2b6f3
"""
from alembic import op
import sqlalchemy as sa

revision = 'b3e8d1f5c2a9'
down_revision = 'a7c4e9d2b6f3'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('github_repo') as batch:
        batch.add_column(sa.Column('meta_manual', sa.JSON(), nullable=True))


def downgrade():
    with op.batch_alter_table('github_repo') as batch:
        batch.drop_column('meta_manual')
