# coding=utf-8

from sqlalchemy import Table

from datetime import datetime
from contextlib import contextmanager

from sqlalchemy import case, func, or_
from sqlalchemy.engine import Connection

from app.database import (
    TableEpisodes,
    TableFailedSubtitleAttempts,
    TableMissingSubtitles,
    TableMovies,
    TableShows,
    TableSportsEvents,
    TableSportsLeagues,
    database,
    delete,
    insert,
    select,
)
from subtitles.adaptive_searching import (
    get_adaptive_search_policy,
    get_active_search_languages,
    get_attempt_windows,
)
from subtitles.language_utils import parse_language_token
from subtitles.serialization import parse_missing_subtitles

WANTED_STATE_QUERY_BATCH_SIZE = 5000
# Leave room for the media-type parameter under SQLite's older bind limit.
WANTED_STATE_ID_QUERY_BATCH_SIZE = 900
FAILED_ATTEMPT_UPSERT_BATCH_SIZE = 100


def _iter_chunks(items, batch_size=None):
    if batch_size is None:
        batch_size = WANTED_STATE_QUERY_BATCH_SIZE
    for index in range(0, len(items), batch_size):
        yield items[index:index + batch_size]


def _normalize_media_ids(media_ids, coerce_int=False):
    if isinstance(media_ids, (int, str)):
        media_ids = [media_ids]
    else:
        media_ids = list(dict.fromkeys(media_ids))

    if coerce_int:
        return list(dict.fromkeys(int(media_id) for media_id in media_ids))
    return media_ids


def get_missing_subtitle_rows(media_type, media_id, missing_subtitles):
    rows = []
    seen_languages = set()
    for language in parse_missing_subtitles(missing_subtitles):
        parsed_language = parse_language_token(language)
        if parsed_language is not None:
            language = parsed_language[0]
        if language in seen_languages:
            continue
        seen_languages.add(language)
        rows.append({
            "media_type": media_type,
            "media_id": media_id,
            "language": language,
        })

    return rows


def get_failed_subtitle_attempt_rows(media_type, media_id, failed_attempts):
    rows = []
    for language, attempt_window in get_attempt_windows(failed_attempts).items():
        rows.append({
            "media_type": media_type,
            "media_id": media_id,
            "language": language,
            "initial_attempt_at": attempt_window[0],
            "latest_attempt_at": attempt_window[1],
        })

    return rows


def refresh_failed_subtitle_attempts(media_type, media_id, failed_attempts):
    database.execute(
        delete(TableFailedSubtitleAttempts)
        .where(TableFailedSubtitleAttempts.media_type == media_type)
        .where(TableFailedSubtitleAttempts.media_id == media_id)
    )

    rows = get_failed_subtitle_attempt_rows(media_type, media_id, failed_attempts)
    if rows:
        database.execute(insert(TableFailedSubtitleAttempts), rows)


def record_failed_subtitle_attempts(media_type, media_id, languages):
    if isinstance(languages, str):
        languages = [languages]
    record_failed_subtitle_attempts_map(media_type, {media_id: languages})


def record_failed_subtitle_attempts_map(media_type, languages_by_media_id, attempted_at_by_media_id=None):
    attempted_at_by_media_id = attempted_at_by_media_id or {}
    normalized_languages = {}
    for media_id, languages in languages_by_media_id.items():
        if not languages:
            continue
        if isinstance(languages, str):
            languages = [languages]
        canonical_languages = dict.fromkeys(
            parsed[0] for language in languages
            if (parsed := parse_language_token(language)) is not None
        )
        if canonical_languages:
            normalized_languages[media_id] = list(canonical_languages)
    if not normalized_languages:
        return

    media_table, media_id_column = {
        'movie': (TableMovies.__table__, 'radarrId'),
        'series': (TableEpisodes.__table__, 'sonarrEpisodeId'),
        'sports': (TableSportsEvents.__table__, 'id'),
    }[media_type]
    for media_id_chunk in _iter_chunks(list(normalized_languages), WANTED_STATE_ID_QUERY_BATCH_SIZE):
        with _wanted_state_transaction() as connection:
            # Lock surviving media so deletion cannot leave orphan retry rows.
            media_ids_to_update = connection.execute(
                select(media_table.c[media_id_column])
                .where(media_table.c[media_id_column].in_(media_id_chunk))
                .order_by(media_table.c[media_id_column])
                .with_for_update()
            ).scalars().all()
            current_timestamp = datetime.timestamp(datetime.now())
            rows = [
                {
                    "media_type": media_type,
                    "media_id": media_id,
                    "language": language,
                    "initial_attempt_at": attempted_at_by_media_id.get(media_id, current_timestamp),
                    "latest_attempt_at": attempted_at_by_media_id.get(media_id, current_timestamp),
                }
                for media_id in media_ids_to_update
                for language in normalized_languages[media_id]
            ]
            initial_timestamp = TableFailedSubtitleAttempts.initial_attempt_at
            latest_timestamp = TableFailedSubtitleAttempts.latest_attempt_at
            incoming_timestamp = insert(TableFailedSubtitleAttempts).excluded.latest_attempt_at
            incoming_initial_timestamp = insert(TableFailedSubtitleAttempts).excluded.initial_attempt_at
            for row_chunk in _iter_chunks(rows, FAILED_ATTEMPT_UPSERT_BATCH_SIZE):
                statement = insert(TableFailedSubtitleAttempts).values(row_chunk)
                connection.execute(
                    statement.on_conflict_do_update(
                        index_elements=["media_type", "media_id", "language"],
                        set_={
                            "initial_attempt_at": case(
                                (initial_timestamp > incoming_initial_timestamp, incoming_initial_timestamp),
                                else_=initial_timestamp,
                            ),
                            "latest_attempt_at": case(
                                (latest_timestamp < incoming_timestamp, incoming_timestamp),
                                else_=latest_timestamp,
                            ),
                        },
                    )
                )


def _set_missing_since(rows: list[dict], known_missing_since: dict[str, float | None]) -> list[dict]:
    """
    Add to each missing language row the time since when that language has been missing.

    :param rows: Rows built by :func:`get_missing_subtitle_rows`.
    :type rows: list[dict]
    :param known_missing_since: Stored timestamp of each language which is already missing.
    :type known_missing_since: dict[str, float | None]
    :return: Copies of the rows. A language which stays missing keeps its timestamp. A newly missing language, or one
        stored without a timestamp, gets the current time.
    :rtype: list[dict]
    """
    now = datetime.timestamp(datetime.now())
    timestamped_rows = []
    for row in rows:
        missing_since = known_missing_since.get(row['language'])
        timestamped_rows.append({**row, "missingSince": now if missing_since is None else missing_since})

    return timestamped_rows


def refresh_wanted_search_state(
    media_type: str,
    media_id: int,
    missing_subtitles: str | list[str] | None,
    failed_attempts: str | list | None = None,
    refresh_failed_attempts: bool = True,
) -> None:
    """
    Replace the missing languages of a media, and by default its failed search attempts.

    :param media_type: One of ``movie``, ``series`` or ``sports``.
    :type media_type: str
    :param media_id: Id of the movie, episode or sports event row.
    :type media_id: int
    :param missing_subtitles: Languages which are now missing.
    :type missing_subtitles: str | list[str] | None
    :param failed_attempts: Failed search attempts to store.
    :type failed_attempts: str | list | None
    :param refresh_failed_attempts: Whether to replace the stored failed search attempts.
    :type refresh_failed_attempts: bool
    :return: None
    :rtype: None
    """
    missing_filter = (
        (TableMissingSubtitles.media_type == media_type) &
        (TableMissingSubtitles.media_id == media_id)
    )
    known_missing_since = {
        row.language: row.missingSince
        for row in database.execute(
            select(TableMissingSubtitles.language, TableMissingSubtitles.missingSince).where(missing_filter)
        )
    }
    database.execute(delete(TableMissingSubtitles).where(missing_filter))

    rows = get_missing_subtitle_rows(
        media_type,
        media_id,
        missing_subtitles,
    )
    if rows:
        database.execute(insert(TableMissingSubtitles), _set_missing_since(rows, known_missing_since))
    if refresh_failed_attempts:
        refresh_failed_subtitle_attempts(media_type, media_id, failed_attempts)


@contextmanager
def _wanted_state_transaction():
    bind = database.get_bind()
    if isinstance(bind, Connection):
        # Respect an existing transaction (for example a caller's unit of work).
        with bind.begin_nested():
            yield bind
        return

    # Runtime sessions use AUTOCOMMIT. Give these related writes their own real
    # transaction, without changing the isolation of the caller's connection.
    with bind.connect().execution_options(isolation_level=bind.dialect.default_isolation_level) as connection:
        with connection.begin():
            if connection.dialect.name == 'sqlite':
                connection.exec_driver_sql('BEGIN IMMEDIATE')
            yield connection


def store_missing_subtitles(
    table: Table,
    id_column_name: str,
    media_type: str,
    media_id: int,
    missing_subtitles: str | list[str] | None,
) -> None:
    """Save missing languages and mark their calculation complete in one transaction."""
    id_column = table.c[id_column_name]
    rows = get_missing_subtitle_rows(media_type, media_id, missing_subtitles)
    with _wanted_state_transaction() as connection:
        media = connection.execute(
            select(table.c.missing_subtitles_calculated).where(id_column == media_id).with_for_update()
        ).first()
        if media is None:
            return
        if not media.missing_subtitles_calculated:
            connection.execute(
                table.update().where(id_column == media_id).values(missing_subtitles_calculated=True)
            )

        missing_filter = (
            (TableMissingSubtitles.media_type == media_type) &
            (TableMissingSubtitles.media_id == media_id)
        )
        current_rows = connection.execute(
            select(TableMissingSubtitles.language, TableMissingSubtitles.missingSince)
            .where(missing_filter)
            .order_by(TableMissingSubtitles.id)
        ).all()
        known_missing_since = {row.language: row.missingSince for row in current_rows}
        if [row.language for row in current_rows] != [row['language'] for row in rows]:
            connection.execute(delete(TableMissingSubtitles).where(missing_filter))
            if rows:
                connection.execute(insert(TableMissingSubtitles), _set_missing_since(rows, known_missing_since))
        elif None in known_missing_since.values():
            connection.execute(
                TableMissingSubtitles.__table__.update()
                .where(missing_filter & TableMissingSubtitles.missingSince.is_(None))
                .values(missingSince=datetime.timestamp(datetime.now()))
            )


def get_missing_languages(media_type, media_id):
    languages = [
        row.language
        for row in database.execute(
            select(TableMissingSubtitles.language)
            .where(TableMissingSubtitles.media_type == media_type)
            .where(TableMissingSubtitles.media_id == media_id)
            .order_by(TableMissingSubtitles.id)
        )
    ]
    if languages:
        return languages

    return []


def missing_subtitles_need_calculation(calculated: bool) -> bool:
    return not calculated


def get_missing_languages_map(media_type, media_ids):
    media_ids = _normalize_media_ids(media_ids)
    missing_languages = {media_id: [] for media_id in media_ids}
    if not media_ids:
        return missing_languages

    for media_id_chunk in _iter_chunks(media_ids, WANTED_STATE_ID_QUERY_BATCH_SIZE):
        for row in database.execute(
            select(TableMissingSubtitles.media_id, TableMissingSubtitles.language)
            .where(TableMissingSubtitles.media_type == media_type)
            .where(TableMissingSubtitles.media_id.in_(media_id_chunk))
            .order_by(TableMissingSubtitles.id)
        ):
            missing_languages[row.media_id].append(row.language)

    return missing_languages


def delete_wanted_search_state(media_type, media_ids, connection=None):
    executor = database if connection is None else connection
    media_ids = _normalize_media_ids(media_ids, coerce_int=True)

    for media_id_chunk in _iter_chunks(media_ids, WANTED_STATE_ID_QUERY_BATCH_SIZE):
        if not media_id_chunk:
            continue
        executor.execute(
            delete(TableMissingSubtitles)
            .where(TableMissingSubtitles.media_type == media_type)
            .where(TableMissingSubtitles.media_id.in_(media_id_chunk))
        )
        executor.execute(
            delete(TableFailedSubtitleAttempts)
            .where(TableFailedSubtitleAttempts.media_type == media_type)
            .where(TableFailedSubtitleAttempts.media_id.in_(media_id_chunk))
        )


def delete_media_and_wanted_search_state(media_type, table, id_column_name, media_ids):
    """Delete media and its normalized search state atomically."""
    media_table = getattr(table, '__table__', table)
    media_ids = _normalize_media_ids(media_ids, coerce_int=True)
    deleted_ids = []

    for media_id_chunk in _iter_chunks(media_ids, WANTED_STATE_ID_QUERY_BATCH_SIZE):
        if not media_id_chunk:
            continue
        with _wanted_state_transaction() as connection:
            locked_ids = connection.execute(
                select(media_table.c[id_column_name])
                .where(media_table.c[id_column_name].in_(media_id_chunk))
                .order_by(media_table.c[id_column_name])
                .with_for_update()
            ).scalars().all()
            if not locked_ids:
                continue
            connection.execute(
                delete(media_table).where(media_table.c[id_column_name].in_(locked_ids))
            )
            delete_wanted_search_state(media_type, locked_ids, connection=connection)
            deleted_ids.extend(locked_ids)

    return deleted_ids


def delete_series_and_wanted_search_state(series_id):
    """Delete a series and its episode search state in one writer transaction."""
    series_id = int(series_id)
    with _wanted_state_transaction() as connection:
        # Lock the parent before reading its episodes, also blocking new episode
        # inserts on PostgreSQL. SQLite serializes writers with BEGIN IMMEDIATE.
        if connection.execute(
            select(TableShows.sonarrSeriesId)
            .where(TableShows.sonarrSeriesId == series_id).with_for_update()
        ).first() is None:
            return
        episode_ids = connection.execute(
            select(TableEpisodes.sonarrEpisodeId)
            .where(TableEpisodes.sonarrSeriesId == series_id)
        ).scalars().all()
        # Cascading episode deletion waits for any active episode state writer;
        # cleanup then includes the state it committed before releasing its lock.
        connection.execute(delete(TableShows).where(TableShows.sonarrSeriesId == series_id))
        delete_wanted_search_state('series', episode_ids, connection=connection)


def delete_league_and_wanted_search_state(league_id):
    """Delete a league and its sports event search state in one writer transaction."""
    league_id = int(league_id)
    with _wanted_state_transaction() as connection:
        # Lock the parent before reading its events, as series deletion does.
        if connection.execute(
            select(TableSportsLeagues.sportarrLeagueId)
            .where(TableSportsLeagues.sportarrLeagueId == league_id).with_for_update()
        ).first() is None:
            return
        event_ids = connection.execute(
            select(TableSportsEvents.id)
            .where(TableSportsEvents.sportarrLeagueId == league_id)
        ).scalars().all()
        connection.execute(delete(TableSportsLeagues).where(TableSportsLeagues.sportarrLeagueId == league_id))
        delete_wanted_search_state('sports', event_ids, connection=connection)


def get_failed_attempt_pairs(media_type, media_id):
    attempts = []
    for row in database.execute(
        select(
            TableFailedSubtitleAttempts.language,
            TableFailedSubtitleAttempts.initial_attempt_at,
            TableFailedSubtitleAttempts.latest_attempt_at,
        )
        .where(TableFailedSubtitleAttempts.media_type == media_type)
        .where(TableFailedSubtitleAttempts.media_id == media_id)
    ):
        attempts.append([row.language, row.initial_attempt_at])
        if row.latest_attempt_at != row.initial_attempt_at:
            attempts.append([row.language, row.latest_attempt_at])

    return attempts


def get_due_missing_languages_for_media(media_type, media_id, adaptive_search_policy=None):
    if adaptive_search_policy is None:
        adaptive_search_policy = get_adaptive_search_policy()

    return get_active_search_languages(
        get_missing_languages(media_type, media_id),
        get_failed_attempt_pairs(media_type, media_id),
        adaptive_search_policy=adaptive_search_policy,
    )


def due_missing_languages_statement(media_type, adaptive_search_policy):
    statement = (
        select(TableMissingSubtitles.media_id, TableMissingSubtitles.language)
        .where(TableMissingSubtitles.media_type == media_type)
    )

    if adaptive_search_policy is None:
        return statement

    initial_search_cutoff = adaptive_search_policy["initial_search_cutoff"]
    latest_search_cutoff = adaptive_search_policy["latest_search_cutoff"]

    return (
        statement
        .outerjoin(
            TableFailedSubtitleAttempts,
            (TableFailedSubtitleAttempts.media_type == TableMissingSubtitles.media_type) &
            (TableFailedSubtitleAttempts.media_id == TableMissingSubtitles.media_id) &
            (TableFailedSubtitleAttempts.language == TableMissingSubtitles.language),
        )
        .where(or_(
            TableFailedSubtitleAttempts.id.is_(None),
            TableFailedSubtitleAttempts.initial_attempt_at > initial_search_cutoff,
            TableFailedSubtitleAttempts.latest_attempt_at <= latest_search_cutoff,
        ))
    )


def count_due_missing_media(media_type, adaptive_search_policy=None):
    if adaptive_search_policy is None:
        adaptive_search_policy = get_adaptive_search_policy()

    return database.execute(
        due_missing_languages_statement(media_type, adaptive_search_policy)
        .with_only_columns(func.count(func.distinct(TableMissingSubtitles.media_id)))
        .order_by(None)
    ).scalar() or 0


def iter_due_missing_languages_maps(media_type, adaptive_search_policy=None, batch_size=None,
                                   eligible_media_ids=None):
    if batch_size is None:
        batch_size = WANTED_STATE_QUERY_BATCH_SIZE
    if batch_size < 1:
        raise ValueError('batch_size must be positive')
    if adaptive_search_policy is None:
        adaptive_search_policy = get_adaptive_search_policy()

    statement = due_missing_languages_statement(media_type, adaptive_search_policy)
    if eligible_media_ids is not None:
        statement = statement.where(TableMissingSubtitles.media_id.in_(eligible_media_ids))
    last_media_id = None
    while True:
        # Keyset pagination bounds ORM buffering and tolerates searches deleting
        # earlier rows between batches. Fetch all languages for each selected ID.
        ids_statement = (
            statement.with_only_columns(TableMissingSubtitles.media_id)
            .distinct().order_by(TableMissingSubtitles.media_id).limit(batch_size)
        )
        if last_media_id is not None:
            ids_statement = ids_statement.where(TableMissingSubtitles.media_id > last_media_id)
        media_ids = database.execute(ids_statement).scalars().all()
        if not media_ids:
            return
        due_languages = {}
        for media_id_chunk in _iter_chunks(media_ids, WANTED_STATE_ID_QUERY_BATCH_SIZE):
            for row in database.execute(
                statement.where(TableMissingSubtitles.media_id.in_(media_id_chunk))
                .order_by(TableMissingSubtitles.media_id, TableMissingSubtitles.id)
            ):
                due_languages.setdefault(row.media_id, []).append(row.language)
        last_media_id = media_ids[-1]
        yield due_languages


def get_due_missing_languages_map(media_type, media_ids=None, adaptive_search_policy=None):
    has_media_filter = media_ids is not None
    if has_media_filter:
        media_ids = list(dict.fromkeys(media_ids))
        due_languages = {media_id: [] for media_id in media_ids}
        if not media_ids:
            return due_languages
    else:
        due_languages = {}

    if adaptive_search_policy is None:
        adaptive_search_policy = get_adaptive_search_policy()

    if adaptive_search_policy is None:
        if has_media_filter:
            return get_missing_languages_map(media_type, media_ids)

        for row in database.execute(
            select(TableMissingSubtitles.media_id, TableMissingSubtitles.language)
            .where(TableMissingSubtitles.media_type == media_type)
            .order_by(TableMissingSubtitles.id)
        ):
            due_languages.setdefault(row.media_id, []).append(row.language)
        return due_languages

    statement = (
        due_missing_languages_statement(media_type, adaptive_search_policy)
        .order_by(TableMissingSubtitles.id)
    )
    if has_media_filter:
        for media_id_chunk in _iter_chunks(media_ids, WANTED_STATE_ID_QUERY_BATCH_SIZE):
            for row in database.execute(
                statement.where(TableMissingSubtitles.media_id.in_(media_id_chunk))
            ):
                due_languages.setdefault(row.media_id, []).append(row.language)
    else:
        for row in database.execute(statement):
            due_languages.setdefault(row.media_id, []).append(row.language)

    return due_languages
