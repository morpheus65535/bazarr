# coding=utf-8
"""Parsing, validation and serialisation of workflow definitions."""

import copy
import json
from typing import Any

import pytest

from app.config import settings
from subtitles.workflows.default import build_default_workflow
from subtitles.workflows.model import DEFAULT_WORKFLOW_ID, ScoreCondition
from subtitles.workflows.schema import WorkflowValidationError, parse_workflow, serialize_workflow

NO_CONDITION = {"episode": None, "movie": None, "operator": "lte"}

DEFINITION = {
    "version": 1,
    "name": "Anime",
    "tag": "anime",
    "attempts": [
        {"id": "a1", "source": "providers", "languages": None,
         "triggers": ["scheduled", "import", "manual"], "missingDays": 0, "transforms": []},
        {"id": "a2", "source": "existing", "languages": ["fr"], "triggers": ["scheduled"], "missingDays": 7,
         "transforms": [
             {"id": "t1", "type": "translate", "from": "en", "keepSource": False, "required": True,
              "maxScore": NO_CONDITION},
             {"id": "t2", "type": "mods", "mods": ["remove_HI"], "required": False, "maxScore": NO_CONDITION}]}],
    "finalSteps": [
        {"id": "f1", "type": "sync", "required": False,
         "maxScore": {"episode": 90, "movie": 70, "operator": "lte"}},
        {"id": "f2", "type": "command", "command": "echo {{subtitles}}", "required": False,
         "maxScore": {"episode": None, "movie": 100, "operator": "lt"}}],
}


def definition() -> dict[str, Any]:
    """Return a fresh valid definition.

    :return: a definition a test may change.
    """
    return copy.deepcopy(DEFINITION)


def errors_of(data: object) -> list[tuple[tuple[str | int, ...], str, str | None]]:
    """Parse an invalid definition.

    :param data: definition to parse.
    :return: path, code and item id of every error.
    """
    with pytest.raises(WorkflowValidationError) as raised:
        parse_workflow(data)
    return [(error.path, error.code, error.item_id) for error in raised.value.errors]


def test_round_trip() -> None:
    """A definition is parsed to the model and serialised back unchanged, from an object or from text."""
    workflow = parse_workflow(json.dumps(DEFINITION), workflow_id=3)

    assert (workflow.id, workflow.name, workflow.tag) == (3, "Anime", "anime")
    translate = workflow.attempts[1].translate_transform
    assert (translate.from_language, translate.keep_source, translate.required) == ("en", False, True)
    assert workflow.attempts[1].transforms[1].mods == ("remove_HI",)
    assert workflow.final_steps[1].max_score == ScoreCondition(movie=100, operator="lt")
    assert serialize_workflow(workflow) == DEFINITION
    assert parse_workflow(definition(), workflow_id=3) == workflow


def test_defaults() -> None:
    """Optional fields take the defaults of the model, name and tag are stripped and an empty tag is none."""
    workflow = parse_workflow({"version": 1, "name": " Short ", "tag": "  ",
                               "attempts": [{"id": "a", "source": "existing",
                                             "transforms": [{"id": "t", "type": "translate", "from": ""}]}]})

    attempt = workflow.attempts[0]
    assert (workflow.id, workflow.name, workflow.tag, workflow.final_steps) == (0, "Short", None, ())
    assert (attempt.languages, attempt.missing_days) == (None, 0)
    assert attempt.triggers == {"scheduled", "import", "manual"}
    step = attempt.transforms[0]
    assert (step.from_language, step.keep_source, step.required, step.max_score) == (None, True, False,
                                                                                    ScoreCondition())


@pytest.mark.parametrize("path, value, code, item_id", [
    (("name",), "  ", "required", None),
    (("name",), None, "required", None),
    (("name",), 5, "invalid_type", None),
    (("tag",), 5, "invalid_type", None),
    (("attempts",), [], "required", None),
    (("attempts",), {}, "invalid_type", None),
    (("finalSteps",), None, "invalid_type", None),
    (("finalSteps", 0), "sync", "invalid_type", None),
    (("attempts", 0, "id"), "", "required", None),
    (("attempts", 0, "source"), "torrent", "invalid_value", "a1"),
    (("attempts", 0, "source"), None, "required", "a1"),
    (("attempts", 0, "languages"), [], "required", "a1"),
    (("attempts", 0, "languages"), "fr", "invalid_type", "a1"),
    (("attempts", 0, "languages"), ["fr", "fr"], "duplicate_value", "a1"),
    (("attempts", 0, "triggers"), [], "required", "a1"),
    (("attempts", 0, "missingDays"), -1, "invalid_value", "a1"),
    (("attempts", 0, "missingDays"), True, "invalid_type", "a1"),
    (("attempts", 1, "transforms", 0, "type"), "ocr", "invalid_value", "t1"),
    (("attempts", 1, "transforms", 0, "keepSource"), "no", "invalid_type", "t1"),
    (("attempts", 1, "transforms", 0, "required"), 1, "invalid_type", "t1"),
    (("finalSteps", 0, "maxScore", "episode"), 101, "invalid_value", "f1"),
    (("finalSteps", 0, "maxScore", "movie"), 70.5, "invalid_type", "f1"),
    (("finalSteps", 0, "maxScore", "operator"), "gt", "invalid_value", "f1"),
    (("finalSteps", 0, "keepSource"), True, "not_allowed", "f1"),
    (("finalSteps", 0, "command"), "echo", "not_allowed", "f1"),
    (("finalSteps", 1, "command"), " ", "required", "f2"),
    (("deleteIntermediates",), False, "unknown_field", None),
    (("attempts", 0, "whisperLastResort"), False, "unknown_field", "a1"),
    (("attempts", 0, "onlyIfNoSourceFrom"), None, "unknown_field", "a1"),
    (("attempts", 0, "includeLocalSources"), True, "unknown_field", "a1"),
])
def test_invalid_field(path: tuple[str | int, ...], value: object, code: str, item_id: str | None) -> None:
    """A wrong value is reported once, at its field and on the attempt or step it belongs to."""
    data = definition()
    target = data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value

    assert errors_of(data) == [(path, code, item_id)]


@pytest.mark.parametrize("missing", [True, False])
def test_command_of_the_settings(missing: bool) -> None:
    """A command step without a command, absent or null, uses the one of the settings."""
    data = definition()
    if missing:
        del data["finalSteps"][1]["command"]
    else:
        data["finalSteps"][1]["command"] = None

    workflow = parse_workflow(data)

    assert workflow.final_steps[1].command is None
    assert parse_workflow(serialize_workflow(workflow)).final_steps[1].command is None


def test_ids_are_unique_in_the_whole_workflow() -> None:
    """Attempts and steps share their ids."""
    data = definition()
    data["finalSteps"][0]["id"] = "a1"

    assert errors_of(data) == [(("finalSteps", 0, "id"), "duplicate_id", "a1")]


def test_translate_rules() -> None:
    """Translate only once and only in an attempt; existing subtitles need it."""
    data = definition()
    data["attempts"][1]["transforms"] = []
    assert errors_of(data) == [(("attempts", 1, "transforms"), "required", "a2")]

    data = definition()
    data["attempts"][1]["transforms"].append({"id": "t3", "type": "translate"})
    assert errors_of(data) == [(("attempts", 1, "transforms", 2, "type"), "not_allowed", "t3")]

    data = definition()
    data["finalSteps"].append({"id": "f3", "type": "translate"})
    assert errors_of(data) == [(("finalSteps", 2, "type"), "not_allowed", "f3")]


def test_every_error_is_reported() -> None:
    """Errors are collected and can be sent to the editor."""
    data = definition()
    data["name"] = ""
    data["finalSteps"][1]["command"] = ""

    with pytest.raises(WorkflowValidationError) as raised:
        parse_workflow(data)

    assert [error.to_dict() for error in raised.value.errors] == [
        {"path": ["name"], "itemId": None, "code": "required", "message": "This field cannot be empty."},
        {"path": ["finalSteps", 1, "command"], "itemId": "f2", "code": "required",
         "message": "This field cannot be empty."}]
    assert "finalSteps.1.command" in str(raised.value)


@pytest.mark.parametrize("data, path, code", [
    ("{", (), "invalid_json"),
    ("[]", (), "invalid_type"),
    ({"name": "x"}, ("version",), "unsupported_version"),
    ({"version": 2}, ("version",), "unsupported_version"),
])
def test_unreadable_definition(data: object, path: tuple[str, ...], code: str) -> None:
    """A definition which cannot be read gives a single error."""
    assert errors_of(data) == [(path, code, None)]


def test_default_id_is_refused() -> None:
    """A custom definition cannot be the default workflow."""
    with pytest.raises(ValueError):
        parse_workflow(definition(), workflow_id=DEFAULT_WORKFLOW_ID)


def test_default_workflow_read_only_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default workflow returns its hidden conditions, except the local sources."""
    monkeypatch.setattr(settings.embeddedsubtitles, "prefer_embedded", False)
    monkeypatch.setattr(settings.translator, "translate_fallback_enabled", True)

    data = serialize_workflow(build_default_workflow("scheduled", "series", True))

    assert [(attempt["whisperLastResort"], attempt["onlyIfNoSourceFrom"]) for attempt in data["attempts"]] == [
        (True, None), (True, None), (False, "providers-translate")]
    assert all("includeLocalSources" not in attempt for attempt in data["attempts"])
    assert data["attempts"][1]["transforms"][0]["keepSource"] is True
    json.dumps(data)


@pytest.mark.parametrize("field,value", [("name", "a\ud800"), ("name", "a\x00b"), ("tag", "a\x00b"),
                                         ("tag", "\udfff")])
def test_text_the_database_cannot_store_is_refused(field: str, value: str) -> None:
    with pytest.raises(WorkflowValidationError) as error:
        parse_workflow({"version": 1, "name": "Workflow", "attempts": [{"id": "a1", "source": "providers"}],
                        field: value})

    assert [entry.code for entry in error.value.errors] == ["invalid_value"]
