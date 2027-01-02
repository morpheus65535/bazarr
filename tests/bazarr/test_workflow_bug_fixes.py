# coding=utf-8
"""Regressions found by hunting for bugs: subtitle renames, command placeholders and a second synchronization."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from pytest_mock import MockerFixture
from subzero.language import Language

from app.config import settings
from app.jobs_queue import running_job_id
from subtitles.tools import mods
from subtitles.workflows.engine import _LanguageProgress
from subtitles.workflows.model import Artifact, RunContext, ScoreCondition, Transform, Workflow
from subtitles.workflows.rollback import AttemptFiles
from subtitles.workflows.steps import sync as sync_step

CONTENT = "1\n00:00:01,000 --> 00:00:02,000\n[door slams]\nHello.\n"


@pytest.fixture(autouse=True)
def _english(mocker: MockerFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    mocker.patch.object(mods, "alpha3_from_alpha2", return_value="eng")
    monkeypatch.setattr(settings.general, "single_language", False)
    monkeypatch.setattr(settings.general, "subfolder", "relative")
    monkeypatch.setattr(settings.general, "subfolder_custom", "subs")


def _remove_hi(folder: Path, name: str, **kwargs: bool) -> str | None:
    path = folder / name
    path.write_text(CONTENT)
    return mods.subtitles_apply_mods("en", str(path), ["remove_HI"], str(folder.parent / "Movie.mkv"), **kwargs)


@pytest.mark.parametrize("name, renamed", [("Movie.en.hi.srt", "Movie.en.srt"),
                                           ("Movie.en.forced.srt", "Movie.en.forced.srt")])
def test_remove_hi_stays_in_the_subtitle_folder_and_keeps_forced(tmp_path: Path, name: str, renamed: str) -> None:
    folder = tmp_path / "subs"
    folder.mkdir()

    assert _remove_hi(folder, name) == str(folder / renamed)

    assert [p.name for p in folder.iterdir()] == [renamed]
    assert "door" not in (folder / renamed).read_text()


def test_remove_hi_can_keep_an_existing_file(tmp_path: Path) -> None:
    folder = tmp_path / "subs"
    folder.mkdir()
    (folder / "Movie.en.srt").write_text("mine")

    assert _remove_hi(folder, "Movie.en.hi.srt", keep_existing=True) == str(folder / "Movie.en.hi.srt")

    assert (folder / "Movie.en.srt").read_text() == "mine"


def test_a_sync_after_a_queued_one_uses_the_job_it_runs_in(mocker: MockerFixture,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings.subsync, "use_subsync", True)
    mocker.patch.object(sync_step, "alpha2_from_alpha3", return_value="en")
    perform = mocker.patch.object(sync_step, "perform_sync", return_value="ok")
    acquire = mocker.patch.object(sync_step.sync_limiter, "acquire")
    ctx = RunContext(workflow=Workflow(id=1, name="w"), origin="scheduled", media_type="movie", path="/v.mkv",
                     job_id=1, radarr_id=2, audio_language=None)
    artifact = Artifact(path="/v.en.srt", language=Language("eng"), source="providers", provider=None, score=1,
                        max_score=1, subtitle=None)
    step = Transform(id="s", type="sync", max_score=ScoreCondition())

    token = running_job_id.set(9)
    try:
        sync_step.apply(ctx, artifact, step)
    finally:
        running_job_id.reset(token)

    acquire.assert_called_once_with(9)
    assert perform.call_args.kwargs["job_id"] == 9


@pytest.mark.parametrize("failed, counted", [(True, True), (False, False)])
def test_a_failed_translation_counts_as_searched_without_providers(failed: bool, counted: bool) -> None:
    progress = _LanguageProgress(ran=True, skipped_without_providers=True, translation_failed=failed)

    assert progress.counts_as_attempted is counted


def test_a_rollback_keeps_a_file_another_run_wrote_since(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings.general, "subfolder", "current")
    ctx = SimpleNamespace(path=str(tmp_path / "Movie.mkv"), recorded_paths=set())
    path = tmp_path / "Movie.en.srt"
    first, second = AttemptFiles(ctx), AttemptFiles(ctx)
    first.snapshot()
    path.write_text("first")
    first.register(str(path))
    second.snapshot()
    path.write_text("second")
    second.register(str(path))
    second.commit()

    first.rollback()

    assert path.read_text() == "second"
    first.close()
    second.close()
