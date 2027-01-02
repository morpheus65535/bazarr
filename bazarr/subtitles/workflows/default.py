# coding=utf-8
"""The built-in default workflow: the flow Bazarr follows without a custom workflow, built from the settings.

Only what depends on the settings, the origin and ``fallback_allowed`` is described here. Conditions that depend
on the run (provider availability, source language equal to the wanted one, forced subtitles, the sync checker)
belong to the engine and the steps.
"""

from app.config import get_array_from, settings
from subtitles.workflows.model import (DEFAULT_WORKFLOW_ID, Attempt, MediaType, Origin, ScoreCondition, Transform,
                                       Workflow)

_DEFAULT_WORKFLOW_NAME = "Default workflow"

# The user already has the subtitle file: there is nothing to obtain.
_FINAL_STEPS_ONLY_ORIGINS: frozenset[Origin] = frozenset({"manual_pick", "upload"})


def build_default_workflow(origin: Origin, media_type: MediaType, fallback_allowed: bool) -> Workflow:
    """Build the default workflow from the current settings.

    :param origin: what started the run. An upgrade never translates, a manual pick or an upload only has final
        steps, and an upload runs the command before the synchronization, without score condition.
    :param media_type: series, movie or sports. The steps are currently the same for all of them: the score
        conditions carry both thresholds and Whisper is decided by ``fallback_allowed``.
    :param fallback_allowed: whether the providers may use Whisper as a last resort.
    :return: the default workflow.
    """
    return Workflow(id=DEFAULT_WORKFLOW_ID,
                    name=_DEFAULT_WORKFLOW_NAME,
                    attempts=_attempts(origin, fallback_allowed),
                    final_steps=_final_steps(origin))


def _attempts(origin: Origin, fallback_allowed: bool) -> tuple[Attempt, ...]:
    """Build the attempts of the default workflow.

    :param origin: what started the run.
    :param fallback_allowed: whether the providers may use Whisper as a last resort.
    :return: the ordered attempts, empty for a manual pick or an upload.
    """
    if origin in _FINAL_STEPS_ONLY_ORIGINS:
        return ()

    attempts = []
    if settings.embeddedsubtitles.prefer_embedded:
        attempts.append(Attempt(id="embedded", source="embedded", whisper_last_resort=fallback_allowed))
    attempts.append(Attempt(id="providers", source="providers", whisper_last_resort=fallback_allowed,
                            include_local_sources=True))

    if origin != "upgrade" and settings.translator.translate_fallback_enabled:
        attempts.append(Attempt(id="providers-translate",
                                source="providers",
                                transforms=(_translate("providers-translate-step"),),
                                whisper_last_resort=fallback_allowed,
                                include_local_sources=True))
        attempts.append(Attempt(id="embedded-translate",
                                source="embedded",
                                transforms=(_translate("embedded-translate-step", keep_source=False),),
                                only_if_no_source_from="providers-translate"))

    return tuple(attempts)


def _translate(step_id: str, keep_source: bool = True) -> Transform:
    """Build a translation from the global fallback source language.

    :param step_id: identifier of the step.
    :param keep_source: keep the source file. A downloaded source is kept; an extracted embedded track is
        removed once translated, as the track stays in the video.
    :return: the translate transform.
    """
    return Transform(id=step_id, type="translate", max_score=ScoreCondition(), keep_source=keep_source)


def _final_steps(origin: Origin) -> tuple[Transform, ...]:
    """Build the final steps of the default workflow. A step disabled in the settings is left out.

    :param origin: what started the run.
    :return: mods, sync and command; mods, command and sync for an upload.
    """
    mods = sync = command = None

    if get_array_from(settings.general.subzero_mods):
        mods = Transform(id="mods", type="mods", max_score=ScoreCondition())

    if settings.subsync.use_subsync:
        sync = Transform(id="sync", type="sync", max_score=_sync_condition())

    if settings.general.use_postprocessing:
        condition = ScoreCondition(operator="lt") if origin == "upload" else _command_condition()
        command = Transform(id="command", type="command", max_score=condition,
                            command=settings.general.postprocessing_cmd)

    ordered = (mods, command, sync) if origin == "upload" else (mods, sync, command)
    return tuple(step for step in ordered if step is not None)


def _sync_condition() -> ScoreCondition:
    """Build the score condition of the synchronization: it runs when score <= threshold.

    :return: the condition from the ``subsync`` thresholds that are enabled.
    """
    episode = movie = None
    if settings.subsync.use_subsync_threshold:
        episode = _sync_threshold(settings.subsync.subsync_threshold)
    if settings.subsync.use_subsync_movie_threshold:
        movie = _sync_threshold(settings.subsync.subsync_movie_threshold)
    return ScoreCondition(episode=episode, movie=movie, operator="lte")


def _sync_threshold(value: int | float | str | None) -> int:
    """Convert a synchronization threshold. An invalid value counts as 100, as ``perform_sync`` does.

    :param value: setting value.
    :return: the threshold in percent.
    """
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 100


def _command_condition() -> ScoreCondition:
    """Build the score condition of the custom command: it runs when score < threshold.

    :return: the condition from the ``general`` post-processing thresholds that are enabled.
    :raises ValueError: if an enabled threshold is not a number.
    :raises TypeError: if an enabled threshold is missing.
    """
    episode = movie = None
    if settings.general.use_postprocessing_threshold:
        episode = int(settings.general.postprocessing_threshold)
    if settings.general.use_postprocessing_threshold_movie:
        movie = int(settings.general.postprocessing_threshold_movie)
    return ScoreCondition(episode=episode, movie=movie, operator="lt")
