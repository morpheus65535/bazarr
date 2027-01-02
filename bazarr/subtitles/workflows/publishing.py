# coding=utf-8
"""Final steps, recording and publication of the subtitles of a workflow run.

Every path ends here, whether the subtitle was downloaded, translated, extracted, picked or uploaded. A result is
recorded, then published. The final steps that precede the recording run before the result is returned: all of them
when no synchronization job is queued. The rest (the synchronization hand-off, the steps after it and the
publication) travels with the result and runs once the caller recorded it (``finalize.record`` or
``finalize.complete``), so the synchronization job is only queued after the recording.

:func:`process_artifact` is the body of ``process_subtitle``. :func:`run_final_steps` runs the final steps of any
caller.
"""

import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from subliminal_patch.subtitle import Subtitle

from app.config import get_array_from, settings, sync_checker
from app.database import TableEpisodes, TableMovies, TableShows, TableSportsEvents, database, select
from app.jobs_queue import jobs_queue, running_job_id
from languages.get_languages import alpha2_from_alpha3, language_from_alpha3
from subtitles.utils import _get_download_code3, _get_scores
from utilities.analytics import event_tracker
from utilities.path_mappings import path_mappings

from subtitles.workflows import finalize
from subtitles.workflows.conditions import is_score_allowed, percent_score
from subtitles.workflows.default import build_default_workflow
from subtitles.workflows.model import Artifact, Attempt, MediaType, Origin, RunContext, StepOutcome, Transform, Workflow
from subtitles.workflows.steps import command as command_step
from subtitles.workflows.steps import mods as mods_step
from subtitles.workflows.steps import sync as sync_step
from subtitles.workflows.steps.embedded import EXTRACTED_ACTION
from subtitles.workflows.steps.translate import TRANSLATED_ACTION, profile_code2

if TYPE_CHECKING:
    from subtitles.processing import ProcessSubtitlesResult

#: Runs one step on an artifact, as the transform modules do.
StepRunner = Callable[[RunContext, Artifact, Transform], StepOutcome]

#: Publishes a processed artifact once its final steps are done.
Publisher = Callable[[Artifact], None]

#: Hands a synchronization off to its own job, which then runs the callback; returns whether a job was requested.
HandOff = Callable[[RunContext, Artifact, Callable[[], None]], bool]

_TRANSFORMS: dict[str, StepRunner] = {
    "mods": mods_step.apply,
    "command": command_step.apply,
    "sync": sync_step.apply,
}


@dataclass
class Processed:
    """What processing a subtitle of a workflow gave.

    :ivar result: the result to yield; ``None`` if the media is not in the database or a required step failed.
    :ivar failed: a required final step failed: nothing was announced or published, the files are to be rolled
        back by the caller.
    :ivar artifact: the subtitle after the steps that ran before the recording, if any ran.
    """

    result: "ProcessSubtitlesResult | None"
    failed: bool = False
    artifact: Artifact | None = None


def final_steps_context(origin: Origin, media_type: MediaType, path: str, audio_language: str | None,
                        job_id: int | None = None, workflow: Workflow | None = None) -> RunContext:
    """Build the run state of a subtitle that only goes through the final steps of a workflow.

    :param origin: what produced the subtitle: a download origin, ``manual_pick`` or ``upload``.
    :param media_type: series, movie or sports.
    :param path: local path of the video file.
    :param audio_language: audio language of the media.
    :param job_id: id of the running job.
    :param workflow: workflow whose final steps run; ``None`` is the default workflow of the origin.
    :return: the run state, with the save time mods of the settings and no media id yet.
    """
    return RunContext(workflow=workflow or build_default_workflow(origin, media_type, fallback_allowed=False),
                      origin=origin,
                      media_type=media_type,
                      path=path,
                      job_id=job_id,
                      audio_language=audio_language,
                      save_mods=tuple(get_array_from(settings.general.subzero_mods)))


def subtitle_artifact(subtitle: Subtitle, max_score: int, source: str = "providers") -> Artifact:
    """Describe a saved provider subtitle.

    :param subtitle: saved subtitle, with its ``storage_path`` and ``score``.
    :param max_score: highest possible score for the media type.
    :param source: source type that obtained it.
    :return: the artifact of the saved file.
    """
    return Artifact(path=subtitle.storage_path,
                    language=subtitle.language,
                    source=source,
                    provider=getattr(subtitle, 'provider_name', None),
                    score=getattr(subtitle, 'score', None),
                    max_score=max_score,
                    subtitle=subtitle)


def _tag_workflow(ctx: RunContext, result: "ProcessSubtitlesResult | None", attempt: Attempt | None) -> None:
    """Store a custom workflow and its attempt on a result, for its history row.

    :param ctx: run state.
    :param result: result to tag, if any.
    :param attempt: attempt that obtained the subtitle; ``None`` for a manual pick, which only runs final steps.
    :return: None
    """
    if result is not None and not ctx.workflow.is_default:
        result.workflow_id = ctx.workflow.id
        if attempt is not None:
            result.workflow_attempt = attempt.snapshot()


def process_artifact(ctx: RunContext, artifact: Artifact,
                     final_steps: bool = True) -> "ProcessSubtitlesResult | None":
    """Run the final steps that precede the recording of a saved provider subtitle, announce it and build its result.

    The media ids are read from the database by the video path. Indexing, history and notifications are left to the
    caller. The rest of the workflow is attached to the result as ``pending_publication``: the synchronization job
    when one is queued, the steps after it, then the publication (Sonarr or Radarr, media servers, external
    webhook). It runs when the caller records the result.

    :param ctx: run state; its media ids are filled here.
    :param artifact: saved subtitle; ``artifact.subtitle`` is required.
    :param final_steps: run the final steps; without them, only the publication follows the recording (a subtitle
        kept as the source of a translation).
    :return: the result, or ``None`` if the media is not in the database.
    """
    return process_download(ctx, artifact, final_steps).result


def process_download(ctx: RunContext, artifact: Artifact, final_steps: bool = True, attempt: Attempt | None = None,
                     steps: tuple[Transform, ...] | None = None, stop_on_failure: bool = False) -> Processed:
    """Body of :func:`process_artifact`, with what a custom workflow needs.

    The recorded path and hearing impaired flag are those of the subtitle after the steps that ran before the
    recording, so a file renamed by the mods (removal of the HI tags) is recorded under its new name.

    :param ctx: run state; its media ids are filled here.
    :param artifact: saved subtitle; ``artifact.subtitle`` is required.
    :param final_steps: run the final steps; without them, only the publication follows the recording.
    :param attempt: attempt of a custom workflow that obtained the subtitle, stored in the history row.
    :param steps: steps to run instead of the final steps of the workflow.
    :param stop_on_failure: when a required step fails, return ``failed`` without announcing anything.
    :return: what processing gave.
    """
    # Imported here: subtitles.processing imports this module.
    from subtitles.processing import ProcessSubtitlesResult

    subtitle = artifact.subtitle
    downloaded_provider = subtitle.provider_name
    downloaded_language_code3 = _get_download_code3(subtitle)
    downloaded_language = language_from_alpha3(downloaded_language_code3)
    downloaded_language_code2 = alpha2_from_alpha3(downloaded_language_code3)
    downloaded_path = subtitle.storage_path
    language_forced = subtitle.language.forced if subtitle.language else False
    language_hi = subtitle.language.hi if subtitle.language else False
    if language_hi:
        modifier_string = " HI"
    elif language_forced:
        modifier_string = " forced"
    else:
        modifier_string = ""
    logging.debug(f'BAZARR Subtitles file saved to disk: {downloaded_path}')
    if not final_steps:
        # A translation source is a new download, even when an upgrade found it.
        action = "downloaded"
    elif ctx.is_upgrade:
        action = "upgraded"
    elif ctx.origin == "manual_pick":
        action = "manually downloaded"
    else:
        action = "downloaded"

    score = percent_score(subtitle.score, artifact.max_score)
    message = (f"{downloaded_language}{modifier_string} subtitles {action} from {downloaded_provider} with a score of "
               f"{score}%.")

    step_list = ctx.workflow.final_steps if steps is None else steps
    if not final_steps or not any(step.type == "sync" for step in step_list):
        # Logged by the synchronization step otherwise.
        logging.debug("Sync checker: %s", sync_checker)

    metadata = _media_metadata(ctx)
    if not metadata:
        return Processed(None)

    def _publish(final: Artifact) -> None:
        """Publish the subtitle once its final steps are done.

        :param final: the subtitle after the final steps.
        :return: None
        """
        finalize.publish(ctx.media_type, ctx.path, metadata, subtitle_path=final.path, language=downloaded_language)

    current = artifact
    if final_steps:
        pending, current = run_final_steps_and_file(ctx, artifact, _publish, steps=steps)
        if pending is None and stop_on_failure:
            return Processed(None, failed=True, artifact=current)
    else:
        pending = finalize.PendingPublication(lambda: _publish(artifact))

    recorded_path = downloaded_path
    if current.path != downloaded_path:
        recorded_path = current.path
        language_hi = bool(current.language.hi)

    try:
        reversed_path, reversed_subtitles_path = _announce(ctx, recorded_path)

        event_tracker.track_subtitles(provider=downloaded_provider, action=action, language=downloaded_language)

        result = ProcessSubtitlesResult(message=message,
                                        reversed_path=reversed_path,
                                        downloaded_language_code2=downloaded_language_code2,
                                        downloaded_provider=downloaded_provider,
                                        score=subtitle.score,
                                        forced=language_forced,
                                        subtitle_id=subtitle.id,
                                        reversed_subtitles_path=reversed_subtitles_path,
                                        hearing_impaired=language_hi,
                                        matched=list(subtitle.matches or []),
                                        not_matched=_not_matched(subtitle, ctx.media_type))
    except BaseException:
        # No result reaches the caller, so nothing will record it: publish what was saved anyway.
        if pending is not None:
            pending.run()
        raise
    result.pending_publication = pending
    _tag_workflow(ctx, result, attempt)
    return Processed(result, artifact=current)


def _announce(ctx: RunContext, subtitle_path: str) -> tuple[str, str]:
    """Send the UI events of a new result and return its paths as the history stores them.

    :param ctx: run state, with the media ids filled.
    :param subtitle_path: local path of the subtitle.
    :return: the video path and the subtitle path, reverse mapped.
    """
    if ctx.media_type == 'series':
        reversed_path = path_mappings.path_replace_reverse(ctx.path)
        reversed_subtitles_path = path_mappings.path_replace_reverse(subtitle_path)
        finalize.announce('series', ctx.sonarr_episode_id, ctx.sonarr_series_id)
    elif ctx.media_type == 'sports':
        reversed_path = path_mappings.path_replace_reverse_sports(ctx.path)
        reversed_subtitles_path = path_mappings.path_replace_reverse_sports(subtitle_path)
        finalize.announce('sports', ctx.sports_event_id, ctx.sportarr_league_id)
    else:
        reversed_path = path_mappings.path_replace_reverse_movie(ctx.path)
        reversed_subtitles_path = path_mappings.path_replace_reverse_movie(subtitle_path)
        finalize.announce('movie', ctx.radarr_id)
    return reversed_path, reversed_subtitles_path


def process_produced(ctx: RunContext, attempt: Attempt, artifact: Artifact,
                     steps: tuple[Transform, ...] | None = None, stop_on_failure: bool = False) -> Processed:
    """Run the final steps that precede the recording of a translated or extracted subtitle, and build its result.

    A translation is recorded with history action 6 and a score of ``translator.default_score``; a track extracted
    as the result of a custom workflow with history action 7 and a score of 100%. Both carry the workflow and the
    attempt. The recorded path and flags are those after the steps that ran before the recording.

    :param ctx: run state; its media ids are filled here.
    :param attempt: attempt that produced the subtitle.
    :param artifact: translated or extracted subtitle, with its ``history_action`` and ``description``.
    :param steps: steps to run instead of the final steps of the workflow.
    :param stop_on_failure: when a required step fails, return ``failed`` without announcing anything.
    :return: what processing gave.
    """
    # Imported here: subtitles.processing imports this module.
    from subtitles.processing import ProcessSubtitlesResult

    metadata = _media_metadata(ctx)
    if not metadata:
        return Processed(None)

    extracted = artifact.history_action == EXTRACTED_ACTION
    language = artifact.language if extracted else ctx.language.language
    language_name = language_from_alpha3(_get_download_code3(artifact))

    def _publish(final: Artifact) -> None:
        """Publish the subtitle once its final steps are done.

        :param final: the subtitle after the final steps.
        :return: None
        """
        finalize.publish(ctx.media_type, ctx.path, metadata, subtitle_path=final.path, language=language_name)

    pending, current = run_final_steps_and_file(ctx, artifact, _publish, steps=steps)
    if pending is None and stop_on_failure:
        return Processed(None, failed=True, artifact=current)
    hearing_impaired = bool(language.hi)
    if current.path != artifact.path:
        hearing_impaired = bool(current.language.hi)

    try:
        reversed_path, reversed_subtitles_path = _announce(ctx, current.path)
        if extracted:
            message = artifact.description or f"{language_name} subtitles extracted from an embedded track."
        else:
            message = artifact.description or f"Subtitles translated to {language_name}."
        result = ProcessSubtitlesResult(message=message,
                                        reversed_path=reversed_path,
                                        downloaded_language_code2=profile_code2(language) if extracted
                                        else ctx.language.code2,
                                        downloaded_provider=None,
                                        score=artifact.score,
                                        forced=language.forced,
                                        subtitle_id=None,
                                        reversed_subtitles_path=reversed_subtitles_path,
                                        hearing_impaired=hearing_impaired)
    except BaseException:
        # No result reaches the caller, so nothing will record it: publish what was saved anyway.
        if pending is not None:
            pending.run()
        raise
    result.history_action = EXTRACTED_ACTION if extracted else TRANSLATED_ACTION
    result.workflow_id = ctx.workflow.id
    result.workflow_attempt = attempt.snapshot()
    result.pending_publication = pending
    return Processed(result, artifact=current)


def _media_metadata(ctx: RunContext) -> Any:
    """Read the media row of the video path and fill the media ids of the run state.

    :param ctx: run state.
    :return: the database row, with what :func:`finalize.publish` reads; ``None`` if the media is unknown.
    """
    if ctx.media_type == 'series':
        metadata = database.execute(
            select(TableShows.imdbId, TableShows.tvdbId, TableEpisodes.sonarrSeriesId,
                   TableEpisodes.sonarrEpisodeId, TableEpisodes.season, TableEpisodes.episode)
            .join(TableShows)
            .where(TableEpisodes.path == path_mappings.path_replace_reverse(ctx.path))) \
            .first()
        if metadata:
            ctx.sonarr_series_id = metadata.sonarrSeriesId
            ctx.sonarr_episode_id = metadata.sonarrEpisodeId
    elif ctx.media_type == 'sports':
        metadata = database.execute(
            select(TableSportsEvents.id, TableSportsEvents.sportarrLeagueId, TableSportsEvents.season,
                   TableSportsEvents.episode)
            .where(TableSportsEvents.path == path_mappings.path_replace_reverse_sports(ctx.path))) \
            .first()
        if metadata:
            ctx.sportarr_league_id = metadata.sportarrLeagueId
            ctx.sports_event_id = metadata.id
    else:
        metadata = database.execute(
            select(TableMovies.radarrId, TableMovies.imdbId, TableMovies.tmdbId)
            .where(TableMovies.path == path_mappings.path_replace_reverse_movie(ctx.path))) \
            .first()
        if metadata:
            ctx.radarr_id = metadata.radarrId
    return metadata


def _not_matched(subtitle: Subtitle, media_type: MediaType) -> list[str]:
    """List the score criteria a subtitle did not match, for the history.

    :param subtitle: processed subtitle.
    :param media_type: series, movie or sports.
    :return: the unmatched criteria; empty for a hash match.
    """
    _, _, scores = _get_scores(media_type)

    if subtitle.matches and isinstance(subtitle.matches, set) and 'hash' not in subtitle.matches:
        return list(set(scores) - set(subtitle.matches))
    else:
        return []


def run_final_steps(ctx: RunContext, artifact: Artifact, publish: Publisher,
                    overrides: Mapping[str, StepRunner] | None = None,
                    hand_off: HandOff | None = None) -> finalize.PendingPublication | None:
    """Run the final steps of the workflow that precede the recording, and return what follows it.

    A result is recorded, then published. Steps up to the last ``required`` one run inline, a synchronization
    included. In the remaining steps, the first synchronization that will be queued as its own job splits them:
    the steps before it run now; the hand-off, the steps after it and ``publish`` are returned, to run once the
    caller recorded the result. Without such a synchronization, every remaining step runs now and only ``publish``
    is returned. So the synchronization job is only queued after the recording, and cannot start before it.

    If a step after the synchronization raises, ``publish`` still runs. If a step raises while no synchronization
    is to be queued, ``publish`` runs before the exception propagates, as nothing will record the result.

    The default workflow has no score condition of its own: its steps apply the thresholds of the settings, and
    the queued synchronization applies its threshold inside the job.

    :param ctx: run state, with the media ids filled.
    :param artifact: subtitle to process.
    :param publish: called once with the subtitle after the steps (Sonarr or Radarr, media servers, webhook).
    :param overrides: step runners replacing the default one of a step type (for example the upload command). A
        ``sync`` override runs the synchronization inline instead of handing it off.
    :param hand_off: replaces :func:`sync_step.hand_off` to queue the synchronization job (upload gives its own
        language code); it must run its callback exactly once, in the job or right away.
    :return: the pending publication to run after the recording, or ``None`` if a required step failed: nothing
        is published then.
    """
    return run_final_steps_and_file(ctx, artifact, publish, overrides, hand_off)[0]


def run_final_steps_and_file(
        ctx: RunContext, artifact: Artifact, publish: Publisher, overrides: Mapping[str, StepRunner] | None = None,
        hand_off: HandOff | None = None,
        steps: tuple[Transform, ...] | None = None) -> tuple[finalize.PendingPublication | None, Artifact]:
    """Body of :func:`run_final_steps`, also returning the subtitle after the steps that ran before the recording.

    :param ctx: run state, with the media ids filled.
    :param artifact: subtitle to process.
    :param publish: called once with the subtitle after the steps.
    :param overrides: step runners replacing the default one of a step type.
    :param hand_off: replaces :func:`sync_step.hand_off` to queue the synchronization job.
    :param steps: steps to run instead of the final steps of the workflow (a custom attempt adds the transforms
        that follow its last translation or required transform).
    :return: the pending publication (``None`` if a required step failed), and the subtitle as the steps that ran
        before the recording left it; at a failure, as the failed step got it.
    """
    custom = not ctx.workflow.is_default
    steps = ctx.workflow.final_steps if steps is None else steps
    required = [index for index, step in enumerate(steps) if step.required]
    head_length = required[-1] + 1 if required else 0

    for step in steps[:head_length]:
        outcome = _apply_step(ctx, artifact, step, overrides)
        if outcome.status == "failed" and step.required:
            return None, artifact
        artifact = outcome.artifact

    tail = steps[head_length:]
    sync_index = next((index for index, step in enumerate(tail)
                       if step.type == "sync" and "sync" not in (overrides or {})
                       and _score_allowed(ctx, artifact, step)), None)
    if sync_index is not None and not sync_step.will_hand_off(artifact, enabled_by_workflow=custom):
        # The job would not be queued: the synchronization is skipped and the following steps run now.
        tail = tail[:sync_index] + tail[sync_index + 1:]
        sync_index = None

    if sync_index is None:
        current = artifact
        try:
            for step in tail:
                current = _apply_step(ctx, current, step, overrides).artifact
        except BaseException:
            publish(current)
            raise
        final = current
        return finalize.PendingPublication(lambda: publish(final)), final

    for step in tail[:sync_index]:
        artifact = _apply_step(ctx, artifact, step, overrides).artifact
    synced = artifact
    remaining = tail[sync_index + 1:]
    after_sync = finalize.PendingPublication(lambda: _run_then_publish(ctx, synced, remaining, publish, overrides))
    queue_sync = hand_off or sync_step.hand_off

    def _sync_then_publish() -> None:
        """Hand the synchronization off, its job then runs the following steps and publishes.

        :return: None
        """
        try:
            queue_sync(ctx, synced, after_sync.run)
        except Exception:
            logging.exception(f'BAZARR Unable to queue the synchronization of {synced.path}')
            after_sync.run()

    return finalize.PendingPublication(_sync_then_publish), synced


def _run_then_publish(ctx: RunContext, artifact: Artifact, steps: tuple[Transform, ...], publish: Publisher,
                      overrides: Mapping[str, StepRunner] | None) -> None:
    """Run steps inline, then publish even if a step raised.

    :param ctx: run state.
    :param artifact: subtitle to process.
    :param steps: steps to run, in order.
    :param publish: publication of the subtitle.
    :param overrides: step runners replacing the default ones.
    :return: None
    """
    current = artifact
    # A copy: other languages of the run still use the context.
    ctx = replace(ctx, recorded=True)
    try:
        for step in steps:
            current = _apply_step(ctx, current, step, overrides).artifact
    finally:
        publish(current)


def _score_allowed(ctx: RunContext, artifact: Artifact, step: Transform) -> bool:
    """Tell whether the score condition of a step lets it run.

    :param ctx: run state.
    :param artifact: subtitle the step applies to.
    :param step: step to check.
    :return: always ``True`` for the default workflow, whose steps apply the thresholds of the settings.
    """
    if ctx.workflow.is_default:
        return True
    return is_score_allowed(step.max_score, percent_score(artifact.score, artifact.max_score), ctx.media_type)


def _apply_step(ctx: RunContext, artifact: Artifact, step: Transform,
                overrides: Mapping[str, StepRunner] | None = None) -> StepOutcome:
    """Run one step inline, unless its score condition skips it.

    :param ctx: run state.
    :param artifact: subtitle the step applies to.
    :param step: step to run; never a translation.
    :param overrides: step runners replacing the default ones.
    :return: the outcome of the step.
    """
    if not _score_allowed(ctx, artifact, step):
        return StepOutcome("skipped", artifact)
    runner = (overrides or {}).get(step.type) or _TRANSFORMS[step.type]
    if step.type == "sync":
        with _preserved_job_state(running_job_id.get() or ctx.job_id):
            return runner(ctx, artifact, step)
    return runner(ctx, artifact, step)


@contextmanager
def _preserved_job_state(job_id: int | None) -> Iterator[None]:
    """Restore the name and progress of a job after a step that changes them (inline synchronization).

    :param job_id: id of the running job; nothing is done without one.
    :return: context manager.
    """
    job = jobs_queue.get_job(job_id) if job_id else None
    if job is None:
        yield
        return
    name, value, maximum, message = job.job_name, job.progress_value, job.progress_max, job.progress_message
    try:
        yield
    finally:
        jobs_queue.update_job_name(job_id=job_id, new_job_name=name)
        jobs_queue.update_job_progress(job_id=job_id, progress_value=value, progress_max=maximum,
                                       progress_message=message)
