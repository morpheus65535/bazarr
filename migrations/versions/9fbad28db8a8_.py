"""Add subtitle workflows, their media and history columns, and when a subtitle became missing.

Revision ID: 9fbad28db8a8
Revises: 7a18cc50f39e
"""
from datetime import datetime

from alembic import op
import sqlalchemy as sa

revision = '9fbad28db8a8'
down_revision = '7a18cc50f39e'
branch_labels = None
depends_on = None

# The built-in default workflow. It has no row in table_workflows, so the media columns have no foreign key.
DEFAULT_WORKFLOW_ID = '65535'

MEDIA_TABLES = (
    ('table_shows', 'ix_shows_workflow_id'),
    ('table_movies', 'ix_movies_workflow_id'),
    ('table_sports_leagues', 'ix_sports_leagues_workflow_id'),
)
HISTORY_TABLES = ('table_history', 'table_history_movie', 'table_history_sports')


def _column_names(table_name: str) -> set[str]:
    """
    Return the column names of a table as they are in the database now.

    A new inspector is used on every call, so columns added earlier in this revision are seen.

    :param table_name: Name of the table to reflect.
    :return: The set of column names.
    """
    return {column['name'] for column in sa.inspect(op.get_bind()).get_columns(table_name)}


def _index_names(table_name: str) -> set[str]:
    """
    Return the index names of a table as they are in the database now.

    :param table_name: Name of the table to reflect.
    :return: The set of index names. SQLite and PostgreSQL name every reflected index.
    """
    return {index['name'] for index in sa.inspect(op.get_bind()).get_indexes(table_name)}


def _create_workflows_table() -> None:
    """
    Create table_workflows unless it exists.

    init_db() runs create_all() before the migrations, so on a normal start the table is already built from the model
    and this does nothing.

    :return: None
    """
    if sa.inspect(op.get_bind()).has_table('table_workflows'):
        return
    op.create_table(
        'table_workflows',
        sa.Column('workflowId', sa.Integer(), nullable=False),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('tag', sa.Text(), nullable=True),
        sa.Column('definition', sa.Text(), nullable=False),
        sa.Column('created_at_timestamp', sa.DateTime(), nullable=True),
        sa.Column('updated_at_timestamp', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('workflowId'),
        sa.UniqueConstraint('name', name='uc_workflows_name'),
        sa.UniqueConstraint('tag', name='uc_workflows_tag'),
        # SQLite only: never reuse the id of a deleted workflow. PostgreSQL ignores it, its sequence never reuses ids.
        sqlite_autoincrement=True,
    )


def _add_media_workflow_columns() -> None:
    """
    Add the indexed workflowId column to the series, movies and leagues tables.

    Existing rows get the default workflow from the server default.

    :return: None
    """
    inspector = sa.inspect(op.get_bind())
    for table_name, index_name in MEDIA_TABLES:
        if not inspector.has_table(table_name):
            continue
        if 'workflowId' not in _column_names(table_name):
            op.add_column(table_name, sa.Column('workflowId', sa.Integer(), nullable=False,
                                                server_default=DEFAULT_WORKFLOW_ID))
        if index_name not in _index_names(table_name):
            op.create_index(index_name, table_name, ['workflowId'], unique=False)


def _add_history_workflow_columns() -> None:
    """
    Add the nullable workflowId and workflowAttempt columns to the three history tables.

    Existing rows keep null in both, since no workflow produced them.

    :return: None
    """
    inspector = sa.inspect(op.get_bind())
    for table_name in HISTORY_TABLES:
        if not inspector.has_table(table_name):
            continue
        columns = _column_names(table_name)
        if 'workflowId' not in columns:
            op.add_column(table_name, sa.Column('workflowId', sa.Integer(), nullable=True))
        if 'workflowAttempt' not in columns:
            op.add_column(table_name, sa.Column('workflowAttempt', sa.Text(), nullable=True))


def _add_missing_since() -> None:
    """
    Add missingSince to table_missing_subtitles and fill it for the rows that have none.

    The first failed search of the same language is the oldest known time it was missing, so it is used when there is
    one. Otherwise the time of the migration is used: the real time is unknown, and an earlier guess could make a
    workflow condition such as "only after missing 7 days" true on the first search after the upgrade.

    :return: None
    """
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table('table_missing_subtitles'):
        return
    if 'missingSince' not in _column_names('table_missing_subtitles'):
        op.add_column('table_missing_subtitles', sa.Column('missingSince', sa.Float(), nullable=True))

    missing = sa.table('table_missing_subtitles',
                       sa.column('media_type', sa.Text()),
                       sa.column('media_id', sa.Integer()),
                       sa.column('language', sa.Text()),
                       sa.column('missingSince', sa.Float()))
    now = sa.literal(datetime.timestamp(datetime.now()), sa.Float())
    missing_since: sa.ColumnElement = now
    if inspector.has_table('table_failed_subtitle_attempts'):
        failed = sa.table('table_failed_subtitle_attempts',
                          sa.column('media_type', sa.Text()),
                          sa.column('media_id', sa.Integer()),
                          sa.column('language', sa.Text()),
                          sa.column('initial_attempt_at', sa.Float()))
        # min() keeps the subquery to one row even if a database lacks the unique constraint.
        first_failure = (
            sa.select(sa.func.min(failed.c.initial_attempt_at))
            .where(failed.c.media_type == missing.c.media_type)
            .where(failed.c.media_id == missing.c.media_id)
            .where(failed.c.language == missing.c.language)
            .scalar_subquery()
        )
        missing_since = sa.func.coalesce(first_failure, now)
    bind.execute(missing.update().where(missing.c.missingSince.is_(None)).values(missingSince=missing_since))


def upgrade() -> None:
    """
    Add the subtitle workflows schema. Every table, column and index is checked first, so the revision does nothing
    for what create_all() already built, and a failed statement never has to be caught.

    :return: None
    """
    _create_workflows_table()
    _add_media_workflow_columns()
    _add_history_workflow_columns()
    _add_missing_since()


def downgrade() -> None:
    """
    Downgrades are not supported, as in the other revisions.

    :return: None
    """
    pass
