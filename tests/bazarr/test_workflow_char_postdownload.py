# coding=utf-8
"""Characterisation tests: what happens after a subtitle is downloaded (task C2).

These tests pin the CURRENT behaviour so that the subtitle workflow refactor (generate_subtitles becoming a facade
over an engine, processing.py delegating to new modules) keeps it. They drive public entry points (the per-item
manual search job and the scheduled wanted search) and fake the boundaries:

- provider download (``download_best_subtitles``) and save (``save_subtitles``),
- ffprobe / ffmpeg (``subprocess.run``) and the custom command (``subprocess.Popen``),
- the synchronisation engine (``SubSyncer.sync``) and the translator (``GoogleTranslator.translate``),
- Sonarr / Radarr (``requests.post``), the external webhook (``requests.get``), Plex and Jellyfin clients,
- Apprise (``Apprise.notify``), the UI event stream and the subtitles indexer (``store_subtitles*``),
- the video parser (``get_video``) and the provider pool (``_get_pool``, ``_update_pool``).

History is written to a real in-memory database with the application schema and read back from it. Functions are
replaced wherever they are imported (matched by defining module and qualified name), so the patches keep working
when the code that calls them moves to another module. The sync job is queued in the real jobs queue and run the
way its consumer runs a job.
"""

import importlib
import inspect
import json
import os
import re
import subprocess
import sys
from collections import Counter, deque
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import create_engine, event, insert, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.util import ScopedRegistry
from subzero.language import Language

REPO_ROOT = Path(__file__).resolve().parents[2]
_SCANNED_ROOTS = tuple(str(REPO_ROOT / folder) + os.sep for folder in ("bazarr", "custom_libs"))

SRT = "1\n00:00:01,000 --> 00:00:02,000\nHello there\n\n2\n00:00:03,000 --> 00:00:04,000\nGeneral Kenobi\n"
PROVIDER = "fakeprov"
POSTPROCESSING_CMD = "postproc {{subtitles}} {{score}}"
JOB_ID = 999

SERIES_ID = 3
EPISODE_ID = 17
RADARR_ID = 7
LEAGUE_ID = 5
EVENT_ID = 11

MAX_SCORE = {"series": 360, "movie": 180, "sports": 360}
HISTORY_TABLE = {"series": "table_history", "movie": "table_history_movie", "sports": "table_history_sports"}

# Modules imported up front so that every module that can take part in a download is scanned when a function is
# replaced. ``bazarr.subtitles.sync`` is the name the jobs queue derives for the queued sync job.
_PRELOADED_MODULES = (
    "subtitles.download",
    "subtitles.processing",
    "subtitles.sync",
    "subtitles.embedded",
    "subtitles.upgrade",
    "subtitles.manual",
    "subtitles.upload",
    "subtitles.mass_download.series",
    "subtitles.mass_download.movies",
    "subtitles.mass_download.sports",
    "subtitles.wanted.series",
    "subtitles.wanted.movies",
    "subtitles.wanted.sports",
    "subtitles.indexer.series",
    "subtitles.indexer.movies",
    "subtitles.indexer.sports",
    "subtitles.tools.subsyncer",
    "subtitles.tools.translate.main",
    "subtitles.tools.translate.services.google_translator",
    "sportarr.media_refresh",
    "plex.operations",
    "jellyfin.operations",
    "utilities.binaries",
    "bazarr.subtitles.sync",
)


_REAL_PATHS: dict[str, bool] = {}


def _is_scanned(module: Any) -> bool:
    module_file = getattr(module, "__file__", None)
    if not module_file:
        return False
    if module_file not in _REAL_PATHS:
        _REAL_PATHS[module_file] = os.path.realpath(module_file).startswith(_SCANNED_ROOTS)
    return _REAL_PATHS[module_file]


def _replace_functions(monkeypatch: pytest.MonkeyPatch,
                       replacements: dict[tuple[str, str], Callable[..., Any]]) -> None:
    """Replace functions in every Bazarr module that holds a reference to them.

    ``replacements`` maps (defining module, function name) to the replacement. A function is matched by its
    defining module and qualified name, so a copy imported under the ``bazarr.`` prefix (as the jobs queue does)
    is replaced too.
    """
    by_key = {}
    for (module_name, name), replacement in replacements.items():
        original = getattr(importlib.import_module(module_name), name)
        by_key[(original.__module__, original.__qualname__)] = replacement
        by_key[(f"bazarr.{original.__module__}", original.__qualname__)] = replacement
    for module in list(sys.modules.values()):
        if not _is_scanned(module):
            continue
        for attribute, value in list(vars(module).items()):
            if inspect.isfunction(value):
                replacement = by_key.get((value.__module__, value.__qualname__))
                if replacement is not None:
                    monkeypatch.setattr(module, attribute, replacement)


class FakeVideo:
    """Hashable stand-in for the subliminal video built by ``get_video``, with the ids the database refiner sets."""

    def __init__(self, path: str, **ids: int) -> None:
        self.original_path = path
        self.name = path
        for key, value in ids.items():
            setattr(self, key, value)


class FakeSubtitle:
    """Provider subtitle as returned by the provider pool."""

    def __init__(self, language: Language, score: int, subtitle_id: str = "sub-1") -> None:
        self.language = language
        self.score = score
        self.id = subtitle_id
        self.provider_name = PROVIDER
        self.uploader = "uploader"
        self.release_info = "release"
        self.matches = {"series"}
        self.format = "srt"
        self.mods = None
        self.storage_path = None


class FakePopen:
    """``subprocess.Popen`` replacement for the custom post-processing command."""

    returncode = 0

    def __init__(self, harness: "Harness", args: list[str], **unused_kwargs: Any) -> None:
        harness.events.append(("command", os.path.basename(args[1]), args[2]))

    def communicate(self) -> tuple[str, str]:
        return "done", ""


class Harness:
    """Shared state of one test: the recorded boundary calls, the database and the fake media."""

    def __init__(self, tmp_path: Path, engine: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp_path = tmp_path
        self.engine = engine
        self.monkeypatch = monkeypatch
        self.events: list[tuple] = []
        self.ui_events: list[tuple] = []
        self.provider_results: dict[str, list[FakeSubtitle]] = {}
        self.translated_lines = 0
        self.videos: dict[str, str] = {}

    def kinds(self) -> list[str]:
        """Return the first element of every recorded boundary call."""
        return [entry[0] for entry in self.events]

    def offer(self, alpha3: str, score: int) -> None:
        """Make the provider return one subtitle in this language with this score."""
        self.provider_results[alpha3] = [FakeSubtitle(Language(alpha3), score)]

    def history_rows(self, media_type: str) -> list[Any]:
        """Return the rows of the history table of a media type, in insertion order."""
        from app.database import TableHistory, TableHistoryMovie, TableHistorySports

        table = {"series": TableHistory, "movie": TableHistoryMovie, "sports": TableHistorySports}[media_type]
        with self.engine.connect() as connection:
            return connection.execute(select(table.__table__).order_by(table.id)).all()

    def all_history_actions(self) -> dict[str, list[int]]:
        """Return the history actions written in each of the three history tables."""
        return {media_type: [row.action for row in self.history_rows(media_type)] for media_type in MAX_SCORE}

    def pending_jobs(self) -> list[Any]:
        """Return the jobs waiting in the jobs queue."""
        from app.jobs_queue import jobs_queue

        return list(jobs_queue.jobs_pending_queue)

    def run_pending_jobs(self) -> list[Any]:
        """Run every queued job synchronously, the way the jobs queue consumer runs one."""
        from app.jobs_queue import jobs_queue

        ran = []
        while jobs_queue.jobs_pending_queue:
            job = jobs_queue.jobs_pending_queue[0]
            jobs_queue._run_job(job_instance=job)
            ran.append(job)
        return ran


def _restore_wanted_statements(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the wanted modules statements built on the real tables again.

    ``bind_wanted_database`` in ``wanted_search_fixtures.py`` rebinds the module level ``_WANTED_*`` statements
    with a plain ``setattr``, so after such a test they keep pointing at its fake tables. A private copy of each
    module is executed (not registered in ``sys.modules``) and its statements are patched in for this test only.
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


def _set(monkeypatch: pytest.MonkeyPatch, values: dict[str, Any]) -> None:
    """Set settings given as ``section.key`` names."""
    from app.config import settings

    for dotted, value in values.items():
        node = settings
        *sections, key = dotted.split(".")
        for section in sections:
            node = getattr(node, section)
        monkeypatch.setattr(node, key, value)


def _profile_items() -> str:
    items = [{"id": index, "language": code, "hi": "False", "forced": "False", "audio_exclude": "False"}
             for index, code in enumerate(("en", "fr"), start=1)]
    return json.dumps({"groups": [{"id": 1, "items": items}]})


def _seed(harness: Harness) -> None:
    """Insert one profile, one episode, one movie and one sports event, each with a video file on disk."""
    from app.database import (TableEpisodes, TableLanguagesProfiles, TableMovies, TableSettingsNotifier,
                              TableShows, TableSportsEvents, TableSportsLeagues)

    for media_type, folder, name in (("series", "Show", "Show.S01E02.mkv"), ("movie", "Movie", "Movie.2024.mkv"),
                                     ("sports", "League", "League.2024.Final.mkv")):
        (harness.tmp_path / folder).mkdir()
        video = harness.tmp_path / folder / name
        video.write_bytes(b"video")
        harness.videos[media_type] = str(video)

    with harness.engine.begin() as connection:
        connection.execute(insert(TableLanguagesProfiles).values(
            profileId=1, name="Test", cutoff=None, items=_profile_items(), originalFormat=0, mustContain="[]",
            mustNotContain="[]", tag=None, profileType="enhanced"))
        connection.execute(insert(TableShows).values(
            sonarrSeriesId=SERIES_ID, path=str(harness.tmp_path / "Show"), title="Show", year="2020", imdbId="tt1",
            tvdbId=222, profileId=1, tags="[]", seriesType="standard", audio_language="['English']"))
        connection.execute(insert(TableEpisodes).values(
            sonarrEpisodeId=EPISODE_ID, sonarrSeriesId=SERIES_ID, path=harness.videos["series"], season=1, episode=2,
            title="Pilot", audio_language="['English']", sceneName=None, monitored="True",
            missing_subtitles_calculated=True))
        connection.execute(insert(TableMovies).values(
            radarrId=RADARR_ID, path=harness.videos["movie"], title="Movie", year="2024", imdbId="tt7",
            tmdbId="333", profileId=1, tags="[]", audio_language="['English']", sceneName=None, monitored="True",
            missing_subtitles_calculated=True))
        connection.execute(insert(TableSportsLeagues).values(
            sportarrLeagueId=LEAGUE_ID, path=str(harness.tmp_path / "League"), title="League", profileId=1,
            tags="[]", monitored="True"))
        connection.execute(insert(TableSportsEvents).values(
            id=EVENT_ID, sportarrLeagueId=LEAGUE_ID, sportarrEventId=900, partNumber=0, path=harness.videos["sports"],
            season=2024, episode=3, title="Final", audio_language="['English']", sceneName=None, monitored="True",
            missing_subtitles_calculated=True))
        connection.execute(insert(TableSettingsNotifier).values(name="Test", enabled=1, url="json://localhost/"))


def _video_ids(media_type: str) -> dict[str, int]:
    if media_type == "series":
        return {"sonarrSeriesId": SERIES_ID, "sonarrEpisodeId": EPISODE_ID}
    if media_type == "sports":
        return {"sportarrLeagueId": LEAGUE_ID, "sportsEventId": EVENT_ID}
    return {"radarrId": RADARR_ID}


def _install_boundaries(harness: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    import apprise
    import requests
    import subliminal
    from deep_translator import GoogleTranslator

    from app.jobs_queue import jobs_queue
    from subtitles.tools.subsyncer import SubSyncer
    from utilities.analytics import event_tracker
    from utilities.path_mappings import path_mappings

    events = harness.events

    def get_video(path: str, title: str, sceneName: str | None, providers: Any = None, media_type: str = "movie",
                  media_id: int | None = None) -> FakeVideo:
        return FakeVideo(path, **_video_ids(media_type))

    def download_best_subtitles(videos: set, languages: set, pool_instance: Any, **unused_kwargs: Any) -> dict:
        language = next(iter(languages))
        events.append(("provider", language.alpha3))
        video = next(iter(videos))
        return {video: list(harness.provider_results.get(language.alpha3, []))}

    def save_subtitles(file_path: str, subtitles: list, **unused_kwargs: Any) -> list:
        saved = []
        for subtitle in subtitles:
            path = f"{os.path.splitext(file_path)[0]}.{subtitle.language.alpha2}.srt"
            Path(path).write_text(SRT, encoding="utf-8")
            subtitle.storage_path = path
            events.append(("save", os.path.basename(path)))
            saved.append(subtitle)
        return saved

    def indexer(media_type: str) -> Callable[..., None]:
        def store(media_id: int, *unused_args: Any, **unused_kwargs: Any) -> None:
            events.append(("index", media_type, media_id))
        return store

    def ui_event(type: str, action: str = "update", payload: Any = None) -> None:
        if type != "jobs":
            harness.ui_events.append((type, action, payload))

    def fake_sync(self: Any, **kwargs: Any) -> None:
        events.append(("sync", os.path.basename(kwargs["srt_path"])))
        self.sync_result = {"sync_was_successful": True}

    def fake_translate(self: Any, text: str, **unused_kwargs: Any) -> str:
        harness.translated_lines += 1
        return f"FR {text}"

    def fake_notify(self: Any, title: str | None = None, body: str | None = None, **unused_kwargs: Any) -> bool:
        events.append(("apprise", body))
        return True

    def fake_post(url: str, json: dict | None = None, **unused_kwargs: Any) -> SimpleNamespace:
        name = (json or {}).get("name")
        events.append(("arr", name, (json or {}).get("seriesId", (json or {}).get("movieId"))))
        return SimpleNamespace(status_code=201)

    def fake_get(url: str, **unused_kwargs: Any) -> SimpleNamespace:
        params = parse_qs(urlsplit(url).query)
        if "subtitle_path" in params:
            events.append(("webhook", params["media_type"][0], os.path.basename(params["subtitle_path"][0])))
        else:
            events.append(("http-get", url))
        return SimpleNamespace(status_code=200)

    real_run = subprocess.run

    def fake_run(command: list, *args: Any, **kwargs: Any) -> Any:
        if "-show_streams" in command:
            events.append(("ffprobe",))
            stream = {"index": 2, "codec_name": "subrip", "codec_type": "subtitle", "tags": {"language": "eng"},
                      "disposition": {"default": 0, "forced": 0, "hearing_impaired": 0}}
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps({"streams": [stream]}).encode())
        if "-c:s" in command:
            Path(command[-1]).write_text(SRT, encoding="utf-8")
            events.append(("ffmpeg", os.path.basename(command[-1])))
            return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")
        return real_run(command, *args, **kwargs)

    _replace_functions(monkeypatch, {
        ("subtitles.utils", "get_video"): get_video,
        ("subtitles.pool", "_get_pool"): lambda media_type, profile_id=None: SimpleNamespace(providers=[PROVIDER]),
        ("subtitles.pool", "_update_pool"): lambda media_type, profile_id=None: False,
        ("subliminal_patch.core_persistent", "download_best_subtitles"): download_best_subtitles,
        ("subliminal_patch.core", "save_subtitles"): save_subtitles,
        ("subtitles.indexer.series", "store_subtitles"): indexer("series"),
        ("subtitles.indexer.movies", "store_subtitles_movie"): indexer("movie"),
        ("subtitles.indexer.sports", "store_subtitles_sports"): indexer("sports"),
        ("app.event_handler", "event_stream"): ui_event,
        ("plex.operations", "plex_refresh_item"):
            lambda imdb_id, is_movie, **kwargs: events.append(("plex", imdb_id, is_movie)),
        ("plex.operations", "plex_set_episode_added_date_now"): lambda metadata: events.append(("plex-added",)),
        ("plex.operations", "plex_set_movie_added_date_now"): lambda metadata: events.append(("plex-added",)),
        ("jellyfin.operations", "jellyfin_refresh_item"):
            lambda imdb_id, is_movie, **kwargs: events.append(("jellyfin", imdb_id, is_movie)),
        ("sportarr.media_refresh", "refresh_sports_media_servers"):
            lambda video_path: events.append(("media-refresh", os.path.basename(video_path))),
        ("utilities.binaries", "get_binary"): lambda name: name,
    })

    monkeypatch.setattr(SubSyncer, "sync", fake_sync)
    monkeypatch.setattr(GoogleTranslator, "translate", fake_translate)
    monkeypatch.setattr(apprise.Apprise, "notify", fake_notify)
    monkeypatch.setattr(requests, "post", fake_post)
    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kwargs: FakePopen(harness, args, **kwargs))
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(event_tracker, "track_subtitles", lambda **kwargs: None)
    monkeypatch.setattr(subliminal.region.backend, "sync", lambda: None)
    for attribute in ("path_mapping_series", "path_mapping_movies", "path_mapping_sports"):
        monkeypatch.setattr(path_mappings, attribute, [])

    # A private, empty jobs queue: the queued sync job is inspected and run by the test itself.
    for attribute in ("jobs_pending_queue", "jobs_running_queue"):
        monkeypatch.setattr(jobs_queue, attribute, deque())
    for attribute in ("jobs_failed_queue", "jobs_canceled_queue", "jobs_completed_queue"):
        monkeypatch.setattr(jobs_queue, attribute, deque(maxlen=10))


def _default_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    _set(monkeypatch, {
        "general.use_postprocessing": True,
        "general.postprocessing_cmd": POSTPROCESSING_CMD,
        "general.use_postprocessing_threshold": False,
        "general.postprocessing_threshold": 90,
        "general.use_postprocessing_threshold_movie": False,
        "general.postprocessing_threshold_movie": 70,
        "general.use_plex": True,
        "general.use_jellyfin": True,
        "general.use_external_webhook": True,
        "general.external_webhook_url": "http://webhook.test/hook",
        "general.external_webhook_username": "",
        "general.external_webhook_password": "",
        "general.enhanced_notifications": False,
        "general.use_sonarr": False,
        "general.use_radarr": False,
        "general.single_language": False,
        "general.chmod_enabled": False,
        "general.subzero_mods": "",
        "general.utf8_encode": True,
        "general.use_m49_language_tag": False,
        "general.subfolder": "current",
        "general.subfolder_custom": "",
        "plex.update_series_library": True,
        "plex.update_movie_library": True,
        "plex.set_episode_added": False,
        "plex.set_movie_added": False,
        "jellyfin.update_series_library": True,
        "jellyfin.update_movie_library": True,
        "subsync.use_subsync": False,
        "subsync.engine": "ffsubsync",
        "subsync.use_subsync_threshold": False,
        "subsync.subsync_threshold": 90,
        "subsync.use_subsync_movie_threshold": False,
        "subsync.subsync_movie_threshold": 70,
        "subsync.checker.blacklisted_providers": [],
        "translator.translate_fallback_enabled": False,
        "translator.translate_fallback_source_language": "en",
        "translator.translator_type": "google_translate",
        "translator.default_score": 50,
        "embeddedsubtitles.prefer_embedded": False,
    })


@pytest.fixture
def harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Harness:
    """Fake boundaries, settings and a fresh database, restored after the test."""
    import app.database as app_database

    for module_name in _PRELOADED_MODULES:
        importlib.import_module(module_name)

    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False},
                           isolation_level="AUTOCOMMIT")
    app_database.metadata.create_all(engine)
    instance = Harness(tmp_path, engine, monkeypatch)

    @event.listens_for(engine, "before_cursor_execute")
    def record_history(connection: Any, cursor: Any, statement: str, *unused_args: Any) -> None:
        match = re.match(r"\s*INSERT INTO (table_history\w*)", statement)
        if match:
            instance.events.append(("history", match.group(1)))

    # Every module shares the same scoped session object; point it at the test database.
    monkeypatch.setattr(app_database.database, "registry",
                        ScopedRegistry(sessionmaker(bind=engine), lambda: "test"))
    app_database.update_profile_id_list.invalidate()

    _default_settings(monkeypatch)
    _restore_wanted_statements(monkeypatch)
    _install_boundaries(instance, monkeypatch)
    _seed(instance)
    try:
        yield instance
    finally:
        app_database.update_profile_id_list.invalidate()
        engine.dispose()


def _manual_item_search(media_type: str, language: str = "en") -> Any:
    """Run the per-item search job (Search button of one episode, movie or sports event)."""
    if media_type == "series":
        from subtitles.mass_download.series import episode_download_specific_subtitles
        return episode_download_specific_subtitles(SERIES_ID, EPISODE_ID, language, "False", "False", job_id=JOB_ID)
    if media_type == "sports":
        from subtitles.mass_download.sports import sports_event_download_specific_subtitles
        return sports_event_download_specific_subtitles(LEAGUE_ID, EVENT_ID, language, "False", "False",
                                                        job_id=JOB_ID)
    from subtitles.mass_download.movies import movie_download_specific_subtitles
    return movie_download_specific_subtitles(RADARR_ID, language, "False", "False", job_id=JOB_ID)


def _scheduled_search(harness: Harness, media_type: str, language: str = "en") -> Any:
    """Run the scheduled wanted search for one item, with a missing language that is due."""
    from app.database import TableEpisodesSubtitles, TableMissingSubtitles, TableMoviesSubtitles, \
        TableSportsEventsSubtitles

    media_id = {"series": EPISODE_ID, "movie": RADARR_ID, "sports": EVENT_ID}[media_type]
    # One complete indexed embedded track keeps the wanted search from rebuilding the indexed state first.
    indexed = {
        "series": (TableEpisodesSubtitles, {"sonarrEpisodeId": EPISODE_ID, "sonarrSeriesId": SERIES_ID}),
        "movie": (TableMoviesSubtitles, {"radarrId": RADARR_ID}),
        "sports": (TableSportsEventsSubtitles, {"sportsEventId": EVENT_ID, "sportarrLeagueId": LEAGUE_ID}),
    }[media_type]
    with harness.engine.begin() as connection:
        connection.execute(insert(indexed[0]).values(language="de", hi=False, forced=False, path=None,
                                                     embedded_track_id=5, **indexed[1]))
        connection.execute(insert(TableMissingSubtitles).values(media_type=media_type, media_id=media_id,
                                                                language=language))

    if media_type == "series":
        from subtitles.wanted.series import wanted_download_subtitles
        return wanted_download_subtitles(EPISODE_ID, job_id=JOB_ID, providers_list=[PROVIDER])
    if media_type == "sports":
        from subtitles.wanted.sports import wanted_download_subtitles_sports
        return wanted_download_subtitles_sports(EVENT_ID, job_id=JOB_ID, providers_list=[PROVIDER])
    from subtitles.wanted.movies import wanted_download_subtitles_movie
    return wanted_download_subtitles_movie(RADARR_ID, job_id=JOB_ID, providers_list=[PROVIDER])


def _search(harness: Harness, caller: str, media_type: str, language: str = "en") -> Any:
    if caller == "manual_item":
        return _manual_item_search(media_type, language)
    return _scheduled_search(harness, media_type, language)


def _subtitle_name(harness: Harness, media_type: str, code2: str) -> str:
    return f"{Path(harness.videos[media_type]).stem}.{code2}.srt"


def _apprise_body(media_type: str, message: str) -> str:
    title = {"series": "Show (2020) - S01E02 - Pilot", "movie": "Movie (2024)", "sports": "League - Final"}
    return f"{title[media_type]} : {message}"


def _refresh_calls(harness: Harness, media_type: str, code2: str = "en") -> list[tuple]:
    """Arr rescan, media servers and external webhook calls that follow a downloaded subtitle."""
    subtitle = _subtitle_name(harness, media_type, code2)
    if media_type == "series":
        return [("arr", "RescanSeries", SERIES_ID), ("plex", "tt1", False), ("jellyfin", "tt1", False),
                ("webhook", "series", subtitle)]
    if media_type == "movie":
        return [("arr", "RescanMovie", RADARR_ID), ("plex", "tt7", True), ("jellyfin", "tt7", True),
                ("webhook", "movie", subtitle)]
    return [("media-refresh", os.path.basename(harness.videos["sports"])), ("webhook", "sports", subtitle)]


def _recorded_calls(harness: Harness, media_type: str, score: int) -> list[tuple]:
    """Indexing, history and Apprise calls that follow a downloaded subtitle."""
    media_id = {"series": EPISODE_ID, "movie": RADARR_ID, "sports": EVENT_ID}[media_type]
    percent = round(score * 100 / MAX_SCORE[media_type], 2)
    message = f"English subtitles downloaded from {PROVIDER} with a score of {percent}%."
    return [("index", media_type, media_id), ("history", HISTORY_TABLE[media_type]),
            ("apprise", _apprise_body(media_type, message))]


def _download_ui_events(caller: str, media_type: str) -> Counter:
    """UI events sent for one downloaded subtitle (the jobs updates are left out)."""
    if media_type == "series":
        events = [("series", "update", SERIES_ID), ("episode-history", "update", None),
                  ("episode-wanted", "delete", EPISODE_ID), ("episode-history", "update", None)]
        if caller == "scheduled":
            events += [("series", "update", SERIES_ID), ("episode-wanted", "delete", EPISODE_ID)]
    elif media_type == "movie":
        events = [("movie-history", "update", None), ("movie-wanted", "delete", RADARR_ID),
                  ("movie-history", "update", None)]
        if caller == "scheduled":
            events += [("movie-wanted", "delete", RADARR_ID)]
    else:
        events = [("sports-event-history", "update", None), ("sports-event-wanted", "delete", EVENT_ID),
                  ("sports-event-history", "update", None)]
        if caller == "scheduled":
            events += [("sports-league", "update", LEAGUE_ID), ("sports-event-wanted", "delete", EVENT_ID)]
    return Counter(events)


MEDIA_TYPES = ["series", "movie", "sports"]
CALLERS = ["manual_item", "scheduled"]


@pytest.mark.parametrize("caller", CALLERS)
@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_without_sync_the_command_runs_then_indexing_history_and_apprise_then_the_refresh(
        harness: Harness, media_type: str, caller: str) -> None:
    # With sync disabled, process_subtitle runs the command inline, before the caller indexes the file, writes
    # history and sends the Apprise notification. The arr / media server / webhook refresh follows the recording
    # (record, then publish: gap fix G7).
    score = MAX_SCORE[media_type] * 90 // 100
    harness.offer("eng", score)

    _search(harness, caller, media_type)

    subtitle = _subtitle_name(harness, media_type, "en")
    assert harness.events == (
        [("provider", "eng"), ("save", subtitle), ("command", subtitle, "90.0")]
        + _recorded_calls(harness, media_type, score)
        + _refresh_calls(harness, media_type)
    )
    assert harness.pending_jobs() == []
    assert Counter(harness.ui_events) == _download_ui_events(caller, media_type)


@pytest.mark.parametrize("caller", CALLERS)
@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_with_sync_history_and_apprise_happen_first_and_a_sync_job_runs_command_then_refresh(
        harness: Harness, media_type: str, caller: str) -> None:
    # Sync never runs inline: it is queued as its own job (no job id passed). Indexing, history and Apprise happen
    # right away, while the command and the arr / media server / webhook refresh wait for the sync job callback.
    _set(harness.monkeypatch, {"subsync.use_subsync": True})
    score = MAX_SCORE[media_type] * 90 // 100
    harness.offer("eng", score)

    _search(harness, caller, media_type)

    subtitle = _subtitle_name(harness, media_type, "en")
    assert harness.events == [("provider", "eng"), ("save", subtitle)] + _recorded_calls(harness, media_type, score)
    assert Counter(harness.ui_events) == _download_ui_events(caller, media_type)

    pending = harness.pending_jobs()
    subtitle_path = os.path.join(os.path.dirname(harness.videos[media_type]), subtitle)
    assert [job.job_name for job in pending] == [f"Syncing {subtitle_path}"]
    assert pending[0].is_sync is True
    assert pending[0].kwargs.get("job_id") is None
    assert callable(pending[0].kwargs["callback"])

    harness.events.clear()
    ran = harness.run_pending_jobs()

    assert [job.status for job in ran] == ["completed"]
    assert harness.events == ([("sync", subtitle), ("command", subtitle, "90.0")]
                              + _refresh_calls(harness, media_type))
    assert harness.pending_jobs() == []


THRESHOLD_CASES = [
    # (percent of the maximum score, sync runs, command runs). Both thresholds are 90 for episodes and sports and
    # 70 for movies: sync runs when the score is <= its threshold, the command only when it is < its threshold.
    ("below", True, True),
    ("equal", True, False),
    ("above", False, False),
]
_THRESHOLD_PERCENT = {"series": {"below": 80, "equal": 90, "above": 95},
                      "sports": {"below": 80, "equal": 90, "above": 95},
                      "movie": {"below": 60, "equal": 70, "above": 80}}


@pytest.mark.parametrize("position, sync_runs, command_runs", THRESHOLD_CASES)
@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_sync_threshold_is_inclusive_and_command_threshold_is_exclusive(
        harness: Harness, media_type: str, position: str, sync_runs: bool, command_runs: bool) -> None:
    # Sports events use the episode thresholds: at exactly 90% a sports subtitle is synced (it would not be with
    # the movie threshold of 70) and a movie at exactly 70% gets no command (it would with the episode one of 90).
    _set(harness.monkeypatch, {
        "subsync.use_subsync": True,
        "subsync.use_subsync_threshold": True,
        "subsync.use_subsync_movie_threshold": True,
        "general.use_postprocessing_threshold": True,
        "general.use_postprocessing_threshold_movie": True,
    })
    percent = _THRESHOLD_PERCENT[media_type][position]
    score = MAX_SCORE[media_type] * percent // 100
    harness.offer("eng", score)

    _manual_item_search(media_type)

    # The sync job is queued whatever the score: the threshold is only checked inside the job.
    assert [job.is_sync for job in harness.pending_jobs()] == [True]
    harness.events.clear()
    harness.run_pending_jobs()

    subtitle = _subtitle_name(harness, media_type, "en")
    expected = []
    if sync_runs:
        expected.append(("sync", subtitle))
    if command_runs:
        expected.append(("command", subtitle, str(float(percent))))
    assert harness.events == expected + _refresh_calls(harness, media_type)


def test_command_threshold_without_sync_is_exclusive(harness: Harness) -> None:
    # Without sync the command runs inline, with the same strict comparison.
    _set(harness.monkeypatch, {"general.use_postprocessing_threshold": True})
    harness.offer("eng", 324)  # exactly 90%

    _manual_item_search("series")

    assert "command" not in harness.kinds()
    assert harness.kinds()[:2] == ["provider", "save"]
    assert ("arr", "RescanSeries", SERIES_ID) in harness.events


@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_history_row_of_a_downloaded_subtitle(harness: Harness, media_type: str) -> None:
    score = MAX_SCORE[media_type] * 90 // 100
    harness.offer("eng", score)

    _manual_item_search(media_type)

    rows = harness.history_rows(media_type)
    assert len(rows) == 1
    row = rows[0]
    subtitle = os.path.join(os.path.dirname(harness.videos[media_type]), _subtitle_name(harness, media_type, "en"))
    assert row.action == 1
    assert row.provider == PROVIDER
    assert row.score == score
    assert row.score_out_of == MAX_SCORE[media_type]
    assert row.language == "en"
    assert row.subs_id == "sub-1"
    assert row.video_path == harness.videos[media_type]
    assert row.subtitles_path == subtitle
    assert row.description == f"English subtitles downloaded from {PROVIDER} with a score of 90.0%."
    if media_type == "series":
        assert (row.sonarrSeriesId, row.sonarrEpisodeId) == (SERIES_ID, EPISODE_ID)
    elif media_type == "sports":
        assert (row.sportarrLeagueId, row.sportsEventId) == (LEAGUE_ID, EVENT_ID)
    else:
        assert row.radarrId == RADARR_ID


def _enable_everything_for_translation(harness: Harness) -> None:
    _set(harness.monkeypatch, {
        "translator.translate_fallback_enabled": True,
        "subsync.use_subsync": True,
    })


def _translation_recorded_calls(harness: Harness, media_type: str) -> list[tuple]:
    """Indexing, history and Apprise calls that follow a translation into French."""
    media_id = {"series": EPISODE_ID, "movie": RADARR_ID, "sports": EVENT_ID}[media_type]
    return [("index", media_type, media_id), ("history", HISTORY_TABLE[media_type]),
            ("apprise", _apprise_body(media_type, "English subtitles translated to French."))]


@pytest.mark.parametrize("caller", CALLERS)
@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_translated_provider_result_runs_the_final_steps_and_its_source_is_recorded_and_published(
        harness: Harness, media_type: str, caller: str) -> None:
    # Gap fix G2 (decision 16): the English source is downloaded and saved, then recorded (index, action 1 history,
    # Apprise) and published (arr, media servers, webhook) with no final step, before it is translated. The
    # translation runs the final steps: it is recorded (index, action 6 history, Apprise), then the sync job is
    # queued; the job runs the sync, the command (score 50%) and the publication of the translation.
    _enable_everything_for_translation(harness)
    score = MAX_SCORE[media_type] * 90 // 100
    harness.offer("eng", score)

    _search(harness, caller, media_type, language="fr")

    assert harness.events == (
        [("provider", "fra"), ("provider", "eng"), ("save", _subtitle_name(harness, media_type, "en"))]
        + _recorded_calls(harness, media_type, score)
        + _refresh_calls(harness, media_type)
        + _translation_recorded_calls(harness, media_type)
    )
    assert harness.translated_lines == 2
    expected_actions = {key: [] for key in MAX_SCORE}
    expected_actions[media_type] = [1, 6]
    assert harness.all_history_actions() == expected_actions

    translated = _subtitle_name(harness, media_type, "fr")
    pending = harness.pending_jobs()
    assert [job.job_name for job in pending] == [
        f"Syncing {os.path.join(os.path.dirname(harness.videos[media_type]), translated)}"]
    harness.events.clear()
    ran = harness.run_pending_jobs()

    assert [job.status for job in ran] == ["completed"]
    assert harness.events == ([("sync", translated), ("command", translated, "50.0")]
                              + _refresh_calls(harness, media_type, "fr"))


@pytest.mark.parametrize("canceled", [False, True], ids=["failed", "canceled"])
@pytest.mark.parametrize("caller", CALLERS)
@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_translated_provider_source_is_recorded_when_the_translation_fails(harness: Harness, media_type: str,
                                                                           caller: str, canceled: bool,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    # Decision 16: the kept source is recorded and published even if its translation then fails or is canceled.
    from deep_translator import GoogleTranslator

    from app.jobs_queue import JobCanceled

    _enable_everything_for_translation(harness)
    score = MAX_SCORE[media_type] * 90 // 100
    harness.offer("eng", score)

    def failing_translate(self: Any, text: str, **unused_kwargs: Any) -> str:
        raise JobCanceled() if canceled else ValueError("translator down")

    monkeypatch.setattr(GoogleTranslator, "translate", failing_translate)

    if canceled:
        with pytest.raises(JobCanceled):
            _search(harness, caller, media_type, language="fr")
    else:
        _search(harness, caller, media_type, language="fr")

    assert harness.events == (
        [("provider", "fra"), ("provider", "eng"), ("save", _subtitle_name(harness, media_type, "en"))]
        + _recorded_calls(harness, media_type, score)
        + _refresh_calls(harness, media_type)
    )
    assert [row.action for row in harness.history_rows(media_type)] == [1]
    assert harness.pending_jobs() == []


@pytest.mark.parametrize("media_type", MEDIA_TYPES)
def test_translator_history_row(harness: Harness, media_type: str) -> None:
    _enable_everything_for_translation(harness)
    harness.offer("eng", MAX_SCORE[media_type] * 90 // 100)

    result = _manual_item_search(media_type, language="fr")

    # Gap fix G2: both results are recorded by the per-item search, which reports them as found.
    assert result == ("", 204)
    history_event = {"series": "episode-history", "movie": "movie-history",
                     "sports": "sports-event-history"}[media_type]
    assert history_event in [event[0] for event in harness.ui_events]

    rows = harness.history_rows(media_type)
    assert [row.action for row in rows] == [1, 6]
    source, row = rows
    assert (source.provider, source.language, source.workflowId, source.workflowAttempt) == (PROVIDER, "en", None,
                                                                                             None)
    assert row.action == 6
    assert row.provider is None
    assert row.subs_id is None
    assert row.language == "fr"
    # translator.default_score (50%) of the maximum score of the media type
    assert row.score == MAX_SCORE[media_type] // 2
    assert row.score_out_of == MAX_SCORE[media_type]
    assert row.description == "English subtitles translated to French."
    assert row.video_path == harness.videos[media_type]
    assert row.subtitles_path == os.path.join(os.path.dirname(harness.videos[media_type]),
                                              _subtitle_name(harness, media_type, "fr"))
    assert row.workflowId == 65535
    assert json.loads(row.workflowAttempt) == {"id": "providers-translate", "source": "providers"}
    if media_type == "series":
        assert (row.sonarrSeriesId, row.sonarrEpisodeId) == (SERIES_ID, EPISODE_ID)
    elif media_type == "sports":
        assert (row.sportarrLeagueId, row.sportsEventId) == (LEAGUE_ID, EVENT_ID)
    else:
        assert row.radarrId == RADARR_ID


def test_translated_embedded_result_runs_the_final_steps_and_the_extraction_none_at_all(
        harness: Harness) -> None:
    # When no source is found online, the indexed embedded English track is extracted (ffprobe then ffmpeg) under
    # its normal name into a temporary folder and translated. The default workflow does not keep it (gap fix G9):
    # it is removed, with no indexing, history, Apprise, Sonarr, Plex, Jellyfin or webhook. The translated
    # result runs the final steps (gap fix G2): recorded (index, action 6 history, Apprise), then synced in its own
    # job, which runs the command and the publication.
    from app.database import TableEpisodesSubtitles

    _enable_everything_for_translation(harness)
    with harness.engine.begin() as connection:
        connection.execute(insert(TableEpisodesSubtitles).values(
            language="en", hi=False, forced=False, path=None, embedded_track_id=2, sonarrEpisodeId=EPISODE_ID,
            sonarrSeriesId=SERIES_ID))

    result = _manual_item_search("series", language="fr")

    extracted = _subtitle_name(harness, "series", "en")
    assert result == ("", 204)
    assert harness.events == [
        ("provider", "fra"),
        ("provider", "eng"),
        ("ffprobe",),
        ("ffmpeg", extracted),
    ] + _translation_recorded_calls(harness, "series")
    rows = harness.history_rows("series")
    assert [(row.action, row.language, row.score, row.workflowId) for row in rows] == [(6, "fr", 180, 65535)]
    assert json.loads(rows[0].workflowAttempt) == {"id": "embedded-translate", "source": "embedded"}
    translated = _subtitle_name(harness, "series", "fr")
    assert os.path.basename(rows[0].subtitles_path) == translated
    folder = os.path.dirname(harness.videos["series"])
    assert not os.path.exists(os.path.join(folder, extracted))
    assert not [name for name in os.listdir(folder) if ".extracted." in name]

    harness.events.clear()
    harness.run_pending_jobs()
    assert harness.events == ([("sync", translated), ("command", translated, "50.0")]
                              + _refresh_calls(harness, "series", "fr"))


def _keep_embedded_source(harness: Harness) -> None:
    # A custom translate step that keeps its source; the default workflow does not.
    import subtitles.workflows.default as default
    from subtitles.workflows.model import ScoreCondition, Transform

    harness.monkeypatch.setattr(default, "_translate", lambda step_id, keep_source=True: Transform(
        id=step_id, type="translate", max_score=ScoreCondition(), keep_source=True))


def _seed_embedded_english(harness: Harness) -> None:
    from app.database import TableEpisodesSubtitles

    with harness.engine.begin() as connection:
        connection.execute(insert(TableEpisodesSubtitles).values(
            language="en", hi=False, forced=False, path=None, embedded_track_id=2, sonarrEpisodeId=EPISODE_ID,
            sonarrSeriesId=SERIES_ID))


def test_kept_embedded_source_gets_its_normal_name_then_is_recorded_and_published(harness: Harness) -> None:
    # Gap fix G9: a translate step keeping its source keeps the extracted track as name.en.srt (no .extracted),
    # recorded (index, history action 7, Apprise) then published (Sonarr, Plex, Jellyfin, webhook), before the
    # translation. The temporary copy is removed.
    _enable_everything_for_translation(harness)
    _keep_embedded_source(harness)
    _seed_embedded_english(harness)

    result = _manual_item_search("series", language="fr")

    kept = _subtitle_name(harness, "series", "en")
    assert result == ("", 204)
    assert harness.events == [
        ("provider", "fra"),
        ("provider", "eng"),
        ("ffprobe",),
        ("ffmpeg", kept),
        ("index", "series", EPISODE_ID),
        ("history", "table_history"),
        ("apprise", _apprise_body("series", "English subtitles extracted from embedded track 2.")),
        ("arr", "RescanSeries", SERIES_ID),
        ("plex", "tt1", False),
        ("jellyfin", "tt1", False),
        ("webhook", "episode", kept),
    ] + _translation_recorded_calls(harness, "series")
    rows = harness.history_rows("series")
    assert [(row.action, row.language, row.score) for row in rows] == [(7, "en", 360), (6, "fr", 180)]
    folder = os.path.dirname(harness.videos["series"])
    assert rows[0].subtitles_path == os.path.join(folder, kept)
    assert Path(folder, kept).read_text(encoding="utf-8") == SRT
    assert not [name for name in os.listdir(folder) if ".extracted." in name]


def test_kept_embedded_source_never_replaces_an_existing_file(harness: Harness) -> None:
    # The name is taken: the existing file is kept, the extracted track is only translated, then removed.
    _enable_everything_for_translation(harness)
    _keep_embedded_source(harness)
    _seed_embedded_english(harness)
    folder = os.path.dirname(harness.videos["series"])
    existing = Path(folder, _subtitle_name(harness, "series", "en"))
    existing.write_text("existing", encoding="utf-8")

    _manual_item_search("series", language="fr")

    assert existing.read_text(encoding="utf-8") == "existing"
    # Only the translation is recorded (gap fix G2); its publication waits for the sync job.
    assert harness.events[-3:] == _translation_recorded_calls(harness, "series")
    assert not any(event[0] in ("arr", "plex", "jellyfin", "webhook") for event in harness.events)
    assert [row.action for row in harness.history_rows("series")] == [6]
