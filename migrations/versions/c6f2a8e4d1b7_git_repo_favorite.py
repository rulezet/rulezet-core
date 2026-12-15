"""git sources: favourites (git_repo_favorite) — only adds a table

Revision ID: c6f2a8e4d1b7
Revises: b3e8d1f5c2a9
"""
from alembic import op
import sqlalchemy as sa

revision = 'c6f2a8e4d1b7'
down_revision = 'b3e8d1f5c2a9'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'git_repo_favorite',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('user.id', ondelete='CASCADE'), nullable=False),
        sa.Column('repo_id', sa.Integer(), sa.ForeignKey('github_repo.id', ondelete='CASCADE'), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.UniqueConstraint('user_id', 'repo_id', name='uq_git_repo_favorite'),
    )
    op.create_index('ix_git_repo_favorite_user_id', 'git_repo_favorite', ['user_id'])
    op.create_index('ix_git_repo_favorite_repo_id', 'git_repo_favorite', ['repo_id'])


def downgrade():
    op.drop_index('ix_git_repo_favorite_repo_id', table_name='git_repo_favorite')
    op.drop_index('ix_git_repo_favorite_user_id', table_name='git_repo_favorite')
    op.drop_table('git_repo_favorite')
