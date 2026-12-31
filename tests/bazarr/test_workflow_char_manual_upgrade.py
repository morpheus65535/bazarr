# -*- coding: utf-8 -*-
"""Characterisation tests (task C3 of the subtitle workflows plan) for manual pick, upload and upgrade.

They pin today's behaviour so that it survives the move of ``manual.py``, ``upload.py`` and ``upgrade.py`` onto the
workflow engine. Everything is asserted at boundaries only:

- provider listing and download (``list_all_subtitles``, ``download_subtitles``, ``download_best_subtitles``),
- the file written on disk by the real ``save_subtitles``,
- the job handoff (``jobs_queue.feed_jobs_pending_queue``) and the sync engine (``SubSyncer.sync``),
- the custom command process (``subprocess.Popen``),
- the translator (``translate_subtitles_file``) and the embedded extractor (``extract_embedded_subtitle``),
- Sonarr and Radarr clients, the Sports media server refresh, Plex, Jellyfin, the external webhook,
- the indexers (``store_subtitles*``), the notifications (``send_notifications*``),
- the history rows in a private in-memory database.

A boundary function is replaced in every loaded module that holds it, so a later refactor that imports it from a new
module is still covered. Sports has no manual pick (no provider search API exists for sports events), so manual pick
is pinned for episodes and movies only.
"""
from __future__ import annotations

import importlib
import json
import subprocess
import sys
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from threading import Event
from types import ModuleType, SimpleNamespace
from typing import Any, Iterator

import pytest
from sqlalchemy import create_engine, insert, select
from sqlalchemy.orm import scoped_session, sessionmaker
from sqlalchemy.pool import StaticPool
from subliminal import Episode, Movie
from subliminal_patch.score import MAX_SCORES
from subliminal_patch.subtitle import Subtitle
from subzero.language import Language

import app.database as app_database
from app.config import settings
from app.jobs_queue import jobs_queue
from utilities.path_mappings import path_mappings

import subliminal_patch.core_persistent as core_persistent
import app.get_providers as get_providers_module
import app.event_handler as event_handler
import app.notifier as notifier
import jellyfin.operations as jellyfin_operations
import plex.operations as plex_operations
import radarr.notify as radarr_notify
import sonarr.notify as sonarr_notify
import sportarr.media_refresh as sports_media_refresh
import subtitles.embedded as embedded
import subtitles.indexer.movies as movies_indexer
import subtitles.indexer.series as series_indexer
import subtitles.indexer.sports as sports_indexer
import subtitles.pool as pool_module
import subtitles.tools.subsyncer as subsyncer
import subtitles.tools.translate.main as translate_main
import subtitles.utils as subtitles_utils
import subtitles.workflows.finalize as finalize
import utilities.analytics as analytics
import utilities.autopulse_webhook as autopulse_webhook

from subtitles import manual, upgrade, upload


PROVIDER = "fakeprov"
SERIES_ID, EPISODE_ID = 1, 10
RADARR_ID = 20
LEAGUE_ID, EVENT_ID = 5, 11
PROFILE_ID = 1
SUBTITLE_TEXT = b"1\n00:00:01,000 --> 00:00:02,000\n<i>Hello there</i>\n\n2\n00:00:03,000 --> 00:00:04,000\nBye\n"
COMMAND = "notify-me {{subtitles}} {{score}} {{provider}}"


class _ProviderSubtitle(Subtitle):
    """A provider result that only knows its id, language and matches."""

    provider_name = PROVIDER

    def __init__(self, language: Language, sub_id: str, matches: set[str], score: int | None = None) -> None:
        super().__init__(language, page_link=f"https://provider.invalid/{sub_id}")
        self._sub_id = sub_id
        self.matches = set(matches)
        self.release_info = "Release.Group"
        if score is not None:
            self.score = score

    @property
    def id(self) -> str:
        return self._sub_id

    def get_matches(self, video: Any) -> set[str]:
        return set(self.matches)


class _FakePopen:
    """Records the custom command instead of running it."""

    events: list[tuple[Any, ...]] = []

    def __init__(self, args: list[str], **kwargs: Any) -> None:
        self.events.append(("command", list(args)))
        self.args = args
        self.returncode = 0

    def communicate(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
        return "", ""

    def wait(self, *args: Any, **kwargs: Any) -> int:
        return 0

    def poll(self) -> int:
        return 0


class _World:
    """Media rows, provider results and the ordered log of every boundary call."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.events: list[tuple[Any, ...]] = []
        self.jobs: list[dict[str, Any]] = []
        self.listed: list[Subtitle] = []
        self.best: dict[str, list[Subtitle]] = {}
        self.best_calls: list[dict[str, Any]] = []
        self.content = SUBTITLE_TEXT
        self.episode_path = root / "Show" / "Season 01" / "Show - S01E02.mkv"
        self.movie_path = root / "Movie (2024)" / "Movie (2024).mkv"
        self.event_path = root / "UFC" / "Season 2024" / "UFC 300.mkv"
        for path in (self.episode_path, self.movie_path, self.event_path):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")

    # media helpers

    def video_path(self, media_type: str) -> Path:
        return {"series": self.episode_path, "movie": self.movie_path, "sports": self.event_path}[media_type]

    def subtitle_path(self, media_type: str, suffix: str) -> Path:
        video = self.video_path(media_type)
        return video.with_name(video.stem + suffix)

    def kinds(self, kind: str) -> list[tuple[Any, ...]]:
        return [event for event in self.events if event[0] == kind]

    def index_of(self, kind: str) -> int:
        return next(i for i, event in enumerate(self.events) if event[0] == kind)

    def run_queued_jobs(self) -> None:
        """Run the queued jobs the way the jobs queue does: same function, same arguments, with a job id."""
        while self.jobs:
            job = self.jobs.pop(0)
            module = importlib.import_module(job["module"].removeprefix("bazarr."))
            kwargs = dict(job["kwargs"], job_id=job["id"])
            self.events.append(("job_start", job["func"]))
            getattr(module, job["func"])(**kwargs)

    def history(self, media_type: str) -> list[Any]:
        table = {"series": app_database.TableHistory, "movie": app_database.TableHistoryMovie,
                 "sports": app_database.TableHistorySports}[media_type]
        return app_database.database.execute(
            select(table.id, table.action, table.description, table.language, table.provider, table.score,
                   table.score_out_of, table.subtitles_path, table.video_path, table.upgradedFromId)
            .order_by(table.id)).all()


def _replace_everywhere(monkeypatch: pytest.MonkeyPatch, replacements: dict[int, Any]) -> None:
    """Replace each original object, keyed by id, in every loaded module that holds a reference to it."""
    for module in list(sys.modules.values()):
        if not isinstance(module, ModuleType):
            continue
        try:
            namespace = vars(module)
        except TypeError:
            continue
        for name, value in list(namespace.items()):
            replacement = replacements.get(id(value))
            if replacement is not None and value is not replacement:
                monkeypatch.setattr(module, name, replacement)


def _profile_items(languages: list[str]) -> str:
    items = [{"id": index, "language": language, "forced": "False", "hi": "False", "audio_exclude": "False"}
             for index, language in enumerate(languages, start=1)]
    return json.dumps({"groups": [{"id": 1, "items": items}]})


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[_World]:
    state = _World(tmp_path)
    _FakePopen.events = state.events

    # Private in-memory database behind the shared scoped session, so every module sees it.
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False},
                           isolation_level="AUTOCOMMIT")
    app_database.metadata.create_all(engine)
    sessions = scoped_session(sessionmaker(bind=engine))
    monkeypatch.setattr(app_database.database, "registry", sessions.registry)
    app_database.update_profile_id_list.invalidate()

    record = state.events.append

    def fake_get_video(path: str, title: str, sceneName: str | None, providers: Any = None,
                       media_type: str = "movie", media_id: int | None = None) -> Any:
        if media_type == "movie":
            video = Movie(path, title, year=2024)
            video.radarrId = RADARR_ID
        else:
            video = Episode(path, title, 1, 2, year=2024)
            if media_type == "sports":
                video.sportarrLeagueId, video.sportsEventId = LEAGUE_ID, EVENT_ID
            else:
                video.sonarrSeriesId, video.sonarrEpisodeId = SERIES_ID, EPISODE_ID
        return video

    def fake_list_all_subtitles(videos: Any, languages: Any, pool_instance: Any) -> dict[Any, list[Subtitle]]:
        record(("provider_list",))
        return {video: list(state.listed) for video in videos}

    def fake_download_subtitles(subtitles: list[Subtitle], pool_instance: Any) -> None:
        for subtitle in subtitles:
            record(("provider_download", subtitle.id))
            subtitle.content = state.content

    def fake_download_best_subtitles(videos: Any, languages: Any, pool_instance: Any, **kwargs: Any) -> dict:
        codes = sorted(language.basename for language in languages)
        state.best_calls.append(dict(kwargs, languages=codes))
        record(("provider_best", codes))
        found = []
        for code in codes:
            for subtitle in state.best.get(code, []):
                subtitle.content = state.content
                found.append(subtitle)
        return {video: found for video in videos}

    def fake_feed_jobs_pending_queue(job_name: str, module: str, func: str, args: list | None = None,
                                     kwargs: dict | None = None, **unused: Any) -> int:
        job_id = 1000 + len(state.events)
        state.jobs.append({"id": job_id, "name": job_name, "module": module, "func": func, "kwargs": kwargs or {}})
        record(("job_queued", func))
        return job_id

    def fake_sync(self: Any, *args: Any, **kwargs: Any) -> None:
        record(("sync", kwargs.get("srt_path")))

    replacements: dict[Any, Any] = {
        subtitles_utils.get_video: fake_get_video,
        pool_module._get_pool: lambda media_type, profile_id=None: SimpleNamespace(providers={PROVIDER}),
        pool_module._get_embedded_pool: lambda media_type, profile_id=None: None,
        pool_module._update_pool: lambda media_type, profile_id=None: False,
        get_providers_module.get_providers: lambda *args, **kwargs: [PROVIDER],
        core_persistent.list_all_subtitles: fake_list_all_subtitles,
        core_persistent.download_subtitles: fake_download_subtitles,
        core_persistent.download_best_subtitles: fake_download_best_subtitles,
        translate_main.translate_subtitles_file: lambda **kwargs: record(("translate", kwargs.get("to_lang"))),
        # The workflow engine translates inline (gap fix G2).
        translate_main.translate_to_file: lambda **kwargs: record(("translate", kwargs.get("to_lang"))),
        embedded.extract_embedded_subtitle: lambda **kwargs: record(("extract", kwargs.get("subtitles_id"))),
        sonarr_notify.notify_sonarr: lambda series_id: record(("arr", "sonarr", series_id)),
        radarr_notify.notify_radarr: lambda radarr_id: record(("arr", "radarr", radarr_id)),
        sports_media_refresh.refresh_sports_media_servers: lambda path: record(("sports_refresh", path)),
        plex_operations.plex_refresh_item: lambda *args, **kwargs: record(("plex_refresh",)),
        plex_operations.plex_set_episode_added_date_now: lambda *args, **kwargs: record(("plex_added",)),
        plex_operations.plex_set_movie_added_date_now: lambda *args, **kwargs: record(("plex_added",)),
        jellyfin_operations.jellyfin_refresh_item: lambda *args, **kwargs: record(("jellyfin_refresh",)),
        autopulse_webhook.call_external_webhook: lambda **kwargs: record(("webhook", kwargs.get("subtitle_path"))),
        notifier.send_notifications: lambda series_id, episode_id, message: record(
            ("notify", series_id, episode_id, message)),
        notifier.send_notifications_movie: lambda radarr_id, message: record(("notify", radarr_id, message)),
        notifier.send_notifications_sports: lambda league_id, event_id, message: record(
            ("notify", league_id, event_id, message)),
        series_indexer.store_subtitles: lambda episode_id, *args, **kwargs: record(("index", "series", episode_id)),
        movies_indexer.store_subtitles_movie: lambda radarr_id, *args, **kwargs: record(("index", "movie", radarr_id)),
        sports_indexer.store_subtitles_sports: lambda event_id, *args, **kwargs: record(
            ("index", "sports", event_id)),
        event_handler.event_stream: lambda *args, **kwargs: None,
    }
    _replace_everywhere(monkeypatch, {id(original): fake for original, fake in replacements.items()})

    monkeypatch.setattr(subsyncer.SubSyncer, "sync", fake_sync)
    monkeypatch.setattr(subprocess, "Popen", _FakePopen)
    monkeypatch.setattr(analytics.event_tracker, "track_subtitles", lambda **kwargs: None)
    monkeypatch.setattr(jobs_queue, "feed_jobs_pending_queue", fake_feed_jobs_pending_queue)
    monkeypatch.setattr(jobs_queue, "update_job_name", lambda *args, **kwargs: True)
    monkeypatch.setattr(jobs_queue, "update_job_progress", lambda *args, **kwargs: True)
    monkeypatch.setattr(jobs_queue, "get_job", lambda job_id: SimpleNamespace(cancel_event=Event()))
    monkeypatch.setattr(jobs_queue, "raise_if_cancel_requested", lambda job_id: None)
    for name in ("path_mapping_series", "path_mapping_movies", "path_mapping_sports"):
        monkeypatch.setattr(path_mappings, name, [])

    for section, values in {
        "general": {
            "single_language": False, "chmod_enabled": False, "subfolder": "current", "subfolder_custom": "",
            "use_m49_language_tag": False, "utf8_encode": True, "subzero_mods": "", "skip_hashing": True,
            "use_postprocessing": False, "postprocessing_cmd": COMMAND,
            "use_postprocessing_threshold": False, "postprocessing_threshold": 90,
            "use_postprocessing_threshold_movie": False, "postprocessing_threshold_movie": 70,
            "dont_notify_manual_actions": False, "use_plex": False, "use_jellyfin": False,
            "minimum_score": 50, "minimum_score_movie": 50, "minimum_score_sports": 50,
            "upgrade_subs": True, "upgrade_manual": False, "days_to_upgrade_subs": 7,
            "use_sonarr": True, "use_radarr": True, "use_sportarr": True,
        },
        "subsync": {
            "use_subsync": False, "engine": "ffsubsync", "use_subsync_threshold": False, "subsync_threshold": 90,
            "use_subsync_movie_threshold": False, "subsync_movie_threshold": 70,
        },
        "translator": {"translate_fallback_enabled": False, "translate_fallback_source_language": "en"},
        "embeddedsubtitles": {"prefer_embedded": False},
        "plex": {"update_series_library": False, "update_movie_library": False, "set_episode_added": False,
                 "set_movie_added": False},
        "jellyfin": {"update_series_library": False, "update_movie_library": False},
        "sonarr": {"excluded_tags": [], "only_monitored": False, "excluded_series_types": [],
                   "exclude_season_zero": False},
        "radarr": {"excluded_tags": [], "only_monitored": False},
        "sportarr": {"excluded_tags": [], "only_monitored": False, "excluded_sports": []},
    }.items():
        for key, value in values.items():
            monkeypatch.setattr(getattr(settings, section), key, value)
    monkeypatch.setattr(settings.subsync.checker, "blacklisted_providers", [])

    try:
        yield state
    finally:
        app_database.update_profile_id_list.invalidate()
        sessions.remove()
        engine.dispose()


def _seed_media(state: _World, languages: list[str]) -> None:
    """One profile, and an episode, a movie and a sports event that use it."""
    execute = app_database.database.execute
    execute(insert(app_database.TableLanguagesProfiles).values(
        profileId=PROFILE_ID, name="Profile", cutoff=None, originalFormat=0, items=_profile_items(languages),
        profileType="enhanced"))
    execute(insert(app_database.TableShows).values(
        sonarrSeriesId=SERIES_ID, title="Show", path=str(state.episode_path.parent.parent), profileId=PROFILE_ID,
        imdbId="tt0000001", tvdbId=101, tags="[]", seriesType="standard", monitored="True",
        audio_language="['English']"))
    execute(insert(app_database.TableEpisodes).values(
        sonarrEpisodeId=EPISODE_ID, sonarrSeriesId=SERIES_ID, path=str(state.episode_path), season=1, episode=2,
        title="Pilot", audio_language="['English']", monitored="True"))
    execute(insert(app_database.TableMovies).values(
        radarrId=RADARR_ID, title="Movie", year="2024", path=str(state.movie_path), tmdbId="333",
        imdbId="tt0000002", profileId=PROFILE_ID, audio_language="['English']", tags="[]", monitored="True"))
    execute(insert(app_database.TableSportsLeagues).values(
        sportarrLeagueId=LEAGUE_ID, title="UFC", path=str(state.event_path.parent.parent), profileId=PROFILE_ID,
        tags="[]", monitored="True", audio_language="['English']"))
    execute(insert(app_database.TableSportsEvents).values(
        id=EVENT_ID, sportarrEventId=300, sportarrLeagueId=LEAGUE_ID, partNumber=0, season=2024, episode=5,
        title="UFC 300", path=str(state.event_path), monitored="True", audio_language="['English']"))
    app_database.update_profile_id_list.invalidate()


# Manual pick (episodes and movies; sports has no manual pick)

MANUAL_MATCHES = {
    "series": {"series", "season", "episode", "year"},
    "movie": {"title", "year"},
}


def _manual_pick(state: _World, media_type: str, language: str = "eng") -> Any:
    """Search like the UI does, then download the first result through the job entry point."""
    path = str(state.video_path(media_type))
    state.listed = [_ProviderSubtitle(Language(language), "picked", MANUAL_MATCHES[media_type])]
    results = manual.manual_search(path, PROFILE_ID, {PROVIDER}, None,
                                   "Show" if media_type == "series" else "Movie", media_type,
                                   media_id=EPISODE_ID if media_type == "series" else RADARR_ID)
    assert len(results) == 1
    pick = results[0]
    if media_type == "series":
        response = manual.episode_manually_download_specific_subtitle(
            sonarr_series_id=SERIES_ID, sonarr_episode_id=EPISODE_ID, hi="False", forced="False",
            use_original_format="False", selected_provider=PROVIDER, subtitle=pick["subtitle"], job_id=1)
    else:
        response = manual.movie_manually_download_specific_subtitle(
            radarr_id=RADARR_ID, hi="False", forced="False", use_original_format="False",
            selected_provider=PROVIDER, subtitle=pick["subtitle"], job_id=1)
    assert response == ("", 204)
    return pick


@pytest.mark.parametrize("media_type", ["series", "movie"])
def test_manual_pick_saves_records_then_syncs_runs_command_and_notifies_the_arr(world: _World,
                                                                                media_type: str) -> None:
    _seed_media(world, ["en"])
    settings.general.use_postprocessing = True
    settings.subsync.use_subsync = True
    settings.general.subzero_mods = "remove_tags"

    pick = _manual_pick(world, media_type)

    saved = world.subtitle_path(media_type, ".en.srt")
    # The subtitle-level mods (general.subzero_mods) are applied when the file is saved.
    assert saved.read_bytes().decode().count("<i>") == 0
    assert "Hello there" in saved.read_text()
    [row] = world.history(media_type)
    percent = pick["score"]
    assert row.action == 2
    assert row.provider == PROVIDER
    assert row.language == "en"
    assert row.subtitles_path == str(saved)
    assert row.score == pick["score_without_hash"]
    assert row.description == f"English subtitles manually downloaded from {PROVIDER} with a score of {percent}%."
    media_ids = (SERIES_ID, EPISODE_ID) if media_type == "series" else (RADARR_ID,)
    assert world.kinds("notify") == [("notify", *media_ids, row.description)]
    assert world.kinds("index") == [("index", media_type, EPISODE_ID if media_type == "series" else RADARR_ID)]
    # Sync goes to its own job; the command and the arr notification wait for it.
    assert world.kinds("job_queued") == [("job_queued", "sync_subtitles")]
    assert world.kinds("command") == [] and world.kinds("arr") == [] and world.kinds("webhook") == []
    assert world.kinds("translate") == []
    # The sync job is queued once the pick is recorded (gap fix G7).
    assert world.index_of("index") < world.index_of("notify") < world.index_of("job_queued")

    world.run_queued_jobs()

    arr = ("arr", "sonarr", SERIES_ID) if media_type == "series" else ("arr", "radarr", RADARR_ID)
    assert world.kinds("sync") == [("sync", str(saved))]
    assert world.kinds("command") == [("command", ["notify-me", str(saved), str(percent), PROVIDER])]
    assert world.kinds("arr") == [arr]
    assert world.kinds("webhook") == [("webhook", str(saved))]
    assert world.index_of("sync") < world.index_of("command") < world.index_of("arr") < world.index_of("webhook")
    # History and notification are written before the sync job starts.
    assert world.index_of("provider_download") < world.index_of("notify") < world.index_of("job_start")


@pytest.mark.parametrize("media_type", ["series", "movie"])
def test_manual_pick_applies_the_global_sync_and_command_thresholds(world: _World, media_type: str) -> None:
    _seed_media(world, ["en"])
    settings.general.use_postprocessing = True
    settings.subsync.use_subsync = True
    # Every threshold is below the score of the picked subtitle, so both steps are skipped.
    settings.general.use_postprocessing_threshold = True
    settings.general.postprocessing_threshold = 1
    settings.general.use_postprocessing_threshold_movie = True
    settings.general.postprocessing_threshold_movie = 1
    settings.subsync.use_subsync_threshold = True
    settings.subsync.subsync_threshold = 1
    settings.subsync.use_subsync_movie_threshold = True
    settings.subsync.subsync_movie_threshold = 1

    _manual_pick(world, media_type)
    world.run_queued_jobs()

    assert world.kinds("sync") == []
    assert world.kinds("command") == []
    # The notifications to the arr and the webhook still happen.
    assert len(world.kinds("arr")) == 1
    assert len(world.kinds("webhook")) == 1


@pytest.mark.parametrize("media_type", ["series", "movie"])
def test_manual_pick_without_sync_runs_command_and_notifies_inline(world: _World, media_type: str) -> None:
    _seed_media(world, ["en"])
    settings.general.use_postprocessing = True
    settings.general.dont_notify_manual_actions = True

    _manual_pick(world, media_type)

    assert world.jobs == []
    assert len(world.kinds("command")) == 1
    assert len(world.kinds("arr")) == 1
    assert world.index_of("command") < world.index_of("arr") < world.index_of("webhook")
    # Record, then publish (gap fix G7): the command precedes the indexing, the arr notification follows it.
    assert world.index_of("command") < world.index_of("index") < world.index_of("arr")
    # dont_notify_manual_actions only silences the notification, not the history row.
    assert world.kinds("notify") == []
    assert [row.action for row in world.history(media_type)] == [2]


@pytest.mark.parametrize("media_type", ["series", "movie"])
def test_manual_pick_of_the_fallback_source_language_is_never_translated(world: _World, media_type: str) -> None:
    # The profile wants French and the translation fallback translates English. The user picks English.
    _seed_media(world, ["fr"])
    settings.translator.translate_fallback_enabled = True
    settings.translator.translate_fallback_source_language = "en"

    _manual_pick(world, media_type, language="eng")

    assert world.kinds("translate") == []
    assert world.kinds("extract") == []
    assert world.subtitle_path(media_type, ".en.srt").exists()
    assert not world.subtitle_path(media_type, ".fr.srt").exists()
    assert [(row.action, row.language) for row in world.history(media_type)] == [(2, "en")]


# Upload (episodes, movies and sports)

UPLOAD_IDS: dict[str, dict[str, int]] = {
    "series": {"sonarrSeriesId": SERIES_ID, "sonarrEpisodeId": EPISODE_ID},
    "movie": {"radarrId": RADARR_ID},
    "sports": {"sportarrLeagueId": LEAGUE_ID, "sportsEventId": EVENT_ID},
}
UPLOAD_ARR = {
    "series": ("arr", "sonarr", SERIES_ID),
    "movie": ("arr", "radarr", RADARR_ID),
}


def _upload(state: _World, media_type: str, filename: str = "my upload.srt") -> None:
    response = upload.manual_upload_subtitle(
        path=str(state.video_path(media_type)), language="en", forced=False, hi=False, media_type=media_type,
        subtitle=BytesIO(SUBTITLE_TEXT), filename=filename, audio_language="['English']", job_id=1,
        **UPLOAD_IDS[media_type])
    assert response == ("", 204)


def _published(state: _World, media_type: str) -> list[tuple[Any, ...]]:
    if media_type == "sports":
        return state.kinds("sports_refresh")
    return state.kinds("arr")


def _expected_published(state: _World, media_type: str) -> list[tuple[Any, ...]]:
    if media_type == "sports":
        return [("sports_refresh", str(state.event_path))]
    return [UPLOAD_ARR[media_type]]


@pytest.mark.parametrize("media_type", ["series", "movie", "sports"])
def test_upload_runs_command_before_the_sync_job_and_ignores_the_command_threshold(world: _World,
                                                                                    media_type: str) -> None:
    _seed_media(world, ["en"])
    settings.general.use_postprocessing = True
    settings.subsync.use_subsync = True
    settings.general.subzero_mods = "remove_tags"
    # A threshold that no score can be below: the upload command must still run.
    settings.general.use_postprocessing_threshold = True
    settings.general.postprocessing_threshold = 0
    settings.general.use_postprocessing_threshold_movie = True
    settings.general.postprocessing_threshold_movie = 0

    _upload(world, media_type)

    saved = world.subtitle_path(media_type, ".en.srt")
    assert "<i>" not in saved.read_text()
    # The command ran inline with the fixed upload score of 100 and the "manual" provider, before the sync job.
    assert world.kinds("command") == [("command", ["notify-me", str(saved), "100", "manual"])]
    assert world.kinds("job_queued") == [("job_queued", "sync_subtitles")]
    assert world.index_of("command") < world.index_of("job_queued")
    # Indexing, history and notification do not wait for the sync job.
    max_score = MAX_SCORES["movie" if media_type == "movie" else "episode"]
    [row] = world.history(media_type)
    assert (row.action, row.provider, row.language, row.score, row.score_out_of) == (4, "manual", "en", max_score,
                                                                                     max_score)
    assert row.description == "English Subtitles manually uploaded."
    assert row.subtitles_path == str(saved)
    assert len(world.kinds("notify")) == 1 and world.kinds("notify")[0][-1] == "English Subtitles manually uploaded."
    assert len(world.kinds("index")) == 1
    assert _published(world, media_type) == []
    # The sync job is queued once the upload is recorded (gap fix G7).
    assert world.index_of("index") < world.index_of("notify") < world.index_of("job_queued")

    world.run_queued_jobs()

    assert world.kinds("sync") == [("sync", str(saved))]
    assert _published(world, media_type) == _expected_published(world, media_type)
    assert world.index_of("sync") < world.events.index(_published(world, media_type)[0])
    # The external webhook is part of the publication (gap fix G8). Upload never translates.
    assert world.kinds("webhook") == [("webhook", str(saved))]
    assert world.index_of("sync") < world.index_of("webhook")
    assert world.kinds("translate") == []


@pytest.mark.parametrize("media_type", ["series", "movie", "sports"])
def test_upload_syncs_with_a_score_of_100_so_an_enabled_sync_threshold_skips_it(world: _World,
                                                                                 media_type: str) -> None:
    _seed_media(world, ["en"])
    settings.subsync.use_subsync = True
    settings.subsync.use_subsync_threshold = True
    settings.subsync.subsync_threshold = 99
    settings.subsync.use_subsync_movie_threshold = True
    settings.subsync.subsync_movie_threshold = 99

    _upload(world, media_type)
    [job] = world.jobs
    assert job["kwargs"]["percent_score"] == 100
    world.run_queued_jobs()

    assert world.kinds("sync") == []
    assert _published(world, media_type) == _expected_published(world, media_type)


@pytest.mark.parametrize("media_type", ["series", "movie", "sports"])
def test_upload_sync_job_gets_the_language_with_its_modifier(world: _World, media_type: str) -> None:
    _seed_media(world, ["en"])
    settings.subsync.use_subsync = True

    response = upload.manual_upload_subtitle(
        path=str(world.video_path(media_type)), language="en", forced=False, hi=True, media_type=media_type,
        subtitle=BytesIO(SUBTITLE_TEXT), filename="my upload.srt", audio_language="['English']", job_id=1,
        **UPLOAD_IDS[media_type])

    assert response == ("", 204)
    [job] = world.jobs
    assert (job["kwargs"]["srt_lang"], job["kwargs"]["hi"], job["kwargs"]["forced"]) == ("en:hi", True, False)
    assert world.index_of("index") < world.index_of("job_queued")


@pytest.mark.parametrize("media_type", ["series", "movie", "sports"])
def test_upload_with_a_threshold_of_100_still_syncs(world: _World, media_type: str) -> None:
    _seed_media(world, ["en"])
    settings.subsync.use_subsync = True
    settings.subsync.use_subsync_threshold = True
    settings.subsync.subsync_threshold = 100
    settings.subsync.use_subsync_movie_threshold = True
    settings.subsync.subsync_movie_threshold = 100

    _upload(world, media_type)
    world.run_queued_jobs()

    assert world.kinds("sync") == [("sync", str(world.subtitle_path(media_type, ".en.srt")))]


@pytest.mark.parametrize("media_type", ["series", "movie", "sports"])
def test_upload_without_sync_publishes_inline_and_without_command_runs_nothing(world: _World,
                                                                               media_type: str) -> None:
    _seed_media(world, ["en"])

    _upload(world, media_type)

    assert world.jobs == []
    assert world.kinds("sync") == []
    assert world.kinds("command") == []
    assert _published(world, media_type) == _expected_published(world, media_type)
    # Record, then publish (gap fix G7).
    assert world.index_of("index") < world.events.index(_published(world, media_type)[0])


@pytest.mark.parametrize("sync", [False, True])
@pytest.mark.parametrize(("hi", "forced", "suffix"), [(False, False, ".en.srt"), (True, False, ".en.hi.srt"),
                                                      (False, True, ".en.forced.srt")])
@pytest.mark.parametrize("media_type", ["series", "movie", "sports"])
def test_upload_calls_the_external_webhook_once_after_recording(world: _World, monkeypatch: pytest.MonkeyPatch,
                                                                media_type: str, hi: bool, forced: bool,
                                                                suffix: str, sync: bool) -> None:
    _seed_media(world, ["en"])
    settings.subsync.use_subsync = sync
    calls: list[dict[str, Any]] = []

    def fake_webhook(**kwargs: Any) -> None:
        calls.append(kwargs)
        world.events.append(("webhook", kwargs["subtitle_path"]))

    monkeypatch.setattr(finalize, "call_external_webhook", fake_webhook)

    response = upload.manual_upload_subtitle(
        path=str(world.video_path(media_type)), language="en", forced=forced, hi=hi, media_type=media_type,
        subtitle=BytesIO(SUBTITLE_TEXT), filename="my upload.srt", audio_language="['English']", job_id=1,
        **UPLOAD_IDS[media_type])
    assert response == ("", 204)
    if sync:
        assert calls == []
        world.run_queued_jobs()

    # The language is the plain name, as for a download.
    assert calls == [{"subtitle_path": str(world.subtitle_path(media_type, suffix)),
                      "media_path": str(world.video_path(media_type)), "language": "English",
                      "media_type": media_type, "action_type": "add"}]
    assert world.index_of("index") < world.index_of("webhook")
    if sync:
        # The webhook waits for the job; a forced subtitle is not synchronized by it.
        assert world.index_of("job_start") < world.index_of("webhook")
        if not forced:
            assert world.index_of("sync") < world.index_of("webhook")


@pytest.mark.parametrize("media_type", ["series", "movie"])
def test_upload_refreshes_plex_and_jellyfin_after_the_sync_job(world: _World, media_type: str) -> None:
    # Record, then sync, then publish (gap fix G7): the Plex and Jellyfin refresh waits for the sync job, with the
    # arr notification.
    _seed_media(world, ["en"])
    settings.subsync.use_subsync = True
    settings.general.use_plex = True
    settings.general.use_jellyfin = True
    settings.plex.update_series_library = True
    settings.plex.update_movie_library = True
    settings.jellyfin.update_series_library = True
    settings.jellyfin.update_movie_library = True

    _upload(world, media_type)

    assert world.kinds("plex_refresh") == []
    assert world.kinds("jellyfin_refresh") == []
    assert _published(world, media_type) == []

    world.run_queued_jobs()

    assert len(world.kinds("plex_refresh")) == 1
    assert len(world.kinds("jellyfin_refresh")) == 1
    assert world.index_of("job_queued") < world.index_of("sync") < world.index_of("plex_refresh")
    assert world.index_of("sync") < world.index_of("jellyfin_refresh")
    assert _published(world, media_type) == _expected_published(world, media_type)


@pytest.mark.parametrize("media_type", ["series", "movie"])
def test_manual_pick_refreshes_plex_and_jellyfin_after_the_sync_job(world: _World, media_type: str) -> None:
    _seed_media(world, ["en"])
    settings.subsync.use_subsync = True
    settings.general.use_plex = True
    settings.general.use_jellyfin = True
    settings.plex.update_series_library = True
    settings.plex.update_movie_library = True
    settings.jellyfin.update_series_library = True
    settings.jellyfin.update_movie_library = True

    _manual_pick(world, media_type)
    assert world.kinds("plex_refresh") == []

    world.run_queued_jobs()

    assert len(world.kinds("plex_refresh")) == 1
    assert len(world.kinds("jellyfin_refresh")) == 1
    assert world.index_of("sync") < world.index_of("plex_refresh")


# Upgrade (episodes, movies and sports)

def _seed_upgradable(state: _World, media_type: str, language: str, old_suffix: str, score: int) -> tuple[int, Path]:
    """Index an existing subtitle file and log it as a provider download that can be upgraded."""
    old = state.subtitle_path(media_type, old_suffix)
    old.write_bytes(b"1\n00:00:01,000 --> 00:00:02,000\nOld\n")
    code2, _, flag = language.partition(":")
    execute = app_database.database.execute
    common = {"action": 1, "description": "Downloaded", "language": language, "provider": "oldprov",
              "score": score, "subs_id": "old", "subtitles_path": str(old),
              "video_path": str(state.video_path(media_type)), "timestamp": datetime.now() - timedelta(days=1)}
    index = {"language": code2, "hi": flag == "hi", "forced": flag == "forced", "path": str(old)}
    if media_type == "series":
        execute(insert(app_database.TableEpisodesSubtitles).values(
            sonarrEpisodeId=EPISODE_ID, sonarrSeriesId=SERIES_ID, **index))
        history_id = execute(insert(app_database.TableHistory).values(
            sonarrSeriesId=SERIES_ID, sonarrEpisodeId=EPISODE_ID, score_out_of=MAX_SCORES["episode"],
            **common)).inserted_primary_key[0]
    elif media_type == "movie":
        execute(insert(app_database.TableMoviesSubtitles).values(radarrId=RADARR_ID, **index))
        history_id = execute(insert(app_database.TableHistoryMovie).values(
            radarrId=RADARR_ID, score_out_of=MAX_SCORES["movie"], **common)).inserted_primary_key[0]
    else:
        execute(insert(app_database.TableSportsEventsSubtitles).values(
            sportsEventId=EVENT_ID, sportarrLeagueId=LEAGUE_ID, **index))
        history_id = execute(insert(app_database.TableHistorySports).values(
            sportarrLeagueId=LEAGUE_ID, sportsEventId=EVENT_ID, score_out_of=MAX_SCORES["episode"],
            **common)).inserted_primary_key[0]
    return history_id, old


def _run_upgrade(media_type: str) -> None:
    runner = {"series": upgrade.upgrade_episodes_subtitles, "movie": upgrade.upgrade_movies_subtitles,
              "sports": upgrade.upgrade_sports_subtitles}[media_type]
    runner(job_id=1)


UPGRADE_NEW_SCORE = {"series": 300, "movie": 150, "sports": 300}
UPGRADE_MATCHES = {"series": {"series", "season", "episode", "year"}, "movie": {"title", "year"},
                   "sports": {"series", "season", "episode", "year"}}


@pytest.mark.parametrize("media_type", ["series", "movie", "sports"])
def test_upgrade_replaces_the_old_file_and_logs_an_upgrade(world: _World, media_type: str) -> None:
    _seed_media(world, ["en"])
    settings.general.use_postprocessing = True
    # The old subtitle is HI; the profile does not require HI, so the upgrade looks for a normal one.
    history_id, old = _seed_upgradable(world, media_type, "en:hi", ".en.hi.srt", score=100)
    new_score = UPGRADE_NEW_SCORE[media_type]
    world.best = {"en": [_ProviderSubtitle(Language("eng"), "better", UPGRADE_MATCHES[media_type], new_score)]}

    _run_upgrade(media_type)

    out_of = MAX_SCORES["movie" if media_type == "movie" else "episode"]
    # One provider search, in the language being upgraded, with a minimum above the old score and no Whisper.
    [call] = world.best_calls
    assert call["languages"] == ["en"]
    assert call["min_score"] == max(100, round(50 * out_of / 100)) + 1
    assert call["fallback_allowed"] is False
    assert call["hearing_impaired"] == "don't prefer"
    new = world.subtitle_path(media_type, ".en.srt")
    assert new.exists()
    assert not old.exists()
    rows = world.history(media_type)
    assert [(row.action, row.upgradedFromId) for row in rows] == [(1, None), (3, history_id)]
    upgraded = rows[-1]
    percent = round(new_score * 100 / out_of, 2)
    assert upgraded.description == f"English subtitles upgraded from {PROVIDER} with a score of {percent}%."
    assert (upgraded.provider, upgraded.score, upgraded.language) == (PROVIDER, new_score, "en")
    assert upgraded.subtitles_path == str(new)
    assert len(world.kinds("notify")) == 1 and world.kinds("notify")[0][-1] == upgraded.description
    # The upgraded subtitle goes through the same final steps as an automatic download.
    assert world.kinds("command") == [("command", ["notify-me", str(new), str(percent), PROVIDER])]
    if media_type == "sports":
        assert world.kinds("sports_refresh") == [("sports_refresh", str(world.event_path))]
    else:
        assert world.kinds("arr") == [UPLOAD_ARR[media_type]]
    assert world.kinds("webhook") == [("webhook", str(new))]
    # Record, then publish (gap fix G7).
    published = "sports_refresh" if media_type == "sports" else "arr"
    assert world.index_of("command") < world.index_of("index") < world.index_of("notify") \
        < world.index_of(published) < world.index_of("webhook")
    assert world.kinds("translate") == [] and world.kinds("extract") == []


@pytest.mark.parametrize("media_type", ["series", "movie", "sports"])
def test_upgrade_to_the_same_path_overwrites_the_old_file(world: _World, media_type: str) -> None:
    _seed_media(world, ["en"])
    _, old = _seed_upgradable(world, media_type, "en", ".en.srt", score=100)
    world.best = {"en": [_ProviderSubtitle(Language("eng"), "better", UPGRADE_MATCHES[media_type],
                                           UPGRADE_NEW_SCORE[media_type])]}

    _run_upgrade(media_type)

    assert old.exists()
    assert "Hello there" in old.read_text()
    assert [row.action for row in world.history(media_type)] == [1, 3]


@pytest.mark.parametrize("media_type", ["series", "movie", "sports"])
def test_upgrade_never_translates_even_with_the_translation_fallback_enabled(world: _World, media_type: str) -> None:
    _seed_media(world, ["fr"])
    settings.translator.translate_fallback_enabled = True
    settings.translator.translate_fallback_source_language = "en"
    _, old = _seed_upgradable(world, media_type, "fr", ".fr.srt", score=100)
    # A provider has an English subtitle, the translation source, but no better French one.
    world.best = {"en": [_ProviderSubtitle(Language("eng"), "source", UPGRADE_MATCHES[media_type], 300)]}

    _run_upgrade(media_type)

    assert [call["languages"] for call in world.best_calls] == [["fr"]]
    assert world.kinds("translate") == []
    assert world.kinds("extract") == []
    assert old.exists()
    assert not world.subtitle_path(media_type, ".en.srt").exists()
    assert [row.action for row in world.history(media_type)] == [1]
    assert world.kinds("notify") == []


@pytest.mark.parametrize("media_type", ["series", "movie", "sports"])
def test_upgrade_that_finds_nothing_keeps_the_old_file(world: _World, media_type: str) -> None:
    _seed_media(world, ["en"])
    _, old = _seed_upgradable(world, media_type, "en:hi", ".en.hi.srt", score=100)

    _run_upgrade(media_type)

    assert len(world.best_calls) == 1
    assert old.exists()
    assert [row.action for row in world.history(media_type)] == [1]
    assert world.kinds("notify") == [] and world.kinds("index") == []
