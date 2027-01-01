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
from subtitles.workflows.model import Artifact, RunContext, ScoreCondition, Transform, Workflow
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
