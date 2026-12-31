# -*- coding: utf-8 -*-
import ast
import atexit
import json
import logging
import os
import flask_migrate
import signal
from collections import defaultdict

from dogpile.cache import make_region
from flask import Flask
from datetime import datetime
from typing import List

from sqlalchemy import create_engine, inspect, DateTime, Float, ForeignKey, Integer, LargeBinary, Text, text, \
    BigInteger, Boolean, Index, JSON
# importing here to be indirectly imported in other modules later
from sqlalchemy import update, delete, select, func, UniqueConstraint  # noqa W0611
from sqlalchemy.orm import scoped_session, sessionmaker, mapped_column, close_all_sessions, declarative_base, Mapped
from sqlalchemy.pool import NullPool
from alembic.migration import MigrationContext

from flask_sqlalchemy import SQLAlchemy

from .config import settings
from .get_args import args
from utilities.text_list import parse_text_list_or_default
from utilities.path_mappings import path_mappings
from .profile_migration import convert_basic_profile

logger = logging.getLogger(__name__)

SUBTITLE_MAP_QUERY_BATCH_SIZE = 900

PROFILE_TYPE_BASIC = 'basic'
PROFILE_TYPE_ENHANCED = 'enhanced'

# Built-in default subtitle workflow, stored as the media column value. It has no row in table_workflows. Same
# value as subtitles.workflows.model.DEFAULT_WORKFLOW_ID, kept here so the models do not import that package.
_DEFAULT_WORKFLOW_ID = 65535

POSTGRES_ENABLED_ENV = os.getenv("POSTGRES_ENABLED")
if POSTGRES_ENABLED_ENV:
    postgresql = POSTGRES_ENABLED_ENV.lower() == 'true'
else:
    postgresql = settings.postgresql.enabled

region = make_region().configure('dogpile.cache.memory')

migrations_directory = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), 'migrations')

if postgresql:
    # insert is different between database types
    from sqlalchemy.dialects.postgresql import insert  # noqa E402
    from sqlalchemy.engine import URL, make_url  # noqa E402

    postgres_database = os.getenv("POSTGRES_DATABASE", settings.postgresql.database)
    postgres_username = os.getenv("POSTGRES_USERNAME", settings.postgresql.username)
    postgres_password = os.getenv("POSTGRES_PASSWORD", settings.postgresql.password)
    postgres_host = os.getenv("POSTGRES_HOST", settings.postgresql.host)
    postgres_port = os.getenv("POSTGRES_PORT", settings.postgresql.port)
    postgres_url = os.getenv("POSTGRES_URL", settings.postgresql.url)

    if postgres_url:
        url = make_url(postgres_url)
        backend_name = url.get_backend_name()
        if backend_name != 'postgresql':
            raise ValueError(f"Invalid Postgres URL, scheme must be 'postgresql', got {backend_name}")
        
        # Allow overriding individual components of the URL
        url_overrides = {
            'username': postgres_username if postgres_username else None,
            'password': postgres_password if postgres_password else None,
            'host': postgres_host if postgres_host else None,
            'port': postgres_port if postgres_port else None,
            'database': postgres_database if postgres_database else None,
        }
        url = url.set(**{k: v for k, v in url_overrides.items()})
    else:
        url = URL.create(
            drivername="postgresql",
            username=postgres_username,
            password=postgres_password,
            host=postgres_host,
            port=postgres_port,
            database=postgres_database
        )
    logger.debug(f"Connecting to PostgreSQL database: {url.render_as_string(hide_password=True)}")
    
    engine = create_engine(url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
else:
    # insert is different between database types
    from sqlalchemy.dialects.sqlite import insert  # noqa E402
    url = f'sqlite:///{os.path.join(args.config_dir, "db", "bazarr.db")}'
    logger.debug(f"Connecting to SQLite database: {url}")
    engine = create_engine(url, poolclass=NullPool, isolation_level="AUTOCOMMIT")

    from sqlalchemy.engine import Engine
    from sqlalchemy import event

    @event.listens_for(Engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=FULL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=60000")
        cursor.close()

session_factory = sessionmaker(bind=engine)
database = scoped_session(session_factory)


def close_database():
    close_all_sessions()
    engine.dispose()


@atexit.register
def _stop_worker_threads():
    database.remove()


signal.signal(signal.SIGTERM, lambda signal_no, frame: close_database())

Base = declarative_base()
metadata = Base.metadata


class System(Base):
    __tablename__ = 'system'

    id = mapped_column(Integer, primary_key=True)
    configured = mapped_column(Text)
    updated = mapped_column(Text)


class TableAnnouncements(Base):
    __tablename__ = 'table_announcements'

    id = mapped_column(Integer, primary_key=True)
    timestamp = mapped_column(DateTime, nullable=False, default=datetime.now)
    hash = mapped_column(Text)
    text = mapped_column(Text)


class TableBlacklist(Base):
    __tablename__ = 'table_blacklist'

    id = mapped_column(Integer, primary_key=True)
    language = mapped_column(Text)
    provider = mapped_column(Text)
    sonarr_episode_id = mapped_column(Integer, ForeignKey('table_episodes.sonarrEpisodeId', ondelete='CASCADE'))
    sonarr_series_id = mapped_column(Integer, ForeignKey('table_shows.sonarrSeriesId', ondelete='CASCADE'))
    subs_id = mapped_column(Text)
    timestamp = mapped_column(DateTime, default=datetime.now)


class TableBlacklistMovie(Base):
    __tablename__ = 'table_blacklist_movie'

    id = mapped_column(Integer, primary_key=True)
    language = mapped_column(Text)
    provider = mapped_column(Text)
    radarr_id = mapped_column(Integer, ForeignKey('table_movies.radarrId', ondelete='CASCADE'))
    subs_id = mapped_column(Text)
    timestamp = mapped_column(DateTime, default=datetime.now)


class TableEpisodes(Base):
    __tablename__ = 'table_episodes'

    absoluteEpisode = mapped_column(Integer)
    audio_codec = mapped_column(Text)
    audio_language = mapped_column(Text)
    created_at_timestamp = mapped_column(DateTime)
    episode = mapped_column(Integer, nullable=False)
    episode_file_id = mapped_column(Integer)
    ffprobe_cache = mapped_column(LargeBinary)
    video_hashes = mapped_column(JSON)
    file_size = mapped_column(BigInteger)
    format = mapped_column(Text)
    missing_subtitles_calculated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                                           server_default=text('false'))
    monitored = mapped_column(Text)
    path = mapped_column(Text, nullable=False)
    resolution = mapped_column(Text)
    sceneName = mapped_column(Text)
    season = mapped_column(Integer, nullable=False)
    sonarrEpisodeId = mapped_column(Integer, primary_key=True)
    sonarrSeriesId = mapped_column(Integer, ForeignKey('table_shows.sonarrSeriesId', ondelete='CASCADE'))
    title = mapped_column(Text, nullable=False)
    tvdbId = mapped_column(Integer)
    updated_at_timestamp = mapped_column(DateTime)
    video_codec = mapped_column(Text)

    def to_dict(self):
        return {column.name: getattr(self, column.name) for column in self.__table__.columns}


class TableEpisodesSubtitles(Base):
    __tablename__ = 'table_episodes_subtitles'

    id = mapped_column(Integer, primary_key=True)
    language = mapped_column(Text, nullable=False)
    hi = mapped_column(Boolean, nullable=False)
    forced = mapped_column(Boolean, nullable=False)
    path = mapped_column(Text, nullable=True)
    size = mapped_column(BigInteger, nullable=True)
    embedded_track_id = mapped_column(Integer, nullable=True)
    sonarrEpisodeId = mapped_column(Integer, ForeignKey('table_episodes.sonarrEpisodeId', ondelete='CASCADE'),
                                    nullable=False)
    sonarrSeriesId = mapped_column(Integer, ForeignKey('table_shows.sonarrSeriesId', ondelete='CASCADE'),
                                   nullable=False)

    __table_args__ = (
        UniqueConstraint('path', 'sonarrSeriesId', 'sonarrEpisodeId', 'language', 'forced', 'hi',
                         name='uc_external_episodes_subtitles'),
        UniqueConstraint('embedded_track_id', 'sonarrSeriesId', 'sonarrEpisodeId', 'language', 'forced', 'hi',
                         name='uc_embedded_episodes_subtitles'),
    )


class TableHistory(Base):
    __tablename__ = 'table_history'

    id = mapped_column(Integer, primary_key=True)
    action = mapped_column(Integer, nullable=False)
    description = mapped_column(Text, nullable=False)
    language = mapped_column(Text)
    provider = mapped_column(Text)
    score = mapped_column(Integer)
    score_out_of = mapped_column(Integer, nullable=True)
    sonarrEpisodeId = mapped_column(Integer, ForeignKey('table_episodes.sonarrEpisodeId', ondelete='CASCADE'))
    sonarrSeriesId = mapped_column(Integer, ForeignKey('table_shows.sonarrSeriesId', ondelete='CASCADE'))
    subs_id = mapped_column(Text)
    subtitles_path = mapped_column(Text)
    timestamp = mapped_column(DateTime, nullable=False, default=datetime.now)
    video_path = mapped_column(Text)
    matched = mapped_column(Text)
    not_matched = mapped_column(Text)
    upgradedFromId = mapped_column(Integer, ForeignKey('table_history.id'))
    # Workflow that produced the subtitle, and a snapshot of the successful attempt id and source. Null for rows
    # written before workflows existed and for actions that ran no workflow.
    workflowId = mapped_column(Integer, nullable=True)
    workflowAttempt = mapped_column(Text, nullable=True)


class TableHistoryMovie(Base):
    __tablename__ = 'table_history_movie'

    id = mapped_column(Integer, primary_key=True)
    action = mapped_column(Integer, nullable=False)
    description = mapped_column(Text, nullable=False)
    language = mapped_column(Text)
    provider = mapped_column(Text)
    radarrId = mapped_column(Integer, ForeignKey('table_movies.radarrId', ondelete='CASCADE'))
    score = mapped_column(Integer)
    score_out_of = mapped_column(Integer, nullable=True)
    subs_id = mapped_column(Text)
    subtitles_path = mapped_column(Text)
    timestamp = mapped_column(DateTime, nullable=False, default=datetime.now)
    video_path = mapped_column(Text)
    matched = mapped_column(Text)
    not_matched = mapped_column(Text)
    upgradedFromId = mapped_column(Integer, ForeignKey('table_history_movie.id'))
    # Workflow that produced the subtitle, and a snapshot of the successful attempt id and source. Null for rows
    # written before workflows existed and for actions that ran no workflow.
    workflowId = mapped_column(Integer, nullable=True)
    workflowAttempt = mapped_column(Text, nullable=True)


class TableLanguagesProfiles(Base):
    __tablename__ = 'table_languages_profiles'

    profileId = mapped_column(Integer, primary_key=True)
    cutoff = mapped_column(Integer)
    originalFormat = mapped_column(Integer)
    items = mapped_column(Text, nullable=False)
    name = mapped_column(Text, nullable=False)
    mustContain = mapped_column(Text)
    mustNotContain = mapped_column(Text)
    tag = mapped_column(Text)
    profileType = mapped_column(Text, nullable=False, default=PROFILE_TYPE_ENHANCED,
                                server_default=text(f"'{PROFILE_TYPE_BASIC}'"))


class TableMovies(Base):
    __tablename__ = 'table_movies'

    alternativeTitles = mapped_column(Text)
    audio_codec = mapped_column(Text)
    audio_language = mapped_column(Text)
    created_at_timestamp = mapped_column(DateTime)
    fanart = mapped_column(Text)
    ffprobe_cache = mapped_column(LargeBinary)
    video_hashes = mapped_column(JSON)
    file_size = mapped_column(BigInteger)
    format = mapped_column(Text)
    imdbId = mapped_column(Text)
    missing_subtitles_calculated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                                           server_default=text('false'))
    monitored = mapped_column(Text)
    movie_file_id = mapped_column(Integer)
    originalLanguage = mapped_column(Text)
    overview = mapped_column(Text)
    path = mapped_column(Text, nullable=False, unique=True)
    poster = mapped_column(Text)
    profileId = mapped_column(Integer, ForeignKey('table_languages_profiles.profileId', ondelete='SET NULL'))
    radarrId = mapped_column(Integer, primary_key=True)
    resolution = mapped_column(Text)
    sceneName = mapped_column(Text)
    sortTitle = mapped_column(Text)
    tags = mapped_column(Text)
    title = mapped_column(Text, nullable=False)
    tmdbId = mapped_column(Text, nullable=False, unique=True)
    updated_at_timestamp = mapped_column(DateTime)
    video_codec = mapped_column(Text)
    # Subtitle workflow. 65535 is the built-in default, which has no row, so there is no foreign key. The database
    # fills it in, so inserts that leave it out keep working.
    workflowId = mapped_column(Integer, nullable=False, server_default=str(_DEFAULT_WORKFLOW_ID))
    year = mapped_column(Text)

    __table_args__ = (
        Index('ix_movies_workflow_id', 'workflowId'),
    )

    def to_dict(self):
        return {column.name: getattr(self, column.name) for column in self.__table__.columns}


class TableMissingSubtitles(Base):
    __tablename__ = 'table_missing_subtitles'

    # This table intentionally stays polymorphic across movies and episodes.
    # The branch relies on media_type/media_id cleanup helpers instead of FK-enforced
    # cascades so the same normalized shape can serve both media kinds.
    # Sports events use media_type 'sports' and the table_sports_events row id,
    # because the Sportarr event id is shared by all parts of an event.
    id = mapped_column(Integer, primary_key=True)
    media_type = mapped_column(Text, nullable=False)
    media_id = mapped_column(Integer, nullable=False)
    language = mapped_column(Text, nullable=False)
    # Unix timestamp of when this language became missing, used by the "only after missing N days" condition.
    missingSince = mapped_column(Float, nullable=True)

    __table_args__ = (
        UniqueConstraint('media_type', 'media_id', 'language', name='uc_missing_subtitles_language'),
        Index('ix_missing_subtitles_media', 'media_type', 'media_id'),
    )


class TableFailedSubtitleAttempts(Base):
    __tablename__ = 'table_failed_subtitle_attempts'

    # Same polymorphic shape as TableMissingSubtitles: the cleanup path is explicit
    # in application code rather than split across two separate FK graphs.
    id = mapped_column(Integer, primary_key=True)
    media_type = mapped_column(Text, nullable=False)
    media_id = mapped_column(Integer, nullable=False)
    language = mapped_column(Text, nullable=False)
    initial_attempt_at = mapped_column(Float, nullable=False)
    latest_attempt_at = mapped_column(Float, nullable=False)

    __table_args__ = (
        UniqueConstraint('media_type', 'media_id', 'language', name='uc_failed_subtitle_attempts_language'),
        Index('ix_failed_subtitle_attempts_media', 'media_type', 'media_id'),
    )


class TableMoviesSubtitles(Base):
    __tablename__ = 'table_movies_subtitles'

    id = mapped_column(Integer, primary_key=True)
    language = mapped_column(Text, nullable=False)
    hi = mapped_column(Boolean, nullable=False)
    forced = mapped_column(Boolean, nullable=False)
    path = mapped_column(Text, nullable=True)
    size = mapped_column(BigInteger, nullable=True)
    embedded_track_id = mapped_column(Integer, nullable=True)
    radarrId = mapped_column(Integer, ForeignKey('table_movies.radarrId', ondelete='CASCADE'), nullable=False)

    __table_args__ = (
        UniqueConstraint('path', 'radarrId', 'language', 'forced', 'hi', name='uc_external_movies_subtitles'),
        UniqueConstraint('embedded_track_id', 'radarrId', 'language', 'forced', 'hi',
                         name='uc_embedded_movies_subtitles'),
    )


class TableMoviesRootfolder(Base):
    __tablename__ = 'table_movies_rootfolder'

    accessible = mapped_column(Integer)
    error = mapped_column(Text)
    id = mapped_column(Integer, primary_key=True)
    path = mapped_column(Text)


class TableSettingsLanguages(Base):
    __tablename__ = 'table_settings_languages'

    code3 = mapped_column(Text, primary_key=True)
    code2 = mapped_column(Text)
    code3b = mapped_column(Text)
    enabled = mapped_column(Integer)
    name = mapped_column(Text, nullable=False)


class TableSettingsNotifier(Base):
    __tablename__ = 'table_settings_notifier'

    name = mapped_column(Text, primary_key=True)
    enabled = mapped_column(Integer)
    url = mapped_column(Text)


class TableShows(Base):
    __tablename__ = 'table_shows'

    tvdbId = mapped_column(Integer)
    alternativeTitles = mapped_column(Text)
    audio_language = mapped_column(Text)
    created_at_timestamp = mapped_column(DateTime)
    ended = mapped_column(Text)
    fanart = mapped_column(Text)
    imdbId = mapped_column(Text)
    lastAired = mapped_column(Text)
    monitored = mapped_column(Text)
    originalLanguage = mapped_column(Text)
    overview = mapped_column(Text)
    path = mapped_column(Text, nullable=False, unique=True)
    poster = mapped_column(Text)
    profileId = mapped_column(Integer, ForeignKey('table_languages_profiles.profileId', ondelete='SET NULL'))
    seriesType = mapped_column(Text)
    sonarrSeriesId = mapped_column(Integer, primary_key=True)
    sortTitle = mapped_column(Text)
    tags = mapped_column(Text)
    title = mapped_column(Text, nullable=False)
    tmdbId = mapped_column(Integer)
    updated_at_timestamp = mapped_column(DateTime)
    # Subtitle workflow. 65535 is the built-in default, which has no row, so there is no foreign key. The database
    # fills it in, so inserts that leave it out keep working.
    workflowId = mapped_column(Integer, nullable=False, server_default=str(_DEFAULT_WORKFLOW_ID))
    year = mapped_column(Text)

    __table_args__ = (
        Index('ix_shows_workflow_id', 'workflowId'),
    )

    def to_dict(self):
        return {column.name: getattr(self, column.name) for column in self.__table__.columns}


class TableShowsRootfolder(Base):
    __tablename__ = 'table_shows_rootfolder'

    accessible = mapped_column(Integer)
    error = mapped_column(Text)
    id = mapped_column(Integer, primary_key=True)
    path = mapped_column(Text)


class TableWorkflows(Base):
    # Custom subtitle workflows. The built-in default (65535) is generated from the settings and never stored.
    # AUTOINCREMENT keeps SQLite from reusing the id of a deleted workflow; a PostgreSQL sequence never does.
    __tablename__ = 'table_workflows'

    workflowId = mapped_column(Integer, primary_key=True)
    name = mapped_column(Text, nullable=False)
    # Null when the workflow has no tag. Several nulls never conflict with the unique constraint.
    tag = mapped_column(Text, nullable=True)
    # The workflow as JSON text, parsed and validated by subtitles.workflows.schema.
    definition = mapped_column(Text, nullable=False)
    created_at_timestamp = mapped_column(DateTime)
    updated_at_timestamp = mapped_column(DateTime)

    __table_args__ = (
        UniqueConstraint('name', name='uc_workflows_name'),
        UniqueConstraint('tag', name='uc_workflows_tag'),
        {'sqlite_autoincrement': True},
    )


class TableSportsLeagues(Base):
    # A league is the sports equivalent of a show. It groups events the way a
    # show groups episodes.
    __tablename__ = 'table_sports_leagues'

    audio_language = mapped_column(Text)
    created_at_timestamp = mapped_column(DateTime)
    # Sportarr id that survives a remove and re-add, unlike sportarrLeagueId.
    # Match on this to keep subtitle history across that.
    externalId = mapped_column(Text)
    fanart = mapped_column(Text)
    monitored = mapped_column(Text)
    overview = mapped_column(Text)
    path = mapped_column(Text, nullable=False, unique=True)
    poster = mapped_column(Text)
    profileId = mapped_column(Integer, ForeignKey('table_languages_profiles.profileId', ondelete='SET NULL'))
    sortTitle = mapped_column(Text)
    # Soccer, Fighting, Motorsport. The closest thing sports has to seriesType.
    sport = mapped_column(Text)
    sportarrLeagueId = mapped_column(Integer, primary_key=True)
    tags = mapped_column(Text)
    title = mapped_column(Text, nullable=False)
    updated_at_timestamp = mapped_column(DateTime)
    # Subtitle workflow. 65535 is the built-in default, which has no row, so there is no foreign key. The database
    # fills it in, so inserts that leave it out keep working.
    workflowId = mapped_column(Integer, nullable=False, server_default=str(_DEFAULT_WORKFLOW_ID))

    __table_args__ = (
        Index('ix_sports_leagues_workflow_id', 'workflowId'),
    )

    def to_dict(self):
        return {column.name: getattr(self, column.name) for column in self.__table__.columns}


class TableSportsEvents(Base):
    # One row per playable file, not per event. A fight card ships prelims and
    # a main card separately, and each needs its own subtitles. An event with
    # one file is simply an event with one part.
    __tablename__ = 'table_sports_events'

    audio_codec = mapped_column(Text)
    audio_language = mapped_column(Text)
    broadcastDate = mapped_column(Text)
    created_at_timestamp = mapped_column(DateTime)
    episode = mapped_column(Integer, nullable=False)
    externalId = mapped_column(Text)
    ffprobe_cache = mapped_column(LargeBinary)
    video_hashes = mapped_column(JSON)
    # Sportarr's id for the file itself. It changes when a file is replaced, so
    # a change here means the media changed even when the path did not.
    file_id = mapped_column(Integer)
    file_size = mapped_column(BigInteger)
    format = mapped_column(Text)
    missing_subtitles_calculated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False,
                                                           server_default=text('false'))
    # When Sportarr marked the file missing, for example while a share is down.
    # Null while the file is on disk. The row keeps its subtitles and history
    # until the file comes back or Sportarr removes it.
    missingSince = mapped_column(Text)
    monitored = mapped_column(Text)
    id = mapped_column(Integer, primary_key=True)
    # Prelims, Main Card, Qualifying. Null when the event has a single file.
    partName = mapped_column(Text)
    # Orders the parts, and identifies the row with the event. 0 when the event
    # has a single file.
    partNumber = mapped_column(Integer, nullable=False, default=0)
    path = mapped_column(Text, nullable=False)
    resolution = mapped_column(Text)
    # Release name, and only when a real grab produced the file. Sportarr
    # renames files, so the name on disk never matches a release.
    sceneName = mapped_column(Text)
    season = mapped_column(Integer, nullable=False)
    sportarrEventId = mapped_column(Integer, nullable=False)
    sportarrLeagueId = mapped_column(Integer, ForeignKey('table_sports_leagues.sportarrLeagueId',
                                                        ondelete='CASCADE'))
    title = mapped_column(Text, nullable=False)
    updated_at_timestamp = mapped_column(DateTime)
    video_codec = mapped_column(Text)

    # The event and its part identify a row, not the Sportarr event id alone.
    # A card ships prelims and a main card under ONE event id, so that id
    # cannot be the key. The file id cannot either, because Sportarr issues a
    # new one when a quality upgrade replaces the file, and the row would be
    # deleted and rebuilt on every upgrade, losing its subtitle history.
    #
    # The season and the episode stay out of the key on purpose. Sportarr
    # renumbers events often. A renumbered event keeps its key, so the sync
    # updates the row in place and the subtitles and the history survive.
    #
    # One weakness is known. The part number is positional inside a segment
    # set, and the set follows the event type. Prelims is part 1 on a fight
    # night and part 2 on a full card. An event that changes type moves its
    # files to new keys, and each file is rebuilt as a new row. Keying on the
    # external id and the part name avoids this, because the name holds where
    # the number moves. That costs a migration, and only a multi-part combat
    # sports event can hit it, so it waits until an install reports it.
    __table_args__ = (
        UniqueConstraint('sportarrEventId', 'partNumber', name='uc_sports_event_part'),
        # Indexes live on the model, not only in the migration. init_db()
        # runs create_all() before migrate_db(), so a missing table is
        # always built from this definition and the migration's guarded
        # create is skipped.
        Index('ix_sports_events_sportarr_league_id', 'sportarrLeagueId'),
        Index('ix_sports_events_path', 'path'),
    )

    def to_dict(self):
        return {column.name: getattr(self, column.name) for column in self.__table__.columns}


class TableSportsEventsSubtitles(Base):
    __tablename__ = 'table_sports_events_subtitles'

    id = mapped_column(Integer, primary_key=True)
    language = mapped_column(Text, nullable=False)
    hi = mapped_column(Boolean, nullable=False)
    forced = mapped_column(Boolean, nullable=False)
    path = mapped_column(Text, nullable=True)
    size = mapped_column(BigInteger, nullable=True)
    embedded_track_id = mapped_column(Integer, nullable=True)
    # Points at the event row, which is one part, not at the Sportarr event id.
    sportsEventId = mapped_column(Integer, ForeignKey('table_sports_events.id', ondelete='CASCADE'),
                                  nullable=False)
    sportarrLeagueId = mapped_column(Integer, ForeignKey('table_sports_leagues.sportarrLeagueId', ondelete='CASCADE'),
                                     nullable=False)

    __table_args__ = (
        UniqueConstraint('path', 'sportarrLeagueId', 'sportsEventId', 'language', 'forced', 'hi',
                         name='uc_external_sports_events_subtitles'),
        UniqueConstraint('embedded_track_id', 'sportarrLeagueId', 'sportsEventId', 'language', 'forced', 'hi',
                         name='uc_embedded_sports_events_subtitles'),
        # Same index set as table_episodes_subtitles and
        # table_movies_subtitles got in revision 537e9b4d10e3, defined on
        # the model as well so create_all() builds them on fresh installs.
        Index('ix_sports_events_subtitles_sports_event_id', 'sportsEventId'),
        Index('ix_sports_events_subtitles_sportarr_league_id', 'sportarrLeagueId'),
        Index('ix_sports_events_subtitles_path', 'path'),
        Index('ix_sports_events_subtitles_embedded_track_id', 'embedded_track_id'),
        Index('ix_sports_events_subtitles_language_hi_forced', 'language', 'hi', 'forced'),
        Index('ix_sports_events_subtitles_event_path_track', 'sportsEventId', 'path', 'embedded_track_id'),
    )


class TableBlacklistSports(Base):
    __tablename__ = 'table_blacklist_sports'

    id = mapped_column(Integer, primary_key=True)
    language = mapped_column(Text)
    provider = mapped_column(Text)
    # Points at the event row, which is one part, not at the Sportarr event id.
    sports_event_id = mapped_column(Integer, ForeignKey('table_sports_events.id', ondelete='CASCADE'))
    sportarr_league_id = mapped_column(Integer, ForeignKey('table_sports_leagues.sportarrLeagueId',
                                                           ondelete='CASCADE'))
    subs_id = mapped_column(Text)
    timestamp = mapped_column(DateTime, default=datetime.now)


class TableHistorySports(Base):
    __tablename__ = 'table_history_sports'

    id = mapped_column(Integer, primary_key=True)
    action = mapped_column(Integer, nullable=False)
    description = mapped_column(Text, nullable=False)
    language = mapped_column(Text)
    provider = mapped_column(Text)
    score = mapped_column(Integer)
    score_out_of = mapped_column(Integer, nullable=True)
    # Points at the event row, which is one part, not at the Sportarr event id.
    sportsEventId = mapped_column(Integer, ForeignKey('table_sports_events.id', ondelete='CASCADE'))
    sportarrLeagueId = mapped_column(Integer, ForeignKey('table_sports_leagues.sportarrLeagueId', ondelete='CASCADE'))
    subs_id = mapped_column(Text)
    subtitles_path = mapped_column(Text)
    timestamp = mapped_column(DateTime, nullable=False, default=datetime.now)
    video_path = mapped_column(Text)
    matched = mapped_column(Text)
    not_matched = mapped_column(Text)
    upgradedFromId = mapped_column(Integer, ForeignKey('table_history_sports.id'))
    # Workflow that produced the subtitle, and a snapshot of the successful attempt id and source. Null for rows
    # written before workflows existed and for actions that ran no workflow.
    workflowId = mapped_column(Integer, nullable=True)
    workflowAttempt = mapped_column(Text, nullable=True)


class TableSportsLeaguesRootfolder(Base):
    __tablename__ = 'table_sports_leagues_rootfolder'

    accessible = mapped_column(Integer)
    error = mapped_column(Text)
    id = mapped_column(Integer, primary_key=True)
    path = mapped_column(Text)


def init_db():
    database.begin()

    # Create tables if they don't exist.
    metadata.create_all(engine)

    try:
        database_engine = database.bind.engine.dialect.name.capitalize()
    except Exception:
        logger.exception("Failed to determine database engine type")
        database_engine = ""

    try:
        database_version = ".".join([str(x) for x in database.bind.engine.dialect.server_version_info or tuple()])
    except Exception:
        logger.exception("Failed to determine database engine version")
        database_version = ""

    os.environ["BAZARR_DB_ENGINE_VERSION"] = f"{database_engine} {database_version}"
    os.environ["BAZARR_DB_MIGRATION_VERSION"] = (MigrationContext.configure(engine.connect()).get_current_revision() or
                                                 "unknown")


def create_db_revision(app):
    logging.info("Creating a new database revision for future migration")
    app.config["SQLALCHEMY_DATABASE_URI"] = url
    db = SQLAlchemy(app, metadata=metadata)
    with app.app_context():
        flask_migrate.Migrate(app, db, render_as_batch=True)
        flask_migrate.migrate(directory=migrations_directory)
        db.engine.dispose()


def migrate_db(app: Flask) -> None:
    logging.debug("Upgrading database schema")
    app.config["SQLALCHEMY_DATABASE_URI"] = url
    db = SQLAlchemy(app, metadata=metadata)

    insp = inspect(engine)
    alembic_temp_tables_list = [x for x in insp.get_table_names() if x.startswith('_alembic_tmp_')]
    for table in alembic_temp_tables_list:
        database.execute(text(f"DROP TABLE IF EXISTS {table}"))

    with app.app_context():
        flask_migrate.Migrate(app, db, render_as_batch=True)
        flask_migrate.upgrade(directory=migrations_directory)
        db.engine.dispose()

    # add the system table single row if it's not existing
    if not database.execute(
            select(System)) \
            .first():
        database.execute(
            insert(System)
            .values(configured='0', updated='0'))


def get_exclusion_clause(exclusion_type):
    where_clause = []
    if exclusion_type == 'series':
        tagsList = settings.sonarr.excluded_tags
        for tag in tagsList:
            where_clause.append(~(TableShows.tags.contains(f"\'{tag}\'")))
    elif exclusion_type == 'sports':
        tagsList = settings.sportarr.excluded_tags
        for tag in tagsList:
            tag_label = repr(tag)
            position = func.strpos(TableSportsLeagues.tags, tag_label) if postgresql else func.instr(
                TableSportsLeagues.tags, tag_label)
            where_clause.append(position == 0)
    else:
        tagsList = settings.radarr.excluded_tags
        for tag in tagsList:
            where_clause.append(~(TableMovies.tags.contains(f"\'{tag}\'")))

    if exclusion_type == 'series':
        monitoredOnly = settings.sonarr.only_monitored
        if monitoredOnly:
            where_clause.append((TableEpisodes.monitored == 'True'))  # noqa E712
            where_clause.append((TableShows.monitored == 'True'))  # noqa E712
    elif exclusion_type == 'sports':
        monitoredOnly = settings.sportarr.only_monitored
        if monitoredOnly:
            where_clause.append((TableSportsEvents.monitored == 'True'))  # noqa E712
            where_clause.append((TableSportsLeagues.monitored == 'True'))  # noqa E712
    else:
        monitoredOnly = settings.radarr.only_monitored
        if monitoredOnly:
            where_clause.append((TableMovies.monitored == 'True'))  # noqa E712

    if exclusion_type == 'series':
        typesList = settings.sonarr.excluded_series_types
        for item in typesList:
            where_clause.append((TableShows.seriesType != item))

        exclude_season_zero = settings.sonarr.exclude_season_zero
        if exclude_season_zero:
            where_clause.append((TableEpisodes.season != 0))
    elif exclusion_type == 'sports':
        # Sport is the closest a league has to a series type.
        for item in settings.sportarr.excluded_sports:
            where_clause.append((TableSportsLeagues.sport != item))
        # A part whose file is missing waits until the file comes back.
        where_clause.append(TableSportsEvents.missingSince.is_(None))

    return where_clause


def parse_profile_items(raw_items: str) -> tuple[list, list]:
    """
    Return (items, groups) for a languages profile row.

    Profiles store {"groups": [...]}. items is the flat list of every item across all groups, so consumers that
    only need the wanted languages keep working, and groups keeps the structure.

    :param raw_items: The items column of the profile row, as JSON text.
    :return: The flat item list and the group list. Both are empty when the stored value has no groups.
    """
    data = json.loads(raw_items)
    groups = (data.get('groups') or []) if isinstance(data, dict) else []
    items = [item for group in groups for item in (group.get('items') or [])]
    return items, groups


@region.cache_on_arguments()
def update_profile_id_list():
    profiles = []
    for x in database.execute(
            select(TableLanguagesProfiles.profileId,
                   TableLanguagesProfiles.name,
                   TableLanguagesProfiles.cutoff,
                   TableLanguagesProfiles.items,
                   TableLanguagesProfiles.mustContain,
                   TableLanguagesProfiles.mustNotContain,
                   TableLanguagesProfiles.originalFormat,
                   TableLanguagesProfiles.tag,
                   TableLanguagesProfiles.profileType)).all():
        items, groups = parse_profile_items(x.items)
        profile = {
            'profileId': x.profileId,
            'name': x.name,
            'cutoff': x.cutoff,
            'profileType': x.profileType,
            'items': items,
            'mustContain': ast.literal_eval(x.mustContain) if x.mustContain else [],
            'mustNotContain': ast.literal_eval(x.mustNotContain) if x.mustNotContain else [],
            'originalFormat': x.originalFormat,
            'tag': x.tag,
        }
        profile['groups'] = groups
        profiles.append(profile)
    return profiles


def get_profiles_list(profile_id=None):
    profile_id_list = update_profile_id_list()

    if profile_id and profile_id != 'null':
        for profile in profile_id_list:
            if profile['profileId'] == profile_id:
                return profile
    else:
        return profile_id_list


def get_desired_languages(profile_id):
    for profile in update_profile_id_list():
        if profile['profileId'] == profile_id:
            return [x['language'] for x in profile['items']]


def get_profile_id_name(profile_id):
    for profile in update_profile_id_list():
        if profile['profileId'] == profile_id:
            return profile['name']


def get_profile_cutoff(profile_id):
    try:
        profile_id = int(profile_id)
    except (TypeError, ValueError):
        return None

    for profile in update_profile_id_list():
        if profile.get('profileId') != profile_id:
            continue
        cutoff = profile.get('cutoff')
        items = profile.get('items')
        if not cutoff or not isinstance(items, list):
            return None
        items = [item for item in items if isinstance(item, dict)]
        if cutoff == 65535:
            return items or None
        # The cutoff is a group id, so the cutoff items are all items of that group.
        group = next((group for group in profile['groups'] if group.get('id') == cutoff), None)
        group_items = [item for item in ((group or {}).get('items') or []) if isinstance(item, dict)]
        return group_items or None
    return None


def get_audio_profile_languages(audio_languages_list_str):
    from languages.get_languages import alpha2_from_language, alpha3_from_language, language_from_alpha2
    audio_languages = []

    und_default_language = language_from_alpha2(settings.general.default_und_audio_lang)

    for language in parse_text_list_or_default(audio_languages_list_str or '[]', default=[]):
        if language:
            audio_languages.append(
                {"name": language,
                 "code2": alpha2_from_language(language) or None,
                 "code3": alpha3_from_language(language) or None}
            )
        else:
            if und_default_language:
                logging.debug(f"Undefined language audio track treated as {und_default_language}")
                audio_languages.append(
                    {"name": und_default_language,
                     "code2": alpha2_from_language(und_default_language) or None,
                     "code3": alpha3_from_language(und_default_language) or None}
                )

    return audio_languages


def get_profile_id(series_id=None, episode_id=None, movie_id=None, league_id=None, sports_event_id=None):
    if series_id:
        data = database.execute(
            select(TableShows.profileId)
            .where(TableShows.sonarrSeriesId == series_id))\
            .first()
        if data:
            return data.profileId
    elif episode_id:
        data = database.execute(
            select(TableShows.profileId)
            .select_from(TableShows)
            .join(TableEpisodes)
            .where(TableEpisodes.sonarrEpisodeId == episode_id)) \
            .first()
        if data:
            return data.profileId

    elif league_id:
        data = database.execute(
            select(TableSportsLeagues.profileId)
            .where(TableSportsLeagues.sportarrLeagueId == league_id))\
            .first()
        if data:
            return data.profileId

    elif sports_event_id:
        data = database.execute(
            select(TableSportsLeagues.profileId)
            .select_from(TableSportsLeagues)
            .join(TableSportsEvents)
            .where(TableSportsEvents.id == sports_event_id))\
            .first()
        if data:
            return data.profileId

    elif movie_id:
        data = database.execute(
            select(TableMovies.profileId)
            .where(TableMovies.radarrId == movie_id))\
            .first()
        if data:
            return data.profileId

    return None


def convert_list_to_clause(arr: list):
    if isinstance(arr, list):
        return f"({','.join(str(x) for x in arr)})"
    else:
        return ""


def fix_code3_languages_in_languages_profiles():
    """
    Fix inconsistencies in language codes within language profiles by converting ISO 639-3 codes
    to ISO 639-1 codes and updates the database accordingly.

    Summary:
    This function processes all language profiles in the database to check if any language codes
    use the 3-letter ISO 639-3 format. If such codes are found, they are converted to the 2-letter
    ISO 639-1 format. An update to the database is made whenever a modification occurs. Additionally,
    missing subtitle indices for movies or series are updated if required based on global settings.

    Raises:
        No exceptions are explicitly raised by this function, but underlying dependencies
        may raise their own exceptions (e.g., database operations, missing modules).

    Args:
        No arguments required.

    Returns:
        None
    """
    from languages.get_languages import alpha2_from_alpha3
    from subtitles.indexer.movies import list_missing_subtitles_movies
    from subtitles.indexer.series import list_missing_subtitles
    from subtitles.indexer.sports import list_missing_subtitles_sports

    update_missing_subtitles_required = False
    languages_profiles = database.execute(
        select(TableLanguagesProfiles.profileId, TableLanguagesProfiles.items, TableLanguagesProfiles.name)
        .where(TableLanguagesProfiles.profileType == PROFILE_TYPE_BASIC)).all()
    for languages_profile in languages_profiles:
        update_database_required = False
        languages_profile_items = json.loads(languages_profile.items)
        for item in languages_profile_items:
            if len(item['language']) == 3:
                code2 = alpha2_from_alpha3(item['language'])
                if code2 is not None:
                    item['language'] = code2
                    update_database_required = True
                else:
                    logger.warning(f"Invalid language code: {item['language']} in languages profile "
                                   f"{languages_profile.name}.  You should recreate this profile.")

        if update_database_required:
            database.execute(
                update(TableLanguagesProfiles)
                .values({"items": json.dumps(languages_profile_items)})
                .where(TableLanguagesProfiles.profileId == languages_profile.profileId)
            )
            update_missing_subtitles_required = True

    if update_missing_subtitles_required:
        if settings.general.use_sonarr:
            list_missing_subtitles()
        if settings.general.use_radarr:
            list_missing_subtitles_movies()
        if settings.general.use_sportarr:
            list_missing_subtitles_sports()


def convert_basic_languages_profiles_to_enhanced() -> None:
    """
    Convert every basic languages profile to the enhanced format.

    Each profile is converted with convert_basic_profile(), so the subtitles it asks for stay the same. The profile id,
    name, tag and matching rules are kept, so Sonarr and Radarr assignments still work. Profiles that are already
    enhanced are skipped, so running this on every startup does nothing once no basic profile is left. Items that
    cannot be read are replaced by an empty enhanced profile and a warning is logged.

    :return: None
    """
    profiles = database.execute(
        select(TableLanguagesProfiles.profileId, TableLanguagesProfiles.name, TableLanguagesProfiles.items,
               TableLanguagesProfiles.cutoff)
        .where(TableLanguagesProfiles.profileType == PROFILE_TYPE_BASIC)).all()

    converted = 0
    for profile in profiles:
        try:
            items = json.loads(profile.items)
        except (TypeError, ValueError) as error:
            logger.warning(f"Languages profile {profile.name} has unreadable items and is converted to an empty "
                           f"enhanced profile: {error}")
            items = []
        items_object, cutoff = convert_basic_profile(items if isinstance(items, list) else [], profile.cutoff)

        database.execute(
            update(TableLanguagesProfiles)
            .values(items=json.dumps(items_object), cutoff=cutoff, profileType=PROFILE_TYPE_ENHANCED)
            .where(TableLanguagesProfiles.profileId == profile.profileId)
            .where(TableLanguagesProfiles.profileType == PROFILE_TYPE_BASIC)
        )
        converted += 1

    if converted:
        update_profile_id_list.invalidate()
        logger.info(f"Converted {converted} languages profile(s) to the enhanced format")


def is_indexed_subtitle_path(*subtitles_paths) -> bool:
    """
    Return True only if one of the paths exactly matches a subtitles file Bazarr has indexed for an episode or a
    movie. Callers pass the paths in the form stored in the database (after path mapping reversal), since that is
    what the indexer writes. Used to keep API endpoints from reading or modifying arbitrary files on disk.
    """
    for subtitles_path in subtitles_paths:
        if not subtitles_path:
            continue
        for table in (TableEpisodesSubtitles, TableMoviesSubtitles):
            if database.execute(select(func.count()).select_from(table).where(table.path == subtitles_path)).scalar():
                return True
    return False


def get_sports_subtitles(sports_event_id: int) -> List[dict]:
    """
    Retrieves the subtitles indexed for one sports event row.

    A row is one playable file, so a card's prelims and main card each have
    their own subtitles rather than sharing a set.

    :param sports_event_id: The table_sports_events row id.
    :type sports_event_id: int
    :return: A list of dictionaries with the same shape get_subtitles returns.
    :rtype: List[dict]
    """
    from languages.get_languages import alpha3_from_alpha2, language_from_alpha2

    subtitles = []
    events_subtitles = database.execute(
        select(TableSportsEventsSubtitles.path,
               TableSportsEventsSubtitles.language,
               TableSportsEventsSubtitles.forced,
               TableSportsEventsSubtitles.hi,
               TableSportsEventsSubtitles.size,
               TableSportsEventsSubtitles.embedded_track_id,
               TableSportsEventsSubtitles.id)
        .where(TableSportsEventsSubtitles.sportsEventId == sports_event_id)
    ).all()

    for event_subtitles in events_subtitles:
        subtitles.append(
            {"path": path_mappings.path_replace_sports(event_subtitles.path),
             "name": language_from_alpha2(event_subtitles.language),
             "code2": event_subtitles.language,
             "code3": alpha3_from_alpha2(event_subtitles.language),
             "forced": event_subtitles.forced,
             "hi": event_subtitles.hi,
             "file_size": event_subtitles.size,
             "embedded_track_id": event_subtitles.embedded_track_id,
             "id": event_subtitles.id}
        )

    return subtitles


def get_subtitles(sonarr_episode_id: int = None, radarr_id: int = None) -> List[dict]:
    """
    Retrieves a list of subtitles based on the provided episode or movie identifiers.

    If `sonarr_episode_id` is provided, subtitles for the given episode are returned. If only
    `radarr_id` is provided, subtitles for the given movie are returned. The information includes
    details such as file path, language, forced subtitles flag, hearing impaired flag, and file size.

    :param sonarr_episode_id: The Sonarr episode identifier, used specifically for episode subtitles.
    :type sonarr_episode_id: int, optional
    :param radarr_id: The Radarr identifier, used specifically for movie subtitles.
    :type radarr_id: int, optional
    :return: A list of dictionaries, each containing information about a subtitle file, including its
             path, language metadata (name, alpha-2 code, and alpha-3 code), forced subtitles flag,
             hearing impaired flag, and file size.
    :rtype: List[dict]
    """
    subtitles = []
    if sonarr_episode_id:
        episodes_subtitles = database.execute(
            select(TableEpisodesSubtitles.path,
                   TableEpisodesSubtitles.language,
                   TableEpisodesSubtitles.forced,
                   TableEpisodesSubtitles.hi,
                   TableEpisodesSubtitles.size,
                   TableEpisodesSubtitles.embedded_track_id,
                   TableEpisodesSubtitles.id)
            .where(TableEpisodesSubtitles.sonarrEpisodeId == sonarr_episode_id)
        ).all()

        for episode_subtitles in episodes_subtitles:
            subtitles.append(_subtitle_payload(episode_subtitles, path_mappings.path_replace))
    elif radarr_id:
        movies_subtitles = database.execute(
            select(TableMoviesSubtitles.path,
                   TableMoviesSubtitles.language,
                   TableMoviesSubtitles.forced,
                   TableMoviesSubtitles.hi,
                   TableMoviesSubtitles.size,
                   TableMoviesSubtitles.embedded_track_id,
                   TableMoviesSubtitles.id)
            .where(TableMoviesSubtitles.radarrId == radarr_id)
        ).all()

        for movie_subtitles in movies_subtitles:
            subtitles.append(_subtitle_payload(movie_subtitles, path_mappings.path_replace_movie))

    return _sort_subtitles(subtitles)


def _subtitle_payload(subtitle, replace_path):
    from languages.get_languages import alpha3_from_alpha2, language_from_alpha2

    return {"id": subtitle.id,
            "path": replace_path(subtitle.path),
            "name": language_from_alpha2(subtitle.language),
            "code2": subtitle.language,
            "code3": alpha3_from_alpha2(subtitle.language),
            "forced": subtitle.forced,
            "hi": subtitle.hi,
            "file_size": subtitle.size,
            "embedded_track_id": subtitle.embedded_track_id}


def _sort_subtitles(subtitles):
    return sorted(subtitles, key=lambda i: (i['name'], i['forced']))


def get_subtitles_map(media_type: str, media_ids: list[int]) -> dict[int, List[dict]]:
    if not media_ids:
        return {}

    subtitles_by_media_id = defaultdict(list)
    if media_type == "series":
        media_id_column = TableEpisodesSubtitles.sonarrEpisodeId
        subtitle_columns = (
            media_id_column,
            TableEpisodesSubtitles.path,
            TableEpisodesSubtitles.language,
            TableEpisodesSubtitles.forced,
            TableEpisodesSubtitles.hi,
            TableEpisodesSubtitles.size,
            TableEpisodesSubtitles.embedded_track_id,
            TableEpisodesSubtitles.id,
        )
        replace_path = path_mappings.path_replace
    elif media_type == "movie":
        media_id_column = TableMoviesSubtitles.radarrId
        subtitle_columns = (
            media_id_column,
            TableMoviesSubtitles.path,
            TableMoviesSubtitles.language,
            TableMoviesSubtitles.forced,
            TableMoviesSubtitles.hi,
            TableMoviesSubtitles.size,
            TableMoviesSubtitles.embedded_track_id,
            TableMoviesSubtitles.id,
        )
        replace_path = path_mappings.path_replace_movie
    else:
        return {}

    # Keep bulk list endpoints compatible with SQLite's historical variable limit.
    for index in range(0, len(media_ids), SUBTITLE_MAP_QUERY_BATCH_SIZE):
        media_id_chunk = media_ids[index:index + SUBTITLE_MAP_QUERY_BATCH_SIZE]
        rows = database.execute(
            select(*subtitle_columns).where(media_id_column.in_(media_id_chunk))
        ).all()
        for row in rows:
            subtitles_by_media_id[row[0]].append(_subtitle_payload(row, replace_path))
    return {media_id: _sort_subtitles(subtitles) for media_id, subtitles in subtitles_by_media_id.items()}
