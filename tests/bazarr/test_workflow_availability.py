# coding=utf-8
"""Availability of the workflow sources and steps with the current settings."""

import pytest

from app.config import settings
from subtitles.workflows import availability
from subtitles.workflows.model import (DEFAULT_WORKFLOW_ID, Attempt, ScoreCondition, Transform, Workflow)

CUSTOM = Workflow(id=1, name="custom")
DEFAULT = Workflow(id=DEFAULT_WORKFLOW_ID, name="default")


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    """Everything enabled and configured."""
    values = [
        (settings.general, {"enabled_providers": ["opensubtitlescom", "whisperai", "embeddedsubtitles"],
                            "use_embedded_subs": True, "use_postprocessing": True,
                            "postprocessing_cmd": "echo", "subzero_mods": "common"}),
        (settings.whisperai, {"endpoint": "http://whisper:9000"}),
        (settings.subsync, {"use_subsync": True, "engine": "ffsubsync", "lapse_url": "", "lapse_path": ""}),
        (settings.translator, {"translator_type": "google_translate", "translate_fallback_source_language": "en",
                               "gemini_keys": [], "gemini_model": "model", "lingarr_url": "",
                               "openai_base_url": "", "openai_model": ""}),
    ]
    for section, entries in values:
        for key, value in entries.items():
            monkeypatch.setattr(section, key, value)


def step(step_type, step_id="t1", **kwargs):
    return Transform(id=step_id, type=step_type, max_score=ScoreCondition(), **kwargs)


@pytest.mark.parametrize("source", ["providers", "embedded", "whisper", "existing"])
def test_configured_sources_are_available(source):
    for workflow in (CUSTOM, DEFAULT):
        assert availability.source_availability(Attempt(id="a", source=source), workflow).available


def test_custom_providers_need_a_real_provider(monkeypatch):
    monkeypatch.setattr(settings.general, "enabled_providers", ["whisperai", "embeddedsubtitles"])

    result = availability.source_availability(Attempt(id="a", source="providers"), CUSTOM)

    assert result.to_dict() == {"available": False, "reason": "No subtitle provider is available."}
    attempt = Attempt(id="a", source="providers", include_local_sources=True)
    assert availability.source_availability(attempt, DEFAULT).available


def test_whisper_needs_provider_and_endpoint(monkeypatch):
    attempt = Attempt(id="a", source="whisper")
    monkeypatch.setattr(settings.whisperai, "endpoint", " ")
    assert availability.source_availability(attempt, CUSTOM).reason == "The Whisper endpoint is not set."
    monkeypatch.setattr(settings.general, "enabled_providers", [])
    assert availability.source_availability(attempt, CUSTOM).reason == "Whisper is not enabled."


def test_embedded_settings_only_gate_the_default_workflow(monkeypatch):
    monkeypatch.setattr(settings.general, "enabled_providers", [])
    monkeypatch.setattr(settings.general, "use_embedded_subs", False)
    plain = Attempt(id="a", source="embedded")
    translating = Attempt(id="b", source="embedded", transforms=(step("translate"),))

    assert availability.source_availability(plain, CUSTOM).available
    assert availability.source_availability(translating, CUSTOM).available
    assert not availability.source_availability(plain, DEFAULT).available
    assert not availability.source_availability(translating, DEFAULT).available


@pytest.mark.parametrize("translator, values, available", [
    ("google_translate", {}, True),
    ("gemini", {}, False),
    ("gemini", {"gemini_keys": [" "]}, False),
    ("gemini", {"gemini_keys": ["key"]}, True),
    ("gemini", {"gemini_keys": ["key"], "gemini_model": ""}, False),
    ("lingarr", {}, False),
    ("lingarr", {"lingarr_url": "http://lingarr"}, True),
    ("openai_compatible", {}, False),
    ("openai_compatible", {"openai_base_url": "http://ai"}, False),
    ("openai_compatible", {"openai_base_url": "http://ai", "openai_model": "m"}, True),
    ("unknown", {}, False),
])
def test_translator_configuration(monkeypatch, translator, values, available):
    monkeypatch.setattr(settings.translator, "translator_type", translator)
    for key, value in values.items():
        monkeypatch.setattr(settings.translator, key, value)

    assert availability.step_availability(step("translate"), CUSTOM).available is available


def test_translation_source_language(monkeypatch):
    monkeypatch.setattr(settings.translator, "translate_fallback_source_language", "")

    assert not availability.step_availability(step("translate"), CUSTOM).available
    assert availability.step_availability(step("translate", from_language="fr"), CUSTOM).available


def test_global_switches_only_gate_the_default_workflow(monkeypatch):
    monkeypatch.setattr(settings.subsync, "use_subsync", False)
    monkeypatch.setattr(settings.general, "use_postprocessing", False)
    command = step("command", command="script")

    for transform in (step("sync"), command):
        assert availability.step_availability(transform, CUSTOM).available
        assert not availability.step_availability(transform, DEFAULT).available


def test_lapse_needs_a_server_or_an_executable(monkeypatch):
    monkeypatch.setattr(settings.subsync, "engine", "lapse")
    monkeypatch.setattr(availability, "which", lambda name: None)
    assert not availability.step_availability(step("sync"), CUSTOM).available

    monkeypatch.setattr(settings.subsync, "lapse_url", "http://lapse")
    assert availability.step_availability(step("sync"), CUSTOM).available

    monkeypatch.setattr(settings.subsync, "lapse_url", "")
    monkeypatch.setattr(availability, "which", lambda name: "/bin/lapse")
    assert availability.step_availability(step("sync"), CUSTOM).available


def test_mods_and_command_content(monkeypatch):
    monkeypatch.setattr(settings.general, "subzero_mods", "")
    monkeypatch.setattr(settings.general, "postprocessing_cmd", " ")

    assert not availability.step_availability(step("mods"), CUSTOM).available
    assert availability.step_availability(step("mods", mods=("common",)), CUSTOM).available
    assert not availability.step_availability(step("command"), CUSTOM).available
    assert availability.step_availability(step("command", command="script"), CUSTOM).available


def test_attempt_needs_source_and_translation_only(monkeypatch):
    monkeypatch.setattr(settings.general, "subzero_mods", "")
    attempt = Attempt(id="a", source="providers",
                      transforms=(step("translate"), step("mods", "t2", required=True)))
    assert availability.attempt_availability(attempt, CUSTOM).available

    monkeypatch.setattr(settings.translator, "translator_type", "lingarr")
    assert availability.attempt_availability(attempt, CUSTOM).reason == "The Lingarr URL is not set."


def test_workflow_problems(monkeypatch):
    monkeypatch.setattr(settings.general, "enabled_providers", ["opensubtitlescom"])
    monkeypatch.setattr(settings.general, "subzero_mods", "")
    monkeypatch.setattr(settings.translator, "translator_type", "lingarr")
    workflow = Workflow(id=1, name="w",
                        attempts=(Attempt(id="a1", source="whisper", transforms=(step("translate", "t1"),)),
                                  Attempt(id="a2", source="providers",
                                          transforms=(step("translate", "t2"), step("mods", "t3")))),
                        final_steps=(step("mods", "f1"), step("sync", "f2")))

    problems = availability.workflow_problems(workflow)

    assert [(p.item_id, p.kind, p.type) for p in problems] == [
        ("a1", "attempt", "whisper"), ("a2", "attempt", "translate"), ("t3", "step", "mods"),
        ("f1", "step", "mods")]
    assert problems[0].message == "Whisper is not enabled. This attempt will be skipped."
    assert problems[-1].to_dict()["message"] == ("No subtitle modification is selected. "
                                                 "This step will be skipped.")


def test_capabilities_follow_custom_workflow_rules(monkeypatch):
    monkeypatch.setattr(settings.general, "enabled_providers", [])
    monkeypatch.setattr(settings.general, "use_postprocessing", False)
    monkeypatch.setattr(settings.general, "postprocessing_cmd", "script")
    monkeypatch.setattr(settings.subsync, "use_subsync", False)

    result = availability.capabilities()

    assert {name for name, value in result["sources"].items() if value["available"]} == {"embedded", "existing"}
    assert all((value["available"], value["reason"]) == (True, None) for value in result["transforms"].values())

    monkeypatch.setattr(settings.general, "postprocessing_cmd", "")
    assert availability.capabilities()["transforms"]["command"] == {"available": False,
                                                                   "reason": "No command is set."}


@pytest.mark.parametrize("setting,expected", [("", None), ("en", "en")])
def test_capabilities_report_the_translator_apart_from_the_global_source(monkeypatch, setting, expected):
    monkeypatch.setattr(settings.translator, "translator_type", "google_translate")
    monkeypatch.setattr(settings.translator, "translate_fallback_source_language", setting)

    result = availability.capabilities()["transforms"]["translate"]

    assert result == {"available": True, "reason": None, "defaultSource": expected}
