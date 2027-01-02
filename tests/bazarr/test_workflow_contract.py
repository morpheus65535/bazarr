import ast
import pathlib

import pytest

from subtitles.workflows.conditions import (
    attempt_applies,
    is_missing_long_enough,
    is_score_allowed,
    matches_language,
    matches_trigger,
    percent_score,
    trigger_for_origin,
)
from subtitles.workflows.model import (
    DEFAULT_WORKFLOW_ID,
    Attempt,
    ScoreCondition,
    Transform,
    Workflow,
)

DAY = 86400


@pytest.mark.parametrize("operator,percent,expected", [
    ("lte", 89.99, True), ("lte", 90, True), ("lte", 90.01, False),
    ("lt", 89.99, True), ("lt", 90, False), ("lt", 90.01, False),
])
def test_score_threshold_boundary(operator, percent, expected):
    condition = ScoreCondition(episode=90, operator=operator)
    assert is_score_allowed(condition, percent, "series") is expected


def test_score_threshold_per_media_type():
    condition = ScoreCondition(episode=90, movie=70)
    assert is_score_allowed(condition, 80, "series")
    assert is_score_allowed(condition, 80, "sports")
    assert not is_score_allowed(condition, 80, "movie")
    assert is_score_allowed(ScoreCondition(episode=10), 100, "movie")


def test_percent_score():
    assert percent_score(2, 3) == 66.67
    assert percent_score(360, 360) == 100
    assert percent_score(10, 0) == 0
    assert percent_score(None, 360) == 0


def test_languages():
    assert matches_language(None, "fr")
    assert matches_language(("fr", "pb"), "pb")
    assert not matches_language(("fr",), "pt")


@pytest.mark.parametrize("origin,trigger", [
    ("scheduled", "scheduled"), ("upgrade", "scheduled"),
    ("import_webhook", "import"), ("import_sync", "import"),
    ("manual_series", "manual"), ("manual_item", "manual"),
    ("manual_pick", "manual"), ("upload", "manual"),
])
def test_triggers(origin, trigger):
    assert trigger_for_origin(origin) == trigger
    assert matches_trigger(frozenset({trigger}), origin)
    assert not matches_trigger(frozenset(), origin)


def test_missing_days():
    now = 100 * DAY
    assert is_missing_long_enough(0, None, now)
    assert not is_missing_long_enough(7, None, now)
    assert is_missing_long_enough(7, now - 7 * DAY, now)
    assert not is_missing_long_enough(7, now - 7 * DAY + 1, now)


def test_attempt_applies_needs_every_condition():
    attempt = Attempt(id="a", source="providers", languages=("fr",), triggers=frozenset({"scheduled"}),
                      missing_days=1)
    assert attempt_applies(attempt, "fr", "scheduled", 0, DAY)
    assert not attempt_applies(attempt, "de", "scheduled", 0, DAY)
    assert not attempt_applies(attempt, "fr", "manual_item", 0, DAY)
    assert not attempt_applies(attempt, "fr", "scheduled", 1, DAY)


def test_manual_search_does_not_wait_for_the_missing_days() -> None:
    attempt = Attempt(id="a", source="providers", triggers=frozenset({"scheduled", "manual"}), missing_days=7)
    assert attempt_applies(attempt, "fr", "manual_item", DAY, DAY)
    assert attempt_applies(attempt, "fr", "manual_item", None, DAY)
    assert not attempt_applies(attempt, "fr", "scheduled", DAY, DAY)


def test_model_defaults_and_properties():
    translate = Transform(id="t", type="translate", max_score=ScoreCondition())
    assert translate.keep_source is True
    assert Attempt(id="a", source="providers", transforms=(translate,)).translate_transform is translate
    assert Attempt(id="b", source="providers").translate_transform is None
    assert Workflow(id=DEFAULT_WORKFLOW_ID, name="Default").is_default
    assert not Workflow(id=1, name="Custom").is_default


def test_package_has_no_relative_imports():
    """A relative import from a module loaded as bazarr.subtitles... would load a second copy."""
    import subtitles.workflows

    package = pathlib.Path(subtitles.workflows.__file__).parent
    for source in package.rglob("*.py"):
        for node in ast.walk(ast.parse(source.read_text())):
            if isinstance(node, ast.ImportFrom):
                assert node.level == 0, f"relative import in {source}"
