# coding=utf-8
"""
Characterisation of how a subtitle is acquired today (workflow plan, task C1).

Pins, for every caller of ``generate_subtitles`` and for episodes, movies and sports:

- the order of the source calls (embedded pool, provider pool, translation source language),
- the ``fallback_allowed`` value that reaches the provider download,
- the translate fallback from a provider source and from an indexed embedded track.

The tests drive the real code and only replace boundaries: the provider download, the provider pools, the video
parser, the subtitle save, ffprobe and ffmpeg, the translator service, the indexer, history, notifications, the
arr and media server clients, the job queue and the database. Boundaries are replaced by identity in every loaded
module, so moving code to new modules keeps these tests valid.
"""
import importlib
import inspect
import json
import os
import subprocess
import sys
from datetime import datetime
from itertools import count
from types import SimpleNamespace
from typing import Any, Callable, Iterator

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from subzero.language import Language

from app.jobs_queue import JobCanceled

FAKE_FFMPEG = "/fake-bin/ffmpeg"
PROVIDER = "fakeprovider"
EMBEDDED_PROVIDER = "embeddedsubtitles"
EMBEDDED_TRACK = 3

# Modules imported before boundaries are replaced, so their module level bindings are replaced too.
_MODULES = (
    "app.database", "app.get_providers", "app.jobs_queue", "app.event_handler", "app.notifier",
    "subtitles.pool", "subtitles.utils", "subtitles.download", "subtitles.processing", "subtitles.embedded",
    "subtitles.upgrade", "subtitles.tools.translate.main", "subtitles.tools.translate.services.translator_factory",
    "subtitles.indexer.series", "subtitles.indexer.movies", "subtitles.indexer.sports",
    "subtitles.wanted.series", "subtitles.wanted.movies", "subtitles.wanted.sports",
    "subtitles.mass_download.series", "subtitles.mass_download.movies", "subtitles.mass_download.sports",
    "sonarr.history", "radarr.history", "sportarr.history", "sonarr.notify", "radarr.notify",
    "sportarr.media_refresh", "plex.operations", "jellyfin.operations", "utilities.autopulse_webhook",
    "utilities.binaries", "utilities.analytics", "utilities.path_mappings", "subliminal_patch.core",
    "subliminal_patch.core_persistent", "api.webhooks.sonarr", "api.webhooks.radarr",
)

MEDIA_TYPES = ("series", "movie", "sports")

# The value each caller hands to the provider download, from the three Whisper fallback switches.
WHISPER_CONFIGS = [
    pytest.param({"use_whisper_fallback": False, "use_whisper_fallback_series": True,
                  "use_whisper_fallback_on_import": True}, id="whisper-off"),
    pytest.param({"use_whisper_fallback": True, "use_whisper_fallback_series": False,
                  "use_whisper_fallback_on_import": False}, id="whisper-on-only"),
    pytest.param({"use_whisper_fallback": True, "use_whisper_fallback_series": True,
                  "use_whisper_fallback_on_import": True}, id="whisper-all-on"),
]


def _wanted_fallback(config: dict) -> bool:
    return config["use_whisper_fallback"]


def _series_fallback(config: dict) -> bool:
    return config["use_whisper_fallback"] and config["use_whisper_fallback_series"]


def _import_fallback(config: dict) -> bool:
    return config["use_whisper_fallback"] and config["use_whisper_fallback_on_import"]


def _never(config: dict) -> bool:
    return False


# ---------------------------------------------------------------------------------------------------------------
# Boundary replacement
# ---------------------------------------------------------------------------------------------------------------

def _replace_everywhere(monkeypatch: pytest.MonkeyPatch, replacements: list[tuple[Any, Any]]) -> None:
    """Replace each original object by its replacement in every loaded module, whatever name binds it."""
    by_id = {id(original): (original, replacement) for original, replacement in replacements}
    for module in list(sys.modules.values()):
        try:
            namespace = vars(module)
        except TypeError:
            continue
        for name, value in list(namespace.items()):
            entry = by_id.get(id(value))
            if entry is not None and entry[0] is value:
                monkeypatch.setattr(module, name, entry[1])


class _Video:
    """Stand-in for the video object built by the video parser."""

    def __init__(self, path: str, ids: dict[str, int]) -> None:
        self.original_path = path
        self.name = path
        for key in ("sonarrSeriesId", "sonarrEpisodeId", "radarrId", "sportarrLeagueId", "sportsEventId"):
            setattr(self, key, ids.get(key))


class _Stream:
    """Stand-in for an ffprobe subtitle stream."""

    index = EMBEDDED_TRACK
    codec_name = "subrip"
    type = "text"

    def copy_args(self, outfile: str) -> list[str]:
        return ["-map", f"0:{self.index}", "-c:s", "copy", outfile]


class _InlineJobs:
    """Job queue that runs queued jobs immediately, rebuilding the call the way the real queue does."""

    def __init__(self, base: Any) -> None:
        self._base = base
        self._ids = count(1000)
        self.queued: list[str] = []

    def get_job(self, job_id: int) -> Any:
        # The engine saves and restores the name and progress of the job around a translation (gap fix G2).
        job = self._base.get_job(job_id)
        for attribute, value in (("job_name", "job"), ("progress_value", 0), ("progress_max", 0),
                                 ("progress_message", "")):
            if not hasattr(job, attribute):
                setattr(job, attribute, value)
        return job

    def update_job_progress(self, **kwargs: Any) -> None:
        self._base.update_job_progress(**kwargs)

    def update_job_name(self, *args: Any, **kwargs: Any) -> None:
        self._base.update_job_name(*args, **kwargs)

    def add_job_from_function(self, job_name: str, is_progress: bool, progress_max: int = 0,
                              is_cancellable: bool = False, wait_for_completion: bool = False) -> int:
        caller = inspect.currentframe().f_back
        # The real queue imports the job's module by name; the caller's globals are that module.
        function = caller.f_globals[caller.f_code.co_name]
        arguments = dict(inspect.signature(function).bind(**caller.f_locals).arguments)
        del caller
        job_id = next(self._ids)
        self.queued.append(function.__name__)
        arguments["job_id"] = job_id
        function(**arguments)
        return job_id


class Harness:
    """Replaced boundaries, their recorded calls and the seeded media."""

    def __init__(self, tmp_path: Any, session: Session) -> None:
        self.tmp_path = tmp_path
        self.session = session
        self.downloads: list[tuple[str, str, bool]] = []
        self.download_kwargs: list[dict] = []
        self.responses: dict[tuple[str, str], Any] = {}
        self.saved: list[list[str]] = []
        self.ffmpeg: list[list[str]] = []
        self.translations: list[dict] = []
        # Whether the source file existed when the translator read it.
        self.translation_sources_present: list[bool] = []
        self.translation_error: Exception | None = None
        self.media: dict[str, SimpleNamespace] = {}
        self.videos: dict[str, _Video] = {}
        self.profile = {
            "profileId": 1, "name": "Profile", "cutoff": None, "originalFormat": False, "tag": None,
            "mustContain": [], "mustNotContain": [],
            "items": [{"id": 1, "language": "fr", "hi": "False", "forced": "False",
                       "audio_exclude": "False", "audio_only_include": "False"}],
        }
        self.main_pool = SimpleNamespace(providers=[PROVIDER, EMBEDDED_PROVIDER], tag="providers")
        self.embedded_pool = SimpleNamespace(providers=[EMBEDDED_PROVIDER], tag="embedded")

    # -- boundaries --------------------------------------------------------------------------------------------

    def download_best_subtitles(self, videos: set, languages: set, pool_instance: Any, **kwargs: Any) -> dict:
        language = next(iter(languages))
        self.downloads.append((pool_instance.tag, language.alpha3, kwargs.get("fallback_allowed")))
        self.download_kwargs.append(kwargs)
        response = self.responses.get((pool_instance.tag, language.alpha3), [])
        if isinstance(response, Exception):
            raise response
        return {video: list(response) for video in videos}

    def save_subtitles(self, file_path: str, subtitles: list, **kwargs: Any) -> list:
        directory = kwargs.get("directory") or os.path.dirname(file_path)
        stem = os.path.splitext(os.path.basename(file_path))[0]
        for subtitle in subtitles:
            subtitle.storage_path = os.path.join(directory, f"{stem}.{subtitle.language.alpha2}.srt")
            with open(subtitle.storage_path, "w") as handle:
                handle.write("1\n00:00:01,000 --> 00:00:02,000\nsource\n")
        self.saved.append([subtitle.language.alpha3 for subtitle in subtitles])
        return list(subtitles)

    def get_video(self, path: str, *args: Any, **kwargs: Any) -> _Video:
        return self.videos[path]

    def create_translator(self, translator_type: str, **kwargs: Any) -> Any:
        self.translations.append(dict(kwargs, translator_type=translator_type))
        harness = self

        class _Translator:
            def translate(self, job_id: int | None = None) -> str:
                harness.translation_sources_present.append(os.path.isfile(kwargs["source_srt_file"]))
                if harness.translation_error is not None:
                    raise harness.translation_error
                with open(kwargs["dest_srt_file"], "w") as handle:
                    handle.write("translated")
                return kwargs["dest_srt_file"]

        return _Translator()

    def run(self, command: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(command, (list, tuple)) and command and command[0] == FAKE_FFMPEG:
            self.ffmpeg.append(list(command))
            with open(command[-1], "w") as handle:
                handle.write("1\n00:00:01,000 --> 00:00:02,000\nextracted\n")
            return subprocess.CompletedProcess(command, 0, b"", b"")
        return _ORIGINAL_RUN(command, *args, **kwargs)

    # -- helpers -----------------------------------------------------------------------------------------------

    def subtitle(self, alpha3: str, provider: str = PROVIDER) -> SimpleNamespace:
        return SimpleNamespace(language=Language(alpha3), provider_name=provider, id=f"{provider}-{alpha3}",
                               score=300, matches=set(), format="srt", mods=None, uploader=None,
                               release_info=None, storage_path=None, hearing_impaired=False)

    def add(self, row: Any) -> Any:
        self.session.add(row)
        self.session.flush()
        return row

    def ffmpeg_outputs(self) -> list[str]:
        return [command[-1] for command in self.ffmpeg]


_ORIGINAL_RUN = subprocess.run


def _make_session() -> Iterator[Session]:
    from app.database import metadata

    engine = create_engine("sqlite://", future=True, poolclass=StaticPool,
                           connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _driver_without_transactions(connection: Any, _record: Any) -> None:
        connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _begin(connection: Any) -> None:
        connection.exec_driver_sql("BEGIN")

    metadata.create_all(engine)
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, future=True, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        if transaction.is_active:
            transaction.rollback()
        connection.close()
        engine.dispose()


def _restore_wanted_statements(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the wanted modules statements built on the real tables for this test.

    ``bind_wanted_database`` (``wanted_search_fixtures.py``) rebinds the module level ``_WANTED_*`` statements with
    a plain ``setattr``, so after such a test they keep pointing at its fake tables. A private copy of each module
    is executed (not registered in ``sys.modules``) and its statements are patched in.
    """
    import importlib.util

    for module_name in ("subtitles.wanted.series", "subtitles.wanted.movies", "subtitles.wanted.sports"):
        module = importlib.import_module(module_name)
        spec = importlib.util.spec_from_file_location(module_name, module.__file__)
        fresh = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fresh)
        for attribute, value in vars(fresh).items():
            if attribute.startswith("_WANTED_"):
                monkeypatch.setattr(module, attribute, value)


@pytest.fixture
def harness(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, jobs_queue_factory: Callable,
            request: pytest.FixtureRequest) -> Iterator[Harness]:
    for name in _MODULES:
        importlib.import_module(name)

    import subliminal
    from fese import FFprobeVideoContainer, container

    import app.database as app_database
    import app.event_handler as event_handler
    import app.get_providers as get_providers_module
    import app.jobs_queue as jobs_queue_module
    import app.notifier as notifier
    import jellyfin.operations as jellyfin_operations
    import plex.operations as plex_operations
    import radarr.history as radarr_history
    import radarr.notify as radarr_notify
    import sonarr.history as sonarr_history
    import sonarr.notify as sonarr_notify
    import sportarr.history as sportarr_history
    import sportarr.media_refresh as media_refresh
    import subliminal_patch.core as subliminal_core
    import subliminal_patch.core_persistent as core_persistent
    import subtitles.indexer.movies as indexer_movies
    import subtitles.indexer.series as indexer_series
    import subtitles.indexer.sports as indexer_sports
    import subtitles.pool as pool_module
    import subtitles.utils as subtitles_utils
    import utilities.autopulse_webhook as autopulse_webhook
    import utilities.binaries as binaries
    from app.config import settings
    from subtitles.tools.translate.services.translator_factory import TranslatorFactory
    from utilities.analytics import event_tracker
    from utilities.path_mappings import path_mappings

    _restore_wanted_statements(monkeypatch)
    session_iterator = _make_session()
    session = next(session_iterator)
    h = Harness(tmp_path, session)
    jobs = _InlineJobs(jobs_queue_factory())
    h.jobs = jobs

    def noop(*args: Any, **kwargs: Any) -> None:
        return None

    def get_profiles_list(profile_id: int | None = None) -> Any:
        return h.profile if profile_id is not None else [h.profile]

    def get_embedded_pool(media_type: str, profile_id: int | None = None) -> Any:
        return h.embedded_pool

    def get_pool(media_type: str, profile_id: int | None = None) -> Any:
        return h.main_pool

    _replace_everywhere(monkeypatch, [
        (app_database.database, session),
        (app_database.get_profiles_list, get_profiles_list),
        (get_providers_module.get_providers, lambda *args, **kwargs: [PROVIDER, EMBEDDED_PROVIDER]),
        (jobs_queue_module.jobs_queue, jobs),
        (event_handler.event_stream, noop),
        (pool_module._get_pool, get_pool),
        (pool_module._get_embedded_pool, get_embedded_pool),
        (pool_module._update_pool, lambda *args, **kwargs: False),
        (core_persistent.download_best_subtitles, h.download_best_subtitles),
        (subliminal_core.save_subtitles, h.save_subtitles),
        (subtitles_utils.get_video, h.get_video),
        (FFprobeVideoContainer, lambda path: SimpleNamespace(get_subtitles=lambda: [_Stream()])),
        (binaries.get_binary, lambda name: f"/fake-bin/{name}"),
        (subprocess.run, h.run),
        (indexer_series.store_subtitles, noop),
        (indexer_movies.store_subtitles_movie, noop),
        (indexer_sports.store_subtitles_sports, noop),
        (indexer_series.list_missing_subtitles, noop),
        (indexer_movies.list_missing_subtitles_movies, noop),
        (indexer_sports.list_missing_subtitles_sports, noop),
        (sonarr_history.history_log, noop),
        (radarr_history.history_log_movie, noop),
        (sportarr_history.history_log_sports, noop),
        (notifier.send_notifications, noop),
        (notifier.send_notifications_movie, noop),
        (notifier.send_notifications_sports, noop),
        (sonarr_notify.notify_sonarr, noop),
        (radarr_notify.notify_radarr, noop),
        (media_refresh.refresh_sports_media_servers, noop),
        (plex_operations.plex_refresh_item, noop),
        (plex_operations.plex_set_movie_added_date_now, noop),
        (plex_operations.plex_set_episode_added_date_now, noop),
        (jellyfin_operations.jellyfin_refresh_item, noop),
        (autopulse_webhook.call_external_webhook, noop),
    ])
    monkeypatch.setattr(TranslatorFactory, "create_translator",
                        classmethod(lambda cls, translator_type, **kwargs: h.create_translator(translator_type,
                                                                                               **kwargs)))
    monkeypatch.setattr(event_tracker, "track_subtitles", noop)
    monkeypatch.setattr(subliminal.region, "backend", SimpleNamespace(sync=noop), raising=False)
    # The extractor sets the ffmpeg and ffprobe paths on the fese module: restore them afterwards.
    monkeypatch.setattr(container, "FFMPEG_PATH", getattr(container, "FFMPEG_PATH", None), raising=False)
    monkeypatch.setattr(container, "FFPROBE_PATH", getattr(container, "FFPROBE_PATH", None), raising=False)
    # generate_subtitles writes this variable.
    monkeypatch.delenv("SZ_KEEP_ENCODING", raising=False)
    monkeypatch.setattr(path_mappings, "path_mapping_series", [])
    monkeypatch.setattr(path_mappings, "path_mapping_movies", [])
    monkeypatch.setattr(path_mappings, "path_mapping_sports", [])

    values = {
        "general": {
            "utf8_encode": True, "minimum_score": 50, "minimum_score_movie": 50, "minimum_score_sports": 50,
            "subzero_mods": "", "chmod_enabled": False, "single_language": False, "use_m49_language_tag": False,
            "subfolder": "current", "subfolder_custom": "", "use_postprocessing": False, "use_plex": False,
            "use_jellyfin": False, "use_external_webhook": False, "adaptive_searching": False,
            "upgrade_subs": True, "upgrade_manual": False, "days_to_upgrade_subs": 7, "skip_hashing": True,
            "use_whisper_fallback": False, "use_whisper_fallback_series": False,
            "use_whisper_fallback_on_import": False,
        },
        "embeddedsubtitles": {"prefer_embedded": True},
        "translator": {"translate_fallback_enabled": True, "translate_fallback_source_language": "en",
                       "translator_type": "google_translate"},
        "subsync": {"use_subsync": False},
        "sonarr": {"excluded_tags": [], "only_monitored": False, "excluded_series_types": [],
                   "exclude_season_zero": False},
        "radarr": {"excluded_tags": [], "only_monitored": False},
        "sportarr": {"excluded_tags": [], "only_monitored": False, "excluded_sports": []},
    }
    for section, section_values in values.items():
        for key, value in section_values.items():
            monkeypatch.setattr(getattr(settings, section), key, value)
    h.settings = settings
    h.request = request
    h.monkeypatch = monkeypatch

    try:
        yield h
    finally:
        session_iterator.close()


def _configure(h: Harness, section: str, **values: Any) -> None:
    for key, value in values.items():
        h.monkeypatch.setattr(getattr(h.settings, section), key, value)


# ---------------------------------------------------------------------------------------------------------------
# Seeded media
# ---------------------------------------------------------------------------------------------------------------

def _seed(h: Harness, media_type: str, embedded_source: bool = False, missing: tuple[str, ...] = ("fr",),
          upgradable: bool = False) -> SimpleNamespace:
    from app.database import (TableEpisodes, TableEpisodesSubtitles, TableHistory, TableHistoryMovie,
                              TableHistorySports, TableMissingSubtitles, TableMovies, TableMoviesSubtitles,
                              TableShows, TableSportsEvents, TableSportsEventsSubtitles, TableSportsLeagues)

    from app.database import TableLanguagesProfiles

    # Foreign keys are enforced: the media rows reference this profile. Its content is served by the
    # replaced get_profiles_list.
    h.add(TableLanguagesProfiles(profileId=1, name="Profile", items="{}", profileType="basic"))
    folder = h.tmp_path / media_type
    folder.mkdir()
    if media_type == "series":
        video = folder / "S01E01.mkv"
        h.add(TableShows(sonarrSeriesId=3, path=str(folder), title="Show", profileId=1, tags="[]",
                         seriesType="standard", monitored="True", imdbId="tt1", tvdbId=2, year="2024"))
        h.add(TableEpisodes(sonarrEpisodeId=17, sonarrSeriesId=3, path=str(video), season=1, episode=1,
                            title="Pilot", monitored="True", missing_subtitles_calculated=True,
                            audio_language="['English']", episode_file_id=55))
        ids = {"sonarrSeriesId": 3, "sonarrEpisodeId": 17}
        missing_type, media_id, translation_type = "series", 17, "episode"
    elif media_type == "movie":
        video = folder / "Movie.mkv"
        h.add(TableMovies(radarrId=7, path=str(video), title="Movie", year="2024", tmdbId="333", imdbId="tt3",
                          profileId=1, tags="[]", monitored="True", missing_subtitles_calculated=True,
                          audio_language="['English']", movie_file_id=66))
        ids = {"radarrId": 7}
        missing_type, media_id, translation_type = "movie", 7, "movie"
    else:
        video = folder / "UFC 300.mkv"
        h.add(TableSportsLeagues(sportarrLeagueId=5, path=str(folder), title="UFC", profileId=1, tags="[]",
                                 monitored="True", sport="Fighting"))
        h.add(TableSportsEvents(id=11, sportarrEventId=900, partNumber=0, sportarrLeagueId=5, path=str(video),
                                title="UFC 300", season=2024, episode=5, monitored="True",
                                missing_subtitles_calculated=True, audio_language="['English']"))
        ids = {"sportarrLeagueId": 5, "sportsEventId": 11}
        missing_type, media_id, translation_type = "sports", 11, "sports"
    video.write_text("video")
    h.videos[str(video)] = _Video(str(video), ids)

    for language in missing:
        h.add(TableMissingSubtitles(media_type=missing_type, media_id=media_id, language=language))

    def add_subtitle(**values: Any) -> None:
        if media_type == "series":
            h.add(TableEpisodesSubtitles(sonarrEpisodeId=17, sonarrSeriesId=3, **values))
        elif media_type == "movie":
            h.add(TableMoviesSubtitles(radarrId=7, **values))
        else:
            h.add(TableSportsEventsSubtitles(sportsEventId=11, sportarrLeagueId=5, **values))

    if embedded_source:
        add_subtitle(language="en", hi=False, forced=False, path=None, embedded_track_id=EMBEDDED_TRACK)

    current = None
    if upgradable:
        current = folder / f"{video.stem}.fr.srt"
        current.write_text("current")
        add_subtitle(language="fr", hi=False, forced=False, path=str(current), size=7)
        history = {"action": 1, "description": "downloaded", "language": "fr", "provider": PROVIDER, "score": 100,
                   "score_out_of": 360 if media_type != "movie" else 120, "subtitles_path": str(current),
                   "timestamp": datetime.now(), "video_path": str(video)}
        if media_type == "series":
            h.add(TableHistory(sonarrSeriesId=3, sonarrEpisodeId=17, **history))
        elif media_type == "movie":
            h.add(TableHistoryMovie(radarrId=7, **history))
        else:
            h.add(TableHistorySports(sportarrLeagueId=5, sportsEventId=11, **history))

    h.media[media_type] = SimpleNamespace(video=str(video), folder=str(folder), stem=video.stem,
                                          translation_type=translation_type, ids=ids, current=current)
    return h.media[media_type]


def _generate(h: Harness, media_type: str, languages: list[tuple[str, str, str]] | None = None,
              **kwargs: Any) -> list:
    from subtitles.download import generate_subtitles

    media = h.media[media_type]
    media_id = media.ids.get("sonarrEpisodeId") or media.ids.get("radarrId") or media.ids.get("sportsEventId")
    kwargs.setdefault("job_id", 1)
    return list(generate_subtitles(media.video, languages or [("fr", "False", "False")], "English", None, "Title",
                                   media_type, 1, media_id=media_id, **kwargs) or [])


def _full_sequence(target: str, fallback: bool) -> list[tuple[str, str, bool]]:
    return [("embedded", target, fallback), ("providers", target, fallback), ("providers", "eng", fallback)]


# ---------------------------------------------------------------------------------------------------------------
# generate_subtitles: order of the sources, per media type
# ---------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("fallback_allowed", [True, False])
@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_every_source_is_tried_in_order_and_receives_fallback_allowed(harness, media_type, fallback_allowed):
    _seed(harness, media_type)

    assert _generate(harness, media_type, fallback_allowed=fallback_allowed) == []

    assert harness.downloads == _full_sequence("fra", fallback_allowed)
    assert harness.saved == []
    assert harness.ffmpeg == []
    assert harness.translations == []


@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_fallback_allowed_defaults_to_false(harness, media_type):
    _seed(harness, media_type)

    _generate(harness, media_type)

    assert harness.downloads == _full_sequence("fra", False)


@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_embedded_pool_is_skipped_unless_embedded_is_preferred(harness, media_type):
    _seed(harness, media_type)
    _configure(harness, "embeddedsubtitles", prefer_embedded=False)

    _generate(harness, media_type, fallback_allowed=True)

    assert harness.downloads == [("providers", "fra", True), ("providers", "eng", True)]


@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_embedded_hit_skips_the_providers_and_is_yielded(harness, media_type):
    _seed(harness, media_type)
    harness.responses[("embedded", "fra")] = [harness.subtitle("fra", provider=EMBEDDED_PROVIDER)]

    results = _generate(harness, media_type)

    assert harness.downloads == [("embedded", "fra", False)]
    assert harness.saved == [["fra"]]
    assert [result.provider for result in results] == [EMBEDDED_PROVIDER]
    assert harness.translations == []


@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_provider_hit_stops_before_the_translation_source_and_is_yielded(harness, media_type):
    _seed(harness, media_type, embedded_source=True)
    harness.responses[("providers", "fra")] = [harness.subtitle("fra")]

    results = _generate(harness, media_type)

    assert harness.downloads == [("embedded", "fra", False), ("providers", "fra", False)]
    assert harness.saved == [["fra"]]
    assert [result.provider for result in results] == [PROVIDER]
    assert harness.ffmpeg == []
    assert harness.translations == []


@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_translation_sources_are_skipped_when_translate_fallback_is_disabled(harness, media_type):
    _seed(harness, media_type, embedded_source=True)
    _configure(harness, "translator", translate_fallback_enabled=False)

    _generate(harness, media_type)

    assert harness.downloads == [("embedded", "fra", False), ("providers", "fra", False)]
    assert harness.ffmpeg == []
    assert harness.translations == []


@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_translation_sources_are_skipped_when_the_target_is_the_source_language(harness, media_type):
    _seed(harness, media_type, embedded_source=True, missing=("en",))
    harness.profile["items"][0]["language"] = "en"

    _generate(harness, media_type, languages=[("en", "False", "False")])

    assert harness.downloads == [("embedded", "eng", False), ("providers", "eng", False)]
    assert harness.ffmpeg == []
    assert harness.translations == []


@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_upgrade_only_searches_the_target_language_and_never_translates(harness, media_type):
    _seed(harness, media_type, embedded_source=True)
    harness.responses[("providers", "eng")] = [harness.subtitle("eng")]

    assert _generate(harness, media_type, is_upgrade=True, fallback_allowed=True) == []

    assert harness.downloads == [("embedded", "fra", True), ("providers", "fra", True)]
    assert harness.saved == []
    assert harness.ffmpeg == []
    assert harness.translations == []


@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_each_language_runs_the_whole_sequence_in_the_requested_order(harness, media_type):
    _seed(harness, media_type, missing=("de", "fr"))

    _generate(harness, media_type, languages=[("de", "False", "False"), ("fr", "False", "False")])

    assert harness.downloads == _full_sequence("deu", False) + _full_sequence("fra", False)


@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_a_provider_error_aborts_the_remaining_languages(harness, media_type):
    _seed(harness, media_type, missing=("de", "fr"))
    harness.responses[("providers", "deu")] = RuntimeError("provider down")

    assert _generate(harness, media_type, languages=[("de", "False", "False"), ("fr", "False", "False")]) == []

    assert harness.downloads == [("embedded", "deu", False), ("providers", "deu", False)]


# ---------------------------------------------------------------------------------------------------------------
# generate_subtitles: translate fallback
# ---------------------------------------------------------------------------------------------------------------

def _assert_translation(h: Harness, media_type: str, source: str) -> None:
    media = h.media[media_type]
    assert len(h.translations) == 1
    call = h.translations[0]
    assert call["source_srt_file"] == source
    assert call["dest_srt_file"] == os.path.join(media.folder, f"{media.stem}.fr.srt")
    assert (call["from_lang"], call["to_lang"], call["orig_to_lang"]) == ("en", "fra", "fr")
    assert call["media_type"] == media.translation_type
    assert (call["sonarr_series_id"], call["sonarr_episode_id"], call["radarr_id"], call["sportarr_league_id"],
            call["sports_event_id"]) == (media.ids.get("sonarrSeriesId"), media.ids.get("sonarrEpisodeId"),
                                         media.ids.get("radarrId"), media.ids.get("sportarrLeagueId"),
                                         media.ids.get("sportsEventId"))
    assert (call["forced"], call["hi"]) == (False, False)
    assert os.path.isfile(call["dest_srt_file"])


@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_translate_fallback_from_a_provider_source(harness, media_type):
    media = _seed(harness, media_type, embedded_source=True)
    harness.responses[("providers", "eng")] = [harness.subtitle("eng")]

    results = _generate(harness, media_type, fallback_allowed=True)

    assert harness.downloads == _full_sequence("fra", True)
    # The source is saved under its normal name, kept, and translated. The embedded track is not used.
    source = os.path.join(media.folder, f"{media.stem}.en.srt")
    assert harness.saved == [["eng"]]
    _assert_translation(harness, media_type, source)
    assert os.path.isfile(source)
    assert harness.ffmpeg == []
    # Gap fix G2: the kept source is yielded first (history action 1, with its provider and score), then the
    # translation (history action 6, scored translator.default_score, with the workflow and its attempt).
    _assert_translation_results(results, media, source)


def _assert_translation_results(results: list, media: SimpleNamespace, source: str | None) -> None:
    translated = os.path.join(media.folder, f"{media.stem}.fr.srt")
    expected = [(1, PROVIDER, "en", source)] if source else []
    expected.append((6, None, "fr", translated))
    assert [(result.history_action, result.provider, result.language_code, result.subs_path)
            for result in results] == expected
    translation = results[-1]
    assert translation.workflow_id == 65535
    assert json.loads(translation.workflow_attempt) == (
        {"id": "providers-translate", "source": "providers"} if source else
        {"id": "embedded-translate", "source": "embedded"})


@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_translate_fallback_from_an_embedded_source(harness, media_type):
    media = _seed(harness, media_type, embedded_source=True)

    results = _generate(harness, media_type, fallback_allowed=True)

    assert harness.downloads == _full_sequence("fra", True)
    # The indexed track is extracted with ffmpeg under its normal name in a temporary folder (never next to the
    # media), translated, then removed: the default workflow does not keep it (gap fix G9).
    assert len(harness.ffmpeg) == 1
    command = harness.ffmpeg[0]
    assert command[:6] == [FAKE_FFMPEG, "-y", "-v", "error", "-i", media.video]
    assert f"0:{EMBEDDED_TRACK}" in command
    extracted = command[-1]
    assert os.path.basename(extracted) == f"{media.stem}.en.srt"
    assert os.path.dirname(extracted) != str(media.folder)
    _assert_translation(harness, media_type, extracted)
    assert harness.translation_sources_present == [True]
    _assert_extracted_source_removed(media, extracted)
    assert harness.saved == []
    # Gap fix G2: the translation is yielded; the removed extracted track is not a result.
    _assert_translation_results(results, media, None)


def _assert_extracted_source_removed(media: SimpleNamespace, extracted: str) -> None:
    assert not os.path.exists(os.path.dirname(extracted))
    assert not os.path.exists(os.path.join(media.folder, f"{media.stem}.en.srt"))
    assert not [name for name in os.listdir(media.folder) if ".extracted." in name]


@pytest.mark.parametrize("media_type", MEDIA_TYPES)
@pytest.mark.parametrize("error", [RuntimeError("translator down"), JobCanceled()], ids=["failed", "canceled"])
def test_extracted_embedded_source_is_removed_when_the_translation_does_not_complete(harness, media_type, error):
    media = _seed(harness, media_type, embedded_source=True)
    harness.translation_error = error

    try:
        results = _generate(harness, media_type, fallback_allowed=True)
    except JobCanceled:
        results = []

    assert len(harness.ffmpeg) == 1
    assert harness.translation_sources_present == [True]
    _assert_extracted_source_removed(media, harness.ffmpeg_outputs()[0])
    assert not os.path.exists(os.path.join(media.folder, f"{media.stem}.fr.srt"))
    assert results == []


@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_no_embedded_track_means_no_extraction(harness, media_type):
    _seed(harness, media_type)

    _generate(harness, media_type)

    assert harness.ffmpeg == []
    assert harness.translations == []


@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_embedded_source_is_not_tried_when_translating_the_provider_source_fails(harness, media_type):
    media = _seed(harness, media_type, embedded_source=True)
    harness.responses[("providers", "eng")] = [harness.subtitle("eng")]
    harness.translation_error = RuntimeError("translator down")

    # Gap fix G2: the kept source is still yielded, to be recorded and published.
    results = _generate(harness, media_type)
    assert [(result.history_action, result.language_code) for result in results] == [(1, "en")]

    assert len(harness.translations) == 1
    assert harness.ffmpeg == []
    assert os.path.isfile(os.path.join(media.folder, f"{media.stem}.en.srt"))


# ---------------------------------------------------------------------------------------------------------------
# Callers of generate_subtitles: fallback_allowed and source order, per media type
# ---------------------------------------------------------------------------------------------------------------

def _post_webhook(h: Harness, url: str, payload: dict) -> None:
    client = h.request.getfixturevalue("api_client")
    api_key = h.request.getfixturevalue("api_key")
    response = client.post(url, json=payload, headers={"X-API-KEY": api_key})
    assert response.status_code == 200, response.get_data(as_text=True)


def _wanted_series(h: Harness) -> None:
    from subtitles.wanted.series import wanted_search_missing_subtitles_series
    wanted_search_missing_subtitles_series()


def _series_search_missing(h: Harness) -> None:
    # API: series "search missing" action.
    from subtitles.mass_download.series import series_download_subtitles
    series_download_subtitles(3)


def _episode_search_missing(h: Harness) -> None:
    # Sonarr SignalR import, Plex webhook and episode blacklist retry: called with the episode id only.
    from subtitles.mass_download.series import episode_download_subtitles
    episode_download_subtitles(no=17)


def _sonarr_webhook(h: Harness) -> None:
    _post_webhook(h, "/api/webhooks/sonarr", {"eventType": "Download", "episodeFiles": [{"id": 55}],
                                              "episodes": [{"id": 17}]})


def _episode_manual(h: Harness) -> None:
    from subtitles.mass_download.series import episode_download_specific_subtitles
    episode_download_specific_subtitles(sonarr_series_id=3, sonarr_episode_id=17, language="fr", hi="False",
                                        forced="False")


def _episode_upgrade(h: Harness) -> None:
    from subtitles.upgrade import upgrade_episodes_subtitles
    upgrade_episodes_subtitles()


def _wanted_movies(h: Harness) -> None:
    from subtitles.wanted.movies import wanted_search_missing_subtitles_movies
    wanted_search_missing_subtitles_movies()


def _movie_search_missing(h: Harness) -> None:
    # API: movie "search missing" action, Radarr SignalR import, Plex webhook and movie blacklist retry.
    from subtitles.mass_download.movies import movies_download_subtitles
    movies_download_subtitles(7)


def _radarr_webhook(h: Harness) -> None:
    _post_webhook(h, "/api/webhooks/radarr", {"eventType": "Download", "movieFile": {"id": 66},
                                              "movie": {"id": 7}})


def _movie_manual(h: Harness) -> None:
    from subtitles.mass_download.movies import movie_download_specific_subtitles
    movie_download_specific_subtitles(radarr_id=7, language="fr", hi="False", forced="False")


def _movie_upgrade(h: Harness) -> None:
    from subtitles.upgrade import upgrade_movies_subtitles
    upgrade_movies_subtitles()


def _wanted_sports(h: Harness) -> None:
    from subtitles.wanted.sports import wanted_search_missing_subtitles_sports
    wanted_search_missing_subtitles_sports()


def _league_search_missing(h: Harness) -> None:
    # API: league "search missing" action.
    from subtitles.mass_download.sports import league_download_subtitles
    league_download_subtitles(5)


def _event_search_missing(h: Harness) -> None:
    # Sports blacklist retry: called with the event id only.
    from subtitles.mass_download.sports import sports_event_download_subtitles
    sports_event_download_subtitles(no=11)


def _event_manual(h: Harness) -> None:
    from subtitles.mass_download.sports import sports_event_download_specific_subtitles
    sports_event_download_specific_subtitles(sportarr_league_id=5, sports_event_id=11, language="fr", hi="False",
                                             forced="False")


def _event_upgrade(h: Harness) -> None:
    from subtitles.upgrade import upgrade_sports_subtitles
    upgrade_sports_subtitles()


# (media type, entry point, expected fallback_allowed, is an upgrade)
CALLERS = [
    pytest.param("series", _wanted_series, _wanted_fallback, False, id="series-wanted"),
    pytest.param("series", _series_search_missing, _series_fallback, False, id="series-search-missing"),
    pytest.param("series", _episode_search_missing, _never, False, id="episode-signalr-plex-blacklist"),
    pytest.param("series", _sonarr_webhook, _import_fallback, False, id="episode-sonarr-webhook"),
    pytest.param("series", _episode_manual, _never, False, id="episode-manual"),
    pytest.param("series", _episode_upgrade, _never, True, id="episode-upgrade"),
    pytest.param("movie", _wanted_movies, _wanted_fallback, False, id="movie-wanted"),
    pytest.param("movie", _movie_search_missing, _never, False, id="movie-search-missing-signalr-plex-blacklist"),
    pytest.param("movie", _radarr_webhook, _import_fallback, False, id="movie-radarr-webhook"),
    pytest.param("movie", _movie_manual, _never, False, id="movie-manual"),
    pytest.param("movie", _movie_upgrade, _never, True, id="movie-upgrade"),
    pytest.param("sports", _wanted_sports, _wanted_fallback, False, id="sports-wanted"),
    pytest.param("sports", _league_search_missing, _series_fallback, False, id="league-search-missing"),
    pytest.param("sports", _event_search_missing, _never, False, id="event-blacklist"),
    pytest.param("sports", _event_manual, _never, False, id="event-manual"),
    pytest.param("sports", _event_upgrade, _never, True, id="event-upgrade"),
]


@pytest.mark.parametrize("config", WHISPER_CONFIGS)
@pytest.mark.parametrize("media_type, entry_point, expected_fallback, is_upgrade", CALLERS)
def test_caller_source_order_and_fallback_allowed(harness, media_type, entry_point, expected_fallback, is_upgrade,
                                                  config):
    _seed(harness, media_type, upgradable=is_upgrade)
    _configure(harness, "general", **config)
    if is_upgrade:
        # An upgrade never searches the translation source, even with a source available.
        harness.responses[("providers", "eng")] = [harness.subtitle("eng")]

    entry_point(harness)

    fallback = expected_fallback(config)
    if is_upgrade:
        assert harness.downloads == [("embedded", "fra", fallback), ("providers", "fra", fallback)]
        assert harness.translations == []
        assert os.path.isfile(harness.media[media_type].current)
    else:
        assert harness.downloads == _full_sequence("fra", fallback)


@pytest.mark.parametrize("media_type, entry_point, expected_fallback, is_upgrade",
                         [caller for caller in CALLERS if not caller.values[3]])
def test_caller_runs_the_embedded_translate_fallback(harness, media_type, entry_point, expected_fallback,
                                                     is_upgrade):
    media = _seed(harness, media_type, embedded_source=True)

    entry_point(harness)

    assert harness.downloads == _full_sequence("fra", False)
    assert [os.path.basename(path) for path in harness.ffmpeg_outputs()] == [f"{media.stem}.en.srt"]
    _assert_translation(harness, media_type, harness.ffmpeg_outputs()[0])
    _assert_extracted_source_removed(media, harness.ffmpeg_outputs()[0])
