"""git sources: details read from the repository's host (description, owner picture, stars…) — only adds columns

Revision ID: a7c4e9d2b6f3
Revises: f3a9c2e7b5d1
"""
from alembic import op
import sqlalchemy as sa

revision = 'a7c4e9d2b6f3'
down_revision = 'f3a9c2e7b5d1'
branch_labels = None
depends_on = None

COLUMNS = [
    ('description', sa.Text()), ('avatar_file', sa.String(120)), ('homepage', sa.String(500)),
    ('language', sa.String(80)), ('topics', sa.JSON()), ('stars', sa.Integer()), ('forks', sa.Integer()),
    ('default_branch', sa.String(255)), ('archived', sa.Boolean()), ('pushed_at', sa.DateTime()),
    ('meta_synced_at', sa.DateTime()), ('meta_error', sa.String(255)),
]


def upgrade():
    with op.batch_alter_table('github_repo') as batch:
        for name, type_ in COLUMNS:
            batch.add_column(sa.Column(name, type_, nullable=True))


def downgrade():
    with op.batch_alter_table('github_repo') as batch:
        for name, _ in reversed(COLUMNS):
            batch.drop_column(name)
