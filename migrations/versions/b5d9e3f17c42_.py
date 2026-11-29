"""Add the time Sportarr marked the file of a sports event missing.

Revision ID: b5d9e3f17c42
Revises: e41b7c9d2a60
Create Date: 2026-11-29 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


revision = 'b5d9e3f17c42'
down_revision = 'e41b7c9d2a60'
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table('table_sports_events'):
        return

    # A fresh database gets the column from the model before this runs.
    columns = {column['name'] for column in inspector.get_columns('table_sports_events')}
    if 'missingSince' not in columns:
        op.add_column('table_sports_events', sa.Column('missingSince', sa.Text(), nullable=True))


def downgrade() -> None:
    pass
