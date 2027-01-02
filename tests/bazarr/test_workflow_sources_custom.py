# coding=utf-8
"""Sources of the custom workflows: existing, Whisper, direct embedded extraction, and their provider pools."""
import os
from types import SimpleNamespace

import pytest
from pathlib import Path
from collections.abc import Callable
from pytest_mock import MockerFixture
from fese.stream import FFprobeSubtitleStream
from subzero.language import Language

import subtitles.embedded as embedded
import subtitles.pool as pool_module
from app.jobs_queue import JobCanceled
from subtitles.tools.translate.main import TranslatedFile
from subtitles.workflows.steps.existing import blocks_download
from subtitles.workflows.steps.source_text import read_text, utf8_source
from subtitles.workflows.steps import whisper as whisper_step
from subtitles.workflows.steps.translate import source_for
from subtitles.workflows.model import (Artifact, Attempt, RunContext, ScoreCondition, Transform, WantedLanguage,
                                       Workflow)
from subtitles.workflows.steps.embedded import DirectEmbeddedSource, EmbeddedSource, source_tracks, wanted_tracks
from subtitles.workflows.steps.existing import ExistingSource
from subtitles.workflows.steps.whisper import WhisperSource

STEPS_EMBEDDED = "subtitles.workflows.steps.embedded"
WHISPER = "subtitles.workflows.steps.whisper"
EXISTING = "subtitles.workflows.steps.existing"
PROVIDERS = "subtitles.workflows.steps.providers"
TRANSLATE = "subtitles.workflows.steps.translate"

TRANSLATION = Transform(id="t", type="translate", max_score=ScoreCondition(), from_language="en")
DROP_SOURCE = Transform(id="t", type="translate", max_score=ScoreCondition(), from_language="en",
                        keep_source=False)


class _Video:
    """Hashable stand-in for the video object: download results are keyed by it."""

    radarrId = 42

    def __init__(self, path):
        self.original_path = path


def _context(path="/media/Movie.mkv", language=None, hi_mode="don't prefer", **values):
    context = dict(workflow=Workflow(id=1, name="custom"), origin="scheduled", media_type="movie", path=path,
                   job_id=9, video=_Video(path), pool="pool", min_score=50, max_score=120, translation_score=50,
                   save_mods=(), language=WantedLanguage(language or Language("fra"), "fr", hi_mode))
    context.update(values)
    return RunContext(**context)


def _stream(index, codec="subrip", language="fre", title=None, **disposition):
    tags = {"language": language}
    if title:
        tags["title"] = title
    return FFprobeSubtitleStream({"index": index, "codec_name": codec, "tags": tags, "disposition": disposition})


# --- provider pools -------------------------------------------------------------------------------------------


@pytest.fixture
def pools(mocker):
    """Isolated pool caches, with a fake pool factory recording the providers of each pool."""
    mocker.patch.object(pool_module, "_workflow_pools", {})
    mocker.patch.object(pool_module, "_whisper_pools", {})
    mocker.patch.object(pool_module, "_pools", {})
    mocker.patch.object(pool_module, "_provider_configs", return_value={})
    mocker.patch.object(pool_module, "_blacklist_for", return_value=[])
    mocker.patch.object(pool_module, "get_ban_list", return_value=None)
    mocker.patch.object(pool_module, "get_language_equals", return_value=[])
    init = mocker.patch.object(pool_module, "_init_pool",
                               side_effect=lambda media_type, profile_id=None, providers=None:
                               SimpleNamespace(providers=providers, update=mocker.Mock()))
    providers = mocker.patch.object(pool_module, "get_providers")
    return SimpleNamespace(init=init, providers=providers)


def test_workflow_pool_leaves_out_embedded_and_whisper(pools):
    pools.providers.return_value = ["opensubtitlescom", "embeddedsubtitles", "whisperai", "podnapisi"]

    pool = pool_module.get_workflow_pool("movie", 1)

    assert pool.providers == ["opensubtitlescom", "podnapisi"]
    pools.providers.return_value = ["podnapisi", "whisperai"]
    assert pool_module.get_workflow_pool("movie", 1) is pool
    pool.update.assert_called_once()
    assert pool.update.call_args.args[0] == ["podnapisi"]


def test_workflow_pool_is_none_without_other_providers(pools):
    pools.providers.return_value = ["embeddedsubtitles", "whisperai"]
    assert pool_module.get_workflow_pool("series") is None

    pools.providers.return_value = None
    assert pool_module.get_workflow_pool("series") is None
    pools.init.assert_not_called()


def test_whisper_pool_holds_only_whisper(pools):
    pools.providers.return_value = ["opensubtitlescom", "whisperai"]
    assert pool_module.get_whisper_pool("movie").providers == ["whisperai"]

    pools.providers.return_value = ["opensubtitlescom"]
    assert pool_module.get_whisper_pool("movie") is None


def test_default_pool_keeps_every_provider(pools):
    pools.providers.return_value = ["opensubtitlescom", "embeddedsubtitles", "whisperai"]

    pool_module._get_pool("movie", 1)

    assert pools.init.call_args.args == ("movie", 1)
    assert pools.init.call_args.kwargs == {}


# --- Whisper source -------------------------------------------------------------------------------------------


@pytest.fixture
def whisper(mocker):
    mocker.patch(f"{PROVIDERS}.get_target_folder", return_value=None)
    return SimpleNamespace(
        pool=mocker.patch(f"{WHISPER}.get_whisper_pool", return_value="whisper-pool"),
        download=mocker.patch(f"{WHISPER}.download_best_subtitles"),
        save=mocker.patch(f"{PROVIDERS}.save_subtitles", side_effect=lambda path, subtitles, **kwargs: subtitles),
    )


def _whisper_subtitle(alpha3="fra"):
    return SimpleNamespace(language=Language(alpha3), storage_path="/media/Movie.fr.srt", matches={"title"},
                           format="srt", mods=None, score=33, provider_name="whisperai", id="w")


def test_whisper_ignores_the_minimum_score_and_saves(whisper):
    ctx = _context()
    whisper.download.return_value = {ctx.video: [_whisper_subtitle()]}

    artifacts = WhisperSource().fetch(ctx, Attempt(id="w", source="whisper"))

    whisper.pool.assert_called_once_with("movie", None)
    whisper.download.assert_called_once_with(videos={ctx.video}, languages={Language("fra")},
                                             pool_instance="whisper-pool", min_score=0,
                                             hearing_impaired="don't prefer", use_original_format=False,
                                             fallback_allowed=False)
    assert [(a.source, a.provider, a.score, a.history_action) for a in artifacts] == \
        [("whisper", "whisperai", 33, None)]
    assert ctx.found_sources == {"w"}


def test_whisper_translating_attempt_generates_the_source_language(whisper):
    ctx = _context()
    whisper.download.return_value = {ctx.video: []}

    assert WhisperSource().fetch(ctx, Attempt(id="w", source="whisper", transforms=(TRANSLATION,))) == []

    assert whisper.download.call_args.kwargs["languages"] == {Language("eng")}
    assert ctx.found_sources == set()


def test_whisper_not_usable_is_a_miss_without_search(whisper):
    whisper.pool.return_value = None
    ctx = _context()

    assert WhisperSource().search(ctx, Attempt(id="w", source="whisper")) is None
    assert WhisperSource().fetch(ctx, Attempt(id="w", source="whisper")) == []
    whisper.download.assert_not_called()


def test_whisper_cancellation_propagates(whisper):
    whisper.download.side_effect = JobCanceled()

    with pytest.raises(JobCanceled):
        WhisperSource().fetch(_context(), Attempt(id="w", source="whisper"))


# --- existing source ------------------------------------------------------------------------------------------


def _row(path, code2="en", forced=False, hi=False, embedded_track_id=None):
    return {"path": path, "code2": code2, "forced": forced, "hi": hi, "embedded_track_id": embedded_track_id}


@pytest.fixture
def media_files(tmp_path):
    def make(name):
        path = tmp_path / name
        path.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")
        return str(path)
    return make


def test_existing_prefers_a_full_file_matching_hi(mocker, media_files):
    full_hi = media_files("Movie.en.hi.srt")
    full = media_files("Movie.en.srt")
    forced = media_files("Movie.en.forced.srt")
    rows = [_row(forced, forced=True), _row(full_hi, hi=True), _row(full), _row(None, embedded_track_id=2),
            _row(media_files("Movie.de.srt"), code2="de"), _row("/missing/Movie.en.srt")]
    get = mocker.patch(f"{EXISTING}.get_subtitles", return_value=rows)
    ctx = _context()

    artifacts = ExistingSource().fetch(ctx, Attempt(id="e", source="existing", transforms=(TRANSLATION,)))

    get.assert_called_once_with(radarr_id=42)
    assert [(a.path, a.source, a.provider, a.score, a.created_paths) for a in artifacts] == \
        [(full, "existing", None, None, [])]
    assert (artifacts[0].language.alpha3, artifacts[0].language.hi, artifacts[0].language.forced) == \
        ("eng", False, False)
    assert ctx.found_sources == {"e"}


def test_existing_forced_target_prefers_a_forced_file(mocker, media_files):
    forced = media_files("Movie.en.forced.srt")
    mocker.patch(f"{EXISTING}.get_subtitles", return_value=[_row(media_files("Movie.en.srt")),
                                                             _row(forced, forced=True)])
    ctx = _context(language=Language("fra", forced=True))

    artifact = ExistingSource().search(ctx, Attempt(id="e", source="existing", transforms=(TRANSLATION,)))

    assert artifact.path == forced and artifact.language.forced


def test_existing_never_uses_only_a_forced_file_for_a_full_target(mocker, media_files):
    mocker.patch(f"{EXISTING}.get_subtitles", return_value=[_row(media_files("Movie.en.forced.srt"), forced=True)])
    ctx = _context()

    assert ExistingSource().fetch(ctx, Attempt(id="e", source="existing", transforms=(TRANSLATION,))) == []
    assert ctx.found_sources == set()


def test_existing_never_translates_a_full_file_into_a_forced_one(mocker: MockerFixture,
                                                                 media_files: Callable[[str], str]) -> None:
    full = media_files("Movie.en.srt")
    mocker.patch(f"{EXISTING}.get_subtitles", return_value=[_row(full)])
    ctx = _context(language=Language("fra", forced=True))
    ctx.intermediates[("en", False)] = Artifact(path=full, language=Language("eng"), source="providers", provider="prov",
                                       score=90, max_score=120, subtitle=None)

    assert ExistingSource().search(ctx, Attempt(id="e", source="existing", transforms=(TRANSLATION,))) is None


def test_whisper_cannot_make_the_source_of_a_forced_subtitle(mocker: MockerFixture) -> None:
    mocker.patch.object(whisper_step, "get_whisper_pool", return_value="pool")
    download = mocker.patch.object(whisper_step, "download_best_subtitles")
    ctx = _context(language=Language("fra", forced=True))

    assert WhisperSource().search(ctx, Attempt(id="w", source="whisper", transforms=(TRANSLATION,))) is None
    download.assert_not_called()


def test_translation_source_follows_the_forced_flag() -> None:
    assert source_for(Language("eng"), Language("fra", forced=True)).forced
    assert not source_for(Language("eng"), Language("fra")).forced


@pytest.mark.parametrize("name, content, blocks", [
    ("Movie.en.srt", b"\x00\x01\x02 not a subtitle", True),
    ("Movie.en.sub", b"\x00\x00\x01\xba\x44\x00", False),
])
def test_an_unreadable_file_is_no_source_and_is_not_overwritten(mocker: MockerFixture, tmp_path: Path, name: str,
                                                                 content: bytes, blocks: bool) -> None:
    path = tmp_path / name
    path.write_bytes(content)
    mocker.patch(f"{EXISTING}.get_subtitles", return_value=[_row(str(path))])
    ctx = _context()
    attempt = Attempt(id="e", source="providers", transforms=(TRANSLATION,))

    assert ExistingSource().search(ctx, attempt) is None
    assert blocks_download(ctx, attempt) is blocks


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "cp1252", "utf-16"])
def test_a_source_in_any_encoding_is_given_to_the_translator_as_utf8(tmp_path: Path, encoding: str) -> None:
    content = "1\n00:00:01,000 --> 00:00:02,000\nCafé déjà vu\n"
    path = tmp_path / "Movie.en.srt"
    path.write_bytes(content.encode(encoding))
    original = path.read_bytes()

    assert read_text(str(path), Language("eng")) is not None
    with utf8_source(str(path), Language("eng")) as source:
        assert Path(source).name == path.name
        assert "Café déjà vu" in Path(source).read_text(encoding="utf-8-sig")
        assert (source == str(path)) is encoding.startswith("utf-8")

    assert path.read_bytes() == original
    assert Path(source).exists() is encoding.startswith("utf-8")


def test_existing_reuses_an_intermediate_of_the_run_without_owning_it(mocker, media_files):
    get = mocker.patch(f"{EXISTING}.get_subtitles")
    path = media_files("Movie.en.srt")
    ctx = _context()
    ctx.intermediates[("en", False)] = Artifact(path=path, language=Language("eng"), source="providers", provider="prov",
                                       score=90, max_score=120, subtitle=None, created_paths=[path])

    artifact = ExistingSource().search(ctx, Attempt(id="e", source="existing", transforms=(TRANSLATION,)))

    assert (artifact.path, artifact.source, artifact.created_paths) == (path, "existing", [])
    assert ctx.intermediates[("en", False)].created_paths == [path]
    get.assert_not_called()


def test_existing_needs_a_translation_and_another_language(mocker):
    get = mocker.patch(f"{EXISTING}.get_subtitles")

    assert ExistingSource().fetch(_context(), Attempt(id="e", source="existing")) == []
    same = Transform(id="t", type="translate", max_score=ScoreCondition(), from_language="fr")
    assert ExistingSource().fetch(_context(), Attempt(id="e", source="existing", transforms=(same,))) == []
    get.assert_not_called()


def test_existing_series_and_sports_read_their_own_rows(mocker):
    episodes = mocker.patch(f"{EXISTING}.get_subtitles", return_value=[])
    sports = mocker.patch(f"{EXISTING}.get_sports_subtitles", return_value=[])
    attempt = Attempt(id="e", source="existing", transforms=(TRANSLATION,))

    ExistingSource().fetch(_context(media_type="series", video=SimpleNamespace(sonarrEpisodeId=5)), attempt)
    ExistingSource().fetch(_context(media_type="sports", video=SimpleNamespace(sportsEventId=6)), attempt)

    episodes.assert_called_once_with(sonarr_episode_id=5)
    sports.assert_called_once_with(sports_event_id=6)


# --- reading the tracks of the video file ---------------------------------------------------------------------


@pytest.fixture
def video_file(tmp_path, monkeypatch):
    """A video file whose ffprobe streams are ``state.streams``, with ffmpeg writing the output file."""
    video = tmp_path / "Movie.mkv"
    video.write_bytes(b"")
    state = SimpleNamespace(path=str(video), folder=tmp_path, streams=[], commands=[])

    def run(command, **kwargs):
        state.commands.append(command)
        with open(command[-1], "w") as output:
            output.write("1\n00:00:01,000 --> 00:00:02,000\nBonjour\n")
        return SimpleNamespace(stderr=b"")

    monkeypatch.setattr(embedded, "get_binary", lambda name: name)
    monkeypatch.setattr(embedded.container, "FFPROBE_PATH", "ffprobe")
    monkeypatch.setattr(embedded.container, "FFMPEG_PATH", "ffmpeg")
    monkeypatch.setattr(embedded, "FFprobeVideoContainer",
                        lambda path: SimpleNamespace(get_subtitles=lambda: state.streams))
    monkeypatch.setattr(embedded.subprocess, "run", run)
    monkeypatch.setattr(embedded, "set_chmod", lambda path: None)
    monkeypatch.setattr(embedded, "get_target_folder", lambda path: None)
    monkeypatch.setattr(embedded.settings.general, "use_m49_language_tag", False)
    return state


def test_read_text_tracks_keeps_text_tracks_with_their_flags(video_file):
    video_file.streams = [_stream(2, title="SDH"), _stream(3, codec="hdmv_pgs_subtitle"),
                          _stream(4, codec="ass", language="eng", forced=1), _stream(5, default=1)]

    tracks = embedded.read_text_tracks(video_file.path)

    assert [(t.index, t.codec, t.language.alpha3, t.language.hi, t.language.forced, t.default) for t in tracks] == \
        [(2, "subrip", "fra", True, False, False), (4, "ass", "eng", False, True, False),
         (5, "subrip", "fra", False, False, True)]
    assert isinstance(tracks[0].language, Language)


def test_read_text_tracks_missing_file(tmp_path):
    with pytest.raises(OSError):
        embedded.read_text_tracks(str(tmp_path / "missing.mkv"))


def _track(index, alpha3="fra", hi=False, forced=False, default=False, title=None):
    return embedded.VideoTrack(index=index, language=Language(alpha3, hi=hi, forced=forced), codec="subrip",
                               default=default, title=title)


def test_wanted_tracks_follow_language_forced_and_hi_mode():
    tracks = [_track(1, hi=True), _track(2, default=True), _track(3), _track(4, forced=True),
              _track(5, alpha3="eng"), _track(6, title="Director's Commentary")]

    assert [t.index for t in wanted_tracks(tracks, Language("fra"), "don't prefer")] == [2, 3, 1]
    assert [t.index for t in wanted_tracks(tracks, Language("fra", hi=True), "force HI")] == [1]
    assert [t.index for t in wanted_tracks(tracks, Language("fra"), "force non-HI")] == [2, 3]
    assert [t.index for t in wanted_tracks(tracks, Language("fra", forced=True), "don't prefer")] == [4]
    assert wanted_tracks(tracks, Language("por", "BR"), "don't prefer") == []


def test_source_tracks_use_forced_only_for_a_forced_target():
    tracks = [_track(1, alpha3="eng", forced=True), _track(2, alpha3="eng"), _track(3)]

    assert [t.index for t in source_tracks(tracks, Language("eng"), Language("fra"))] == [2]
    assert [t.index for t in source_tracks(tracks, Language("eng"), Language("fra", forced=True))] == [1]


# --- direct embedded source -----------------------------------------------------------------------------------


def test_direct_extraction_writes_the_normal_name_as_the_result(video_file, mocker):
    video_file.streams = [_stream(2), _stream(3, codec="ass", language="eng")]
    provider_pool = mocker.patch(f"{STEPS_EMBEDDED}._get_embedded_pool")
    ctx = _context(path=video_file.path)

    artifacts = DirectEmbeddedSource().fetch(ctx, Attempt(id="x", source="embedded"))

    expected = os.path.join(str(video_file.folder), "Movie.fr.srt")
    assert [(a.path, a.source, a.provider, a.score, a.max_score, a.history_action, a.created_paths)
            for a in artifacts] == [(expected, "embedded", None, 120, 120, 7, [expected])]
    assert artifacts[0].description == "French subtitles extracted from embedded track 2."
    assert video_file.commands[0][:2] == ["ffmpeg", "-n"]
    assert ctx.found_sources == {"x"}
    provider_pool.assert_not_called()


def test_direct_extraction_never_replaces_an_existing_file(video_file):
    video_file.streams = [_stream(2)]
    existing = video_file.folder / "Movie.fr.srt"
    existing.write_text("mine")
    ctx = _context(path=video_file.path)

    assert DirectEmbeddedSource().fetch(ctx, Attempt(id="x", source="embedded")) == []

    assert existing.read_text() == "mine"
    assert video_file.commands == []
    assert ctx.found_sources == {"x"}


def test_direct_extraction_without_matching_track_is_a_miss(video_file):
    video_file.streams = [_stream(2, language="eng")]
    ctx = _context(path=video_file.path)

    assert DirectEmbeddedSource().fetch(ctx, Attempt(id="x", source="embedded")) == []
    assert ctx.found_sources == set()


def test_direct_extraction_failure_is_logged_not_raised(video_file, monkeypatch):
    video_file.streams = [_stream(2)]
    monkeypatch.setattr(embedded.subprocess, "run",
                        lambda command, **kwargs: (_ for _ in ()).throw(OSError("disk full")))

    assert DirectEmbeddedSource().fetch(_context(path=video_file.path), Attempt(id="x", source="embedded")) == []


@pytest.fixture
def translator(mocker):
    """Fake translator writing the translation next to the media, recording the source it was given."""
    calls = []

    def translate(**kwargs):
        calls.append(dict(kwargs, source_exists=os.path.isfile(kwargs["source_srt_file"])))
        path = os.path.join(os.path.dirname(kwargs["video_path"]), "Movie.fr.srt")
        with open(path, "w") as output:
            output.write("traduit")
        return TranslatedFile(path=path, history=SimpleNamespace(message="English subtitles translated to French."))

    mocker.patch(f"{TRANSLATE}.translate_to_file", side_effect=translate)
    return calls


def test_translation_source_is_extracted_to_a_temporary_folder_and_removed(video_file, translator, mocker):
    video_file.streams = [_stream(2, language="eng"), _stream(3)]
    keep = mocker.patch("subtitles.embedded.keep_extracted_track")
    ctx = _context(path=video_file.path)

    artifacts = DirectEmbeddedSource().fetch(ctx, Attempt(id="x", source="embedded", transforms=(DROP_SOURCE,)))

    assert [(a.path, a.history_action, a.source) for a in artifacts] == \
        [(os.path.join(str(video_file.folder), "Movie.fr.srt"), 6, "embedded")]
    source = translator[0]["source_srt_file"]
    assert translator[0]["source_exists"] and os.path.basename(source) == "Movie.en.srt"
    assert os.path.dirname(source) != str(video_file.folder)
    assert not os.path.exists(os.path.dirname(source))
    assert not (video_file.folder / "Movie.en.srt").exists()
    assert sorted(os.listdir(video_file.folder)) == ["Movie.fr.srt", "Movie.mkv"]
    keep.assert_not_called()
    assert ctx.found_sources == {"x"}


def test_kept_translation_source_is_recorded_before_translating(video_file, translator, mocker):
    video_file.streams = [_stream(2, language="eng")]
    order = []
    record = SimpleNamespace(language="en", forced=False, hi=False)
    track_record = mocker.patch("subtitles.embedded.video_track_record", return_value=record)
    keep = mocker.patch("subtitles.embedded.keep_extracted_track",
                        side_effect=lambda track, job_id: order.append(("keep", track)) or "/kept/Movie.en.srt")
    mocker.patch(f"{TRANSLATE}.translate_to_file",
                 side_effect=lambda **kwargs: order.append(("translate", None)) or None)
    ctx = _context(path=video_file.path)

    assert DirectEmbeddedSource().fetch(ctx, Attempt(id="x", source="embedded", transforms=(TRANSLATION,))) == []

    track_record.assert_called_once_with("movie", 42, 2, "en", False, False)
    assert [step for step, _ in order] == ["keep", "translate"]
    kept = order[0][1]
    assert (kept.media_type, kept.record, kept.video_path, kept.media_id) == ("movie", record, video_file.path, 42)
    assert keep.call_args.args[1] == 9
    # Removed even though the translation failed.
    assert not os.path.exists(os.path.dirname(kept.path))


def test_translation_source_removed_when_canceled(video_file, mocker):
    video_file.streams = [_stream(2, language="eng")]
    seen = []

    def cancel(**kwargs):
        seen.append(kwargs["source_srt_file"])
        raise JobCanceled()

    mocker.patch(f"{TRANSLATE}.translate_to_file", side_effect=cancel)

    with pytest.raises(JobCanceled):
        DirectEmbeddedSource().fetch(_context(path=video_file.path),
                                     Attempt(id="x", source="embedded", transforms=(DROP_SOURCE,)))
    assert not os.path.exists(os.path.dirname(seen[0]))


def test_extract_source_failure_leaves_nothing(video_file, monkeypatch):
    import tempfile
    video_file.streams = [_stream(2, language="eng")]
    created = []
    real_mkdtemp = tempfile.mkdtemp

    def mkdtemp(**kwargs):
        created.append(real_mkdtemp(dir=str(video_file.folder), **kwargs))
        return created[-1]

    monkeypatch.setattr(tempfile, "mkdtemp", mkdtemp)
    monkeypatch.setattr(embedded.subprocess, "run",
                        lambda command, **kwargs: (_ for _ in ()).throw(OSError("disk full")))
    source = DirectEmbeddedSource()
    ctx = _context(path=video_file.path)
    attempt = Attempt(id="x", source="embedded", transforms=(DROP_SOURCE,))

    assert source.extract_source(ctx, attempt, source.search(ctx, attempt)) is None
    assert created and not os.path.exists(created[0])


def test_keep_without_media_row_does_nothing(video_file, mocker):
    video_file.streams = [_stream(2, language="eng")]
    mocker.patch("subtitles.embedded.video_track_record", return_value=None)
    keep = mocker.patch("subtitles.embedded.keep_extracted_track")
    source = DirectEmbeddedSource()
    ctx = _context(path=video_file.path)
    attempt = Attempt(id="x", source="embedded", transforms=(TRANSLATION,))

    with source.extract_source(ctx, attempt, source.search(ctx, attempt)) as extracted:
        assert extracted.keep() is None
        assert os.path.isfile(extracted.artifact.path)
    keep.assert_not_called()


def test_video_track_record_reads_the_media(memory_session, monkeypatch):
    from app.database import TableEpisodes, TableMovies, TableShows, TableSportsEvents, TableSportsLeagues
    monkeypatch.setattr(embedded, "database", memory_session)
    memory_session.add(TableShows(path="/tv/show", sonarrSeriesId=1, title="Show", imdbId="tt1", tvdbId=11))
    memory_session.add(TableMovies(path="/movies/m.mkv", radarrId=2, title="Movie", imdbId="tt2", tmdbId="22",
                                   tags="[]", profileId=None))
    memory_session.add(TableSportsLeagues(sportarrLeagueId=7, title="League", path="/sports"))
    memory_session.commit()
    memory_session.add(TableEpisodes(sonarrEpisodeId=3, sonarrSeriesId=1, path="/tv/show/e.mkv", season=1,
                                     episode=2, title="Pilot"))
    memory_session.add(TableSportsEvents(id=4, sportarrLeagueId=7, path="/sports/e.mkv", title="Event",
                                       episode=1, season=2026, sportarrEventId=40))
    memory_session.commit()

    episode = embedded.video_track_record("episode", 3, 5, "en", False, True)
    movie = embedded.video_track_record("movie", 2, 5, "pb", True, False)
    sports = embedded.video_track_record("sports", 4, 5, "en", False, False)

    assert vars(episode) == {"embedded_track_id": 5, "language": "en", "forced": False, "hi": True,
                             "sonarrSeriesId": 1, "season": 1, "episode": 2, "imdbId": "tt1", "tvdbId": 11}
    assert vars(movie) == {"embedded_track_id": 5, "language": "pb", "forced": True, "hi": False,
                           "imdbId": "tt2", "tmdbId": "22"}
    assert vars(sports)["sportarrLeagueId"] == 7
    assert embedded.video_track_record("movie", 99, 5, "en", False, False) is None


def test_default_embedded_source_is_unchanged(mocker):
    """The default workflow still searches the embedded subtitles provider, never the video file directly."""
    read = mocker.patch("subtitles.embedded.read_text_tracks")
    pool = mocker.patch(f"{STEPS_EMBEDDED}._get_embedded_pool", return_value=None)

    ctx = _context(workflow=Workflow(id=65535, name="Default workflow"))
    assert EmbeddedSource().fetch(ctx, Attempt(id="embedded", source="embedded")) == []

    pool.assert_called_once()
    read.assert_not_called()
