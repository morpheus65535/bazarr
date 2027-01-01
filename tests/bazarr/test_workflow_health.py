# coding=utf-8
"""Health issues of the custom subtitle workflows, run against an in-memory database."""

import logging
from collections.abc import Callable
from types import SimpleNamespace
from unittest import mock

import pytest
from sqlalchemy.orm import Session

from app.database import TableMovies, TableShows, TableSportsLeagues
from subtitles.workflows.availability import Problem
from subtitles.workflows.model import DEFAULT_WORKFLOW_ID, Attempt, ScoreCondition, Transform, Workflow
from utilities import health

MEDIA = ("series", "movie", "sports")
INTEGRATIONS = {"series": "use_sonarr", "movie": "use_radarr", "sports": "use_sportarr"}
DEFAULTS = {"series": "serie_default_workflow", "movie": "movie_default_workflow",
            "sports": "league_default_workflow"}


@pytest.fixture
def general(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """
    Replace the settings of the health module: every integration enabled, the built-in workflow as default.

    :param monkeypatch: Restores the settings afterwards.
    :return: The ``general`` section.
    """
    section = SimpleNamespace(**{name: True for name in INTEGRATIONS.values()},
                              **{name: DEFAULT_WORKFLOW_ID for name in DEFAULTS.values()})
    monkeypatch.setattr(health, "settings", SimpleNamespace(general=section))
    return section


@pytest.fixture
def db(memory_session: Session, monkeypatch: pytest.MonkeyPatch) -> Session:
    """
    Point the health module at the in-memory database.

    :param memory_session: The in-memory session.
    :param monkeypatch: Restores the module attribute afterwards.
    :return: The session.
    """
    monkeypatch.setattr(health, "database", memory_session)
    return memory_session


@pytest.fixture
def define(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """
    Define the custom workflows and their problems, by workflow name.

    :param monkeypatch: Restores the module attributes afterwards.
    :return: Function taking a mapping of workflow id to the reasons of its unavailable steps.
    """
    def _define(reasons: dict[int, list[str]]) -> None:
        """
        Replace the workflow list and the availability check.

        :param reasons: Reasons of the unavailable steps of each workflow.
        :return: None
        """
        workflows = [Workflow(id=workflow_id, name=f"wf{workflow_id}") for workflow_id in reasons]
        monkeypatch.setattr(health, "list_workflows", lambda: workflows)
        monkeypatch.setattr(health, "workflow_problems",
                            lambda workflow: [Problem(f"s{index}", "step", "sync", reason)
                                              for index, reason in enumerate(reasons[workflow.id])])

    return _define


def _assign(db: Session, media_type: str, workflow_id: int, media_id: int = 1) -> None:
    """
    Add a series, movie or league using a workflow.

    :param db: The session.
    :param media_type: series, movie or sports.
    :param workflow_id: ``workflowId`` of the media.
    :param media_id: Id of the media.
    :return: None
    """
    path = f"/{media_type}/{media_id}"
    if media_type == "series":
        row = TableShows(sonarrSeriesId=media_id, path=path, title="Show", workflowId=workflow_id)
    elif media_type == "movie":
        row = TableMovies(radarrId=media_id, path=path, title="Movie", tmdbId=str(media_id), workflowId=workflow_id)
    else:
        row = TableSportsLeagues(sportarrLeagueId=media_id, path=path, title="League", workflowId=workflow_id)
    db.add(row)
    db.commit()


@pytest.mark.parametrize("media_type", MEDIA)
def test_assigned_workflow_is_reported(db: Session, general: SimpleNamespace, define: Callable,
                                       media_type: str) -> None:
    define({1: ["No command is set."]})
    _assign(db, media_type, 1)
    _assign(db, media_type, 1, media_id=2)

    assert health._workflow_issues() == [{"object": "Subtitle workflow: wf1",
                                          "issue": "No command is set. This step will be skipped."}]


@pytest.mark.parametrize("media_type", MEDIA)
def test_default_for_new_media_is_reported(db: Session, general: SimpleNamespace, define: Callable,
                                           media_type: str) -> None:
    define({1: ["No command is set."]})
    setattr(general, DEFAULTS[media_type], 1)

    assert [issue["object"] for issue in health._workflow_issues()] == ["Subtitle workflow: wf1"]


@pytest.mark.parametrize("media_type", MEDIA)
def test_disabled_integration_does_not_use_a_workflow(db: Session, general: SimpleNamespace, define: Callable,
                                                      media_type: str) -> None:
    define({1: ["No command is set."]})
    _assign(db, media_type, 1)
    setattr(general, DEFAULTS[media_type], 1)
    setattr(general, INTEGRATIONS[media_type], False)

    assert health._workflow_issues() == []


def test_only_used_workflows_with_problems_are_reported(db: Session, general: SimpleNamespace,
                                                        define: Callable) -> None:
    define({1: ["No command is set."], 2: ["Whisper is not enabled."], 3: []})
    _assign(db, "series", 1)
    _assign(db, "movie", 3)

    assert [issue["object"] for issue in health._workflow_issues()] == ["Subtitle workflow: wf1"]


def test_each_warning_is_listed_once_per_workflow(db: Session, general: SimpleNamespace,
                                                  define: Callable) -> None:
    define({1: ["No command is set.", "No translator is selected.", "No command is set."]})
    _assign(db, "series", 1)

    assert [issue["issue"] for issue in health._workflow_issues()] == [
        "No command is set. This step will be skipped. No translator is selected. This step will be skipped."]


def test_real_availability_is_used(db: Session, general: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import settings

    monkeypatch.setattr(settings.general, "enabled_providers", [])
    step = Transform(id="t1", type="command", max_score=ScoreCondition(), command=" ")
    workflow = Workflow(id=1, name="Anime", attempts=(Attempt(id="a1", source="providers"),), final_steps=(step,))
    monkeypatch.setattr(health, "list_workflows", lambda: [workflow])
    _assign(db, "series", 1)

    assert health._workflow_issues() == [{
        "object": "Subtitle workflow: Anime",
        "issue": "No online subtitle provider is enabled. This attempt will be skipped. "
                 "No command is set. This step will be skipped."}]


@pytest.mark.parametrize("reasons", [{}, {1: []}])
def test_nothing_is_queried_without_problems(general: SimpleNamespace, define: Callable,
                                             monkeypatch: pytest.MonkeyPatch, reasons: dict) -> None:
    define(reasons)
    database = mock.MagicMock()
    monkeypatch.setattr(health, "database", database)

    assert health._workflow_issues() == []
    database.execute.assert_not_called()


@pytest.mark.parametrize("failing", ["list_workflows", "workflow_problems", "database"])
def test_failure_is_logged_and_reports_nothing(db: Session, general: SimpleNamespace, define: Callable,
                                               monkeypatch: pytest.MonkeyPatch,
                                               caplog: pytest.LogCaptureFixture, failing: str) -> None:
    define({1: ["No command is set."]})
    error = mock.Mock(side_effect=RuntimeError("unreadable"))
    monkeypatch.setattr(health, failing, SimpleNamespace(execute=error) if failing == "database" else error)

    with caplog.at_level(logging.ERROR):
        assert health._workflow_issues() == []

    assert "cannot check the subtitle workflows" in caplog.text


def test_workflow_issues_are_part_of_the_health_issues(monkeypatch: pytest.MonkeyPatch) -> None:
    issue = {"object": "Subtitle workflow: wf1", "issue": "text"}
    monkeypatch.setattr(health, "_workflow_issues", lambda: [issue])
    database = mock.MagicMock()
    database.execute.return_value.scalar.return_value = 1
    monkeypatch.setattr(health, "database", database)
    general = SimpleNamespace(use_sonarr=False, use_radarr=False, serie_default_enabled=False,
                              movie_default_enabled=False, allowed_hosts=["bazarr.lan"], ip="*")
    monkeypatch.setattr(health, "settings", SimpleNamespace(general=general, auth=SimpleNamespace(type=None)))
    monkeypatch.setattr(health, "scheme_mismatch_count", lambda: 0)

    assert health.get_health_issues() == [issue]
