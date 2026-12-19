"""Store subtitle provider hashes in the media tables.

Revision ID: 7a18cc50f39e
Revises: b5d9e3f17c42
"""
from alembic import op
import sqlalchemy as sa

revision = '7a18cc50f39e'
down_revision = 'b5d9e3f17c42'
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    for table in ('table_episodes', 'table_movies', 'table_sports_events'):
        columns = {column['name'] for column in inspector.get_columns(table)}
        if 'video_hashes' not in columns:
            op.add_column(table, sa.Column('video_hashes', sa.JSON(), nullable=True))


def downgrade():
    for table in ('table_sports_events', 'table_movies', 'table_episodes'):
        op.drop_column(table, 'video_hashes')
