# coding=utf-8
# fmt: off

import logging

from collections.abc import Callable
from typing import Literal

from app.config import settings
from app.jobs_queue import jobs_queue, JobCanceled

SyncStatus = Literal["ok", "skipped", "failed"]


def sync_subtitles(video_path: str,
                   srt_path: str,
                   srt_lang: str,
                   forced: bool,
                   hi: bool,
                   percent_score: float | str | None,
                   sonarr_series_id: int | None = None,
                   sonarr_episode_id: int | None = None,
                   radarr_id: int | None = None,
                   sportarr_league_id: int | None = None,
                   sports_event_id: int | None = None,
                   job_id: int | None = None,
                   max_offset_seconds: str | None = None,
                   gss: bool | None = None,
                   no_fix_framerate: bool | None = None,
                   reference: str | None = None,
                   force_sync: bool = False,
                   callback: Callable[[], None] | None = None,
                   quality_min_score: float | str | None = None,
                   quality_max_offset_seconds: int | str | None = None,
                   quality_max_framerate_deviation: float | str | None = None,
                   apply_global_threshold: bool = True,
                   enabled_by_workflow: bool = False) -> bool:
    """
    Synchronize a subtitles file in its own job, then run the callback.

    Without a job id, the call is queued as a synchronization job and returns at once. The callback runs exactly
    once: right away when the synchronization is disabled, else once the job is done, even if the synchronization
    was skipped, failed or canceled.

    :param video_path: path of the video file.
    :param srt_path: path of the subtitles file, replaced when the synchronization succeeds.
    :param srt_lang: two letter language code of the subtitles.
    :param forced: True for forced subtitles, which are never synchronized.
    :param hi: True for hearing impaired subtitles.
    :param percent_score: subtitles score in percent, compared to the global threshold.
    :param sonarr_series_id: Sonarr series id, for an episode.
    :param sonarr_episode_id: Sonarr episode id, for an episode.
    :param radarr_id: Radarr movie id, for a movie.
    :param sportarr_league_id: Sportarr league id, for a sports event.
    :param sports_event_id: Sportarr event id, for a sports event.
    :param job_id: id of the running job; ``None`` queues the job.
    :param max_offset_seconds: maximum offset; None uses the settings value.
    :param gss: use golden section search; None uses the settings value.
    :param no_fix_framerate: do not fix the framerate; None uses the settings value.
    :param reference: audio or subtitles track, or subtitles file, to synchronize against.
    :param force_sync: manual request: synchronize even if disabled in settings, without forcing audio reference.
    :param callback: what follows the synchronization (later steps, publication).
    :param quality_min_score: minimum alignment score; None uses the settings value.
    :param quality_max_offset_seconds: maximum accepted offset; None uses the settings value.
    :param quality_max_framerate_deviation: maximum framerate deviation; None uses the settings value.
    :param apply_global_threshold: apply the global score threshold; False when a workflow decided about scores.
    :param enabled_by_workflow: True when a custom workflow asked for the synchronization, so the global enable
        setting does not apply.
    :return: True if the file was synchronized; False if the job was queued or nothing was synchronized.
    :raises JobCanceled: if the job is canceled during the synchronization or the callback.
    """
    if not settings.subsync.use_subsync and not force_sync and not enabled_by_workflow:
        logging.debug('BAZARR automatic syncing is disabled in settings. Skipping sync routine.')
        _run_callback(callback, srt_path)
        return False

    if not job_id:
        jobs_queue.add_job_from_function(f"Syncing {srt_path}", is_progress=True, is_cancellable=True)
        return False

    jobs_queue.update_job_name(job_id=job_id, new_job_name=f"Syncing {srt_path}")

    try:
        return perform_sync(video_path=video_path, srt_path=srt_path, srt_lang=srt_lang, forced=forced, hi=hi,
                            percent_score=percent_score, sonarr_series_id=sonarr_series_id,
                            sonarr_episode_id=sonarr_episode_id, radarr_id=radarr_id,
                            sportarr_league_id=sportarr_league_id, sports_event_id=sports_event_id,
                            job_id=job_id,
                            max_offset_seconds=max_offset_seconds, gss=gss, no_fix_framerate=no_fix_framerate,
                            reference=reference, force_sync=force_sync, quality_min_score=quality_min_score,
                            quality_max_offset_seconds=quality_max_offset_seconds,
                            quality_max_framerate_deviation=quality_max_framerate_deviation,
                            apply_global_threshold=apply_global_threshold,
                            enabled_by_workflow=enabled_by_workflow) == "ok"
    finally:
        # always run the callback (ex: post-processing and notifications) once the sync job is done, even if the sync
        # was skipped, failed or canceled, so it isn't lost now that sync runs in its own job
        _run_callback(callback, srt_path)


def _run_callback(callback: Callable[[], None] | None, srt_path: str) -> None:
    """
    Run the callback of a synchronization, logging its errors.

    :param callback: what follows the synchronization, if any.
    :param srt_path: path of the subtitles file, for the log.
    :return: None
    :raises JobCanceled: if a step of the callback was canceled: the job ends as canceled.
    """
    if callback and callable(callback):
        try:
            callback()
        except JobCanceled:
            raise
        except Exception:
            logging.exception(f'BAZARR an exception occurs while running the post-sync callback for this '
                              f'subtitle file: {srt_path}')


def perform_sync(video_path: str,
                 srt_path: str,
                 srt_lang: str,
                 forced: bool,
                 hi: bool,
                 percent_score: float | str | None,
                 sonarr_series_id: int | None = None,
                 sonarr_episode_id: int | None = None,
                 radarr_id: int | None = None,
                 sportarr_league_id: int | None = None,
                 sports_event_id: int | None = None,
                 job_id: int | None = None,
                 max_offset_seconds: str | None = None,
                 gss: bool | None = None,
                 no_fix_framerate: bool | None = None,
                 reference: str | None = None,
                 force_sync: bool = False,
                 quality_min_score: float | str | None = None,
                 quality_max_offset_seconds: int | str | None = None,
                 quality_max_framerate_deviation: float | str | None = None,
                 apply_global_threshold: bool = True,
                 enabled_by_workflow: bool = False,
                 record_history: bool = True) -> SyncStatus:
    """
    Synchronize a subtitles file inline, in the caller's thread. No job is queued and no callback is run.

    :param video_path: path of the video file.
    :param srt_path: path of the subtitles file, replaced when the synchronization succeeds.
    :param srt_lang: two letter language code of the subtitles.
    :param forced: True for forced subtitles, which are never synchronized.
    :param hi: True for hearing impaired subtitles.
    :param percent_score: subtitles score in percent, compared to the global threshold.
    :param sonarr_series_id: Sonarr series id, for an episode.
    :param sonarr_episode_id: Sonarr episode id, for an episode.
    :param radarr_id: Radarr movie id, for a movie.
    :param sportarr_league_id: Sportarr league id, for a sports event.
    :param sports_event_id: Sportarr event id, for a sports event.
    :param job_id: id of the running job whose name and progress are updated, if any.
    :param max_offset_seconds: maximum offset; None uses the settings value.
    :param gss: use golden section search; None uses the settings value.
    :param no_fix_framerate: do not fix the framerate; None uses the settings value.
    :param reference: audio or subtitles track, or subtitles file, to synchronize against.
    :param force_sync: manual request: synchronize even if disabled in settings, without forcing audio reference.
    :param quality_min_score: minimum alignment score; None uses the settings value.
    :param quality_max_offset_seconds: maximum accepted offset; None uses the settings value.
    :param quality_max_framerate_deviation: maximum framerate deviation; None uses the settings value.
    :param apply_global_threshold: apply the global score threshold; False when the caller decides about scores.
    :param enabled_by_workflow: True when a workflow asked for the synchronization, so the global enable
        setting does not apply.
    :param record_history: write the history entry; False for a file which is not kept.
    :return: "ok" if the file was synchronized, "skipped" if no synchronization was attempted, "failed" if it
        was attempted and not accepted.
    :raises JobCanceled: if the job is canceled during the synchronization.
    """
    if not settings.subsync.use_subsync and not force_sync and not enabled_by_workflow:
        logging.debug('BAZARR automatic syncing is disabled in settings. Skipping sync routine.')
        return "skipped"

    if forced:
        logging.debug('BAZARR cannot sync forced subtitles. Skipping sync routine.')
    else:
        logging.debug(f'BAZARR automatic syncing is enabled in settings. We\'ll try to sync this '
                      f'subtitles: {srt_path}.')
        # A sports event is scored as an episode, so it uses the episode
        # threshold. The movie one is on a different scale.
        if sonarr_episode_id or sports_event_id:
            use_subsync_threshold = settings.subsync.use_subsync_threshold
            subsync_threshold = settings.subsync.subsync_threshold
        else:
            use_subsync_threshold = settings.subsync.use_subsync_movie_threshold
            subsync_threshold = settings.subsync.subsync_movie_threshold

        threshold_float = _float_or_default(
            subsync_threshold,
            default=100.0,
            warning_label="subsync threshold",
        )
        percent_score_float = _float_or_default(
            percent_score,
            default=0.0,
            warning_label="subtitles score",
        )

        if not apply_global_threshold or not use_subsync_threshold or percent_score_float <= threshold_float:
            if max_offset_seconds is None:
                max_offset_seconds = str(settings.subsync.max_offset_seconds)
            if no_fix_framerate is None:
                no_fix_framerate = settings.subsync.no_fix_framerate
            if gss is None:
                gss = settings.subsync.gss
            if quality_min_score is None:
                quality_min_score = settings.subsync.quality_min_score
            if quality_max_offset_seconds is None:
                quality_max_offset_seconds = settings.subsync.quality_max_offset_seconds
            if quality_max_framerate_deviation is None:
                quality_max_framerate_deviation = settings.subsync.quality_max_framerate_deviation

            subsync = _create_subsyncer()
            sync_kwargs = {
                'video_path': video_path,
                'srt_path': srt_path,
                'srt_lang': srt_lang,
                'forced': forced,
                'hi': hi,
                'max_offset_seconds': max_offset_seconds,
                'no_fix_framerate': no_fix_framerate,
                'gss': gss,
                'reference': reference,
                'sonarr_series_id': sonarr_series_id,
                'sonarr_episode_id': sonarr_episode_id,
                'radarr_id': radarr_id,
                'sportarr_league_id': sportarr_league_id,
                'sports_event_id': sports_event_id,
                'job_id': job_id,
                'force_sync': force_sync,
                'quality_min_score': quality_min_score,
                'quality_max_offset_seconds': quality_max_offset_seconds,
                'quality_max_framerate_deviation': quality_max_framerate_deviation,
                'record_history': record_history,
            }
            try:
                subsync.sync(**sync_kwargs)
            except JobCanceled:
                logging.info(f'BAZARR subtitles synchronization canceled by user: {srt_path}')
                if job_id:
                    jobs_queue.update_job_name(job_id=job_id, new_job_name=f"Sync canceled {srt_path}")
                raise
            except Exception:
                logging.exception(f'BAZARR an unhandled exception occurs during the synchronization process for this '
                                  f'subtitle file: {srt_path}')
                success = False
            else:
                # sync() swallows its own errors and leaves sync_result unset; only an accepted alignment is a success
                success = bool(subsync.sync_result and subsync.sync_result.get('sync_was_successful'))
            if job_id:
                jobs_queue.update_job_progress(job_id=job_id, progress_value="max")
                jobs_queue.update_job_name(job_id=job_id,
                                           new_job_name=f"{'Synced' if success else 'Sync failed'} {srt_path}")
            return "ok" if success else "failed"
        else:
            logging.debug(f"BAZARR subsync skipped because subtitles score isn't below this "
                          f"threshold value: {subsync_threshold}%")

    return "skipped"


def _float_or_default(value, default, warning_label):
    try:
        return float(value)
    except (TypeError, ValueError):
        logging.warning(f"BAZARR invalid {warning_label} value: {value}, using default {default}")
        return default


def _create_subsyncer():
    if settings.subsync.engine == 'lapse':
        from subtitles.tools.lapse import LapseSyncer

        return LapseSyncer()

    from subtitles.tools.subsyncer import SubSyncer

    return SubSyncer()
