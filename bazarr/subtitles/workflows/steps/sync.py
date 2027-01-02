# coding=utf-8
"""Synchronization transform, moved from ``subtitles.processing``.

It can run inline (``apply``) or be handed off to its own job (``hand_off``), which is what the default flow does.
The score thresholds of the settings are applied by ``subtitles.sync`` itself.
"""

import logging
from collections.abc import Callable

from app.config import settings, sync_checker
from app.jobs_queue import running_job_id
from languages.get_languages import alpha2_from_alpha3
from subliminal_patch.subtitle import Subtitle
from subtitles.sync import perform_sync, sync_subtitles
from subtitles.utils import _get_download_code3
from subtitles.workflows.conditions import percent_score
from subtitles.workflows.limits import sync_limiter
from subtitles.workflows.model import Artifact, RunContext, StepOutcome, Transform


def media_ids(ctx: RunContext) -> dict[str, int | None]:
    """Return the ids of the media as the synchronization functions take them.

    :param ctx: run state.
    :return: keyword arguments naming the episode, sports event or movie.
    """
    if ctx.media_type == "series":
        return {"sonarr_series_id": ctx.sonarr_series_id, "sonarr_episode_id": ctx.sonarr_episode_id}
    if ctx.media_type == "sports":
        return {"sportarr_league_id": ctx.sportarr_league_id, "sports_event_id": ctx.sports_event_id}
    return {"radarr_id": ctx.radarr_id}


def language_details(artifact: Artifact) -> tuple[str, bool, bool]:
    """Return the language of an artifact as the post download steps use it.

    A provider subtitle keeps its own language object, as before the workflows.

    :param artifact: subtitle file.
    :return: the three letter code, the forced flag and the hearing impaired flag.
    """
    item = artifact.subtitle if artifact.subtitle is not None else artifact
    language = item.language
    return (_get_download_code3(item),
            language.forced if language else False,
            language.hi if language else False)


def should_sync(subtitle: Subtitle | None, enabled_by_workflow: bool = False) -> bool:
    """Tell whether a subtitle is to be synchronized, before any score threshold.

    :param subtitle: provider subtitle given to the sync checker; ``None`` (uploaded, translated or extracted
        file) is not checked.
    :param enabled_by_workflow: the workflow asks for the synchronization, so the global enable setting does not
        apply.
    :return: ``True`` if synchronization must be attempted.
    """
    logging.debug("Sync checker: %s", sync_checker)
    if not (enabled_by_workflow or settings.subsync.use_subsync):
        return False
    return subtitle is None or sync_checker(subtitle) is True


def sync_or_continue(subtitle: Subtitle | None,
                     callback: Callable[[], None],
                     video_path: str,
                     srt_path: str,
                     srt_lang: str,
                     forced: bool,
                     hi: bool,
                     percent_score: float,
                     sonarr_series_id: int | None = None,
                     sonarr_episode_id: int | None = None,
                     radarr_id: int | None = None,
                     sportarr_league_id: int | None = None,
                     sports_event_id: int | None = None,
                     enabled_by_workflow: bool = False) -> bool:
    """Queue the synchronization job which then runs ``callback``, or run ``callback`` now.

    Sync runs in its own job so the caller isn't blocked and many syncs can run in parallel (up to
    subsync.concurrent_syncs). What must see the synced file therefore belongs in ``callback``, which runs exactly
    once in both cases. The score threshold is only checked inside the job.

    :param subtitle: provider subtitle given to the sync checker, if any.
    :param callback: what follows the synchronization.
    :param video_path: path of the video file.
    :param srt_path: path of the subtitles file.
    :param srt_lang: two letter language code of the subtitles.
    :param forced: forced subtitles.
    :param hi: hearing impaired subtitles.
    :param percent_score: subtitles score in percent.
    :param sonarr_series_id: Sonarr series id, for an episode.
    :param sonarr_episode_id: Sonarr episode id, for an episode.
    :param radarr_id: Radarr movie id, for a movie.
    :param sportarr_league_id: Sportarr league id, for a sports event.
    :param sports_event_id: Sportarr event id, for a sports event.
    :param enabled_by_workflow: a custom workflow asks for the synchronization: the global enable setting and score
        threshold do not apply, the workflow already checked its own.
    :return: ``True`` if a job was requested, ``False`` if ``callback`` already ran.
    """
    if not should_sync(subtitle, enabled_by_workflow=enabled_by_workflow):
        callback()
        return False

    ids = {key: value for key, value in (("sonarr_series_id", sonarr_series_id),
                                         ("sonarr_episode_id", sonarr_episode_id),
                                         ("radarr_id", radarr_id),
                                         ("sportarr_league_id", sportarr_league_id),
                                         ("sports_event_id", sports_event_id)) if value is not None}
    if enabled_by_workflow:
        ids.update(apply_global_threshold=False, enabled_by_workflow=True)
    sync_subtitles(video_path=video_path, srt_path=srt_path, forced=forced, hi=hi, srt_lang=srt_lang,
                   percent_score=percent_score, callback=callback, **ids)
    return True


def will_hand_off(artifact: Artifact, enabled_by_workflow: bool = False) -> bool:
    """Tell whether :func:`hand_off` would queue a synchronization job for an artifact.

    The engine asks before the result is recorded, so the steps that follow a synchronization run before the
    recording when no job will be queued. The score threshold of the settings is still only checked inside the job.

    :param artifact: file to synchronize.
    :param enabled_by_workflow: a custom workflow asks for the synchronization, whatever the global setting.
    :return: ``True`` if a synchronization job is to be queued.
    """
    return should_sync(artifact.subtitle, enabled_by_workflow=enabled_by_workflow)


def hand_off(ctx: RunContext, artifact: Artifact, callback: Callable[[], None]) -> bool:
    """Synchronize an artifact in its own job, or go on directly if it is not to be synchronized.

    For the default workflow, the queued job follows the global settings (enabled and score thresholds). A custom
    workflow enables the synchronization by itself and its score condition was checked by the engine, so the job
    applies neither.

    :param ctx: run state.
    :param artifact: file to synchronize.
    :param callback: the rest of the workflow, run exactly once.
    :return: ``True`` if a job was requested, ``False`` if ``callback`` already ran.
    """
    code3, forced, hi = language_details(artifact)
    return sync_or_continue(subtitle=artifact.subtitle,
                            callback=callback,
                            video_path=ctx.path,
                            srt_path=artifact.path,
                            srt_lang=alpha2_from_alpha3(code3),
                            forced=forced,
                            hi=hi,
                            percent_score=percent_score(artifact.score, artifact.max_score),
                            enabled_by_workflow=not ctx.workflow.is_default,
                            **media_ids(ctx))


def apply(ctx: RunContext, artifact: Artifact, transform: Transform) -> StepOutcome:
    """Synchronize an artifact inline, in the running job.

    The default workflow keeps the global enable setting and score thresholds. A custom workflow has its own score
    condition, already checked by the engine, and enables the synchronization by itself.

    :param ctx: run state.
    :param artifact: file to synchronize, replaced in place on success.
    :param transform: step settings.
    :return: the outcome; the artifact is unchanged.
    :raises JobCanceled: if the job is canceled while waiting or synchronizing.
    """
    custom = not ctx.workflow.is_default
    if not should_sync(artifact.subtitle, enabled_by_workflow=custom):
        return StepOutcome("skipped", artifact)

    code3, forced, hi = language_details(artifact)
    # After a queued synchronization, this step runs in that job and not in the one of the run.
    job_id = running_job_id.get() or ctx.job_id
    with sync_limiter.acquire(job_id):
        status = perform_sync(video_path=ctx.path,
                              srt_path=artifact.path,
                              srt_lang=alpha2_from_alpha3(code3),
                              forced=forced,
                              hi=hi,
                              percent_score=percent_score(artifact.score, artifact.max_score),
                              job_id=job_id,
                              apply_global_threshold=not custom,
                              enabled_by_workflow=custom,
                              record_history=not (artifact.temporary or artifact.discarded),
                              **media_ids(ctx))
    return StepOutcome(status, artifact)
