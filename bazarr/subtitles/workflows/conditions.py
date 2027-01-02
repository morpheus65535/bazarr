# coding=utf-8
"""Pure conditions of the workflow steps: no settings, database or clock is read here."""

from subtitles.workflows.model import Attempt, Origin, ScoreCondition, Trigger

_SECONDS_PER_DAY = 86400

_TRIGGERS: dict[Origin, Trigger] = {
    "scheduled": "scheduled",
    "upgrade": "scheduled",
    "import_webhook": "import",
    "import_sync": "import",
    "manual_series": "manual",
    "manual_item": "manual",
    "manual_pick": "manual",
    "upload": "manual",
}


def percent_score(score: float | None, max_score: float | None) -> float:
    """Convert a raw score to percent, rounded as the history and thresholds use it.

    :param score: raw score.
    :param max_score: highest possible raw score.
    :return: the score in percent with two decimals, or 0 without a score or a positive maximum.
    """
    if score is None or not max_score or max_score <= 0:
        return 0
    return round(score * 100 / max_score, 2)


def is_score_allowed(condition: ScoreCondition, percent: float, media_type: str) -> bool:
    """Tell whether a step runs for a subtitle with this score.

    :param condition: score condition of the step.
    :param percent: subtitle score in percent.
    :param media_type: ``movie`` uses the movie threshold; series and sports use the episode one.
    :return: ``True`` if there is no threshold or the score is within it.
    """
    threshold = condition.movie if media_type == "movie" else condition.episode
    if threshold is None:
        return True
    if condition.operator == "lt":
        return percent < threshold
    return percent <= threshold


def matches_language(languages: tuple[str, ...] | None, code2: str) -> bool:
    """Tell whether an attempt limited to some languages covers a wanted language.

    :param languages: code2 list of the attempt; ``None`` is all languages.
    :param code2: code2 of the wanted language, without hi or forced.
    :return: ``True`` if the language is covered.
    """
    return languages is None or code2 in languages


def trigger_for_origin(origin: Origin) -> Trigger:
    """Return the kind of search an origin belongs to. An upgrade counts as scheduled.

    :param origin: what started the run.
    :return: the matching trigger.
    """
    return _TRIGGERS[origin]


def matches_trigger(triggers: frozenset[Trigger], origin: Origin) -> bool:
    """Tell whether an attempt runs for a run with this origin.

    :param triggers: triggers of the attempt.
    :param origin: what started the run.
    :return: ``True`` if the attempt runs.
    """
    return trigger_for_origin(origin) in triggers


def is_missing_long_enough(missing_days: int, missing_since: float | None, now: float) -> bool:
    """Tell whether a subtitle has been missing for the number of days an attempt waits.

    :param missing_days: days to wait; 0 or less is no condition.
    :param missing_since: timestamp since which the subtitle is missing, ``None`` if unknown.
    :param now: current timestamp.
    :return: ``True`` if the attempt may run. An unknown age does not satisfy a waiting attempt.
    """
    if missing_days <= 0:
        return True
    if missing_since is None:
        return False
    return now - missing_since >= missing_days * _SECONDS_PER_DAY


def attempt_applies(attempt: Attempt, code2: str, origin: Origin, missing_since: float | None,
                    now: float) -> bool:
    """Tell whether the language, trigger and missing days conditions of an attempt are all met.

    A manual search does not wait for the missing days: the user asked for the subtitle now.

    :param attempt: attempt to check.
    :param code2: code2 of the wanted language.
    :param origin: what started the run.
    :param missing_since: timestamp since which the subtitle is missing, ``None`` if unknown.
    :param now: current timestamp.
    :return: ``True`` if the attempt applies.
    """
    return (matches_language(attempt.languages, code2)
            and matches_trigger(attempt.triggers, origin)
            and (trigger_for_origin(origin) == "manual"
                 or is_missing_long_enough(attempt.missing_days, missing_since, now)))
