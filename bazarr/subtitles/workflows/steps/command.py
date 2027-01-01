# coding=utf-8
"""Custom command transform, moved from ``subtitles.processing``."""

import logging

from app.config import settings
from languages.get_languages import alpha2_from_alpha3, alpha2_from_language, alpha3_from_language, language_from_alpha3
from subtitles.post_processing import postprocessing
from subtitles.workflows.conditions import percent_score as to_percent
from subtitles.workflows.model import Artifact, MediaType, RunContext, StepOutcome, StepStatus, Transform
from subtitles.workflows.steps.sync import language_details
from utilities.post_processing import pp_replace, set_chmod


def run_command(command: str,
                media_type: MediaType,
                path: str,
                subtitle_path: str,
                language: str | None,
                language_code2: str | None,
                language_code3: str | None,
                audio_language: str | None,
                audio_language_code2: str | None,
                audio_language_code3: str | None,
                score: float,
                subtitle_id: object,
                provider: str | None,
                uploader: str | None,
                release_info: object,
                series_id: int | str | None,
                episode_id: int | str | None,
                apply_global_threshold: bool = True) -> StepStatus:
    """Run the custom command on a subtitle file, then set the file permissions.

    :param command: command text with its placeholders.
    :param media_type: series, movie or sports.
    :param path: path of the video file.
    :param subtitle_path: path of the subtitles file.
    :param language: name of the subtitles language.
    :param language_code2: two letter code of the subtitles language.
    :param language_code3: three letter code of the subtitles language.
    :param audio_language: name of the audio language.
    :param audio_language_code2: two letter code of the audio language.
    :param audio_language_code3: three letter code of the audio language.
    :param score: subtitles score in percent.
    :param subtitle_id: provider id of the subtitles.
    :param provider: provider name.
    :param uploader: uploader name.
    :param release_info: release information of the subtitles.
    :param series_id: series or league id, empty for a movie.
    :param episode_id: episode, sports event or movie id.
    :param apply_global_threshold: skip the command when the score reaches the threshold of the settings.
    :return: ``skipped`` because of the threshold, else ``ok`` or ``failed`` from the exit code.
    """
    args = pp_replace(command, path, subtitle_path, language, language_code2, language_code3, audio_language,
                      audio_language_code2, audio_language_code3, score, subtitle_id, provider, uploader,
                      release_info, series_id, episode_id)

    if apply_global_threshold:
        if media_type in ('series', 'sports'):
            # A sports event is scored as an episode, so it uses the episode
            # threshold. The movie one is on a different scale.
            use_pp_threshold = settings.general.use_postprocessing_threshold
            pp_threshold = int(settings.general.postprocessing_threshold)
        else:
            use_pp_threshold = settings.general.use_postprocessing_threshold_movie
            pp_threshold = int(settings.general.postprocessing_threshold_movie)

        if use_pp_threshold and not score < pp_threshold:
            logging.debug(f"BAZARR post-processing skipped because subtitles score isn't below this "
                          f"threshold value: {pp_threshold}%")
            return "skipped"

    logging.debug(f"BAZARR Using post-processing command: {args}")
    success = postprocessing(args, path)
    set_chmod(subtitles_path=subtitle_path)
    return "ok" if success else "failed"


def apply(ctx: RunContext, artifact: Artifact, transform: Transform) -> StepOutcome:
    """Run the command of a step on an artifact.

    The default workflow keeps the global enable setting and score thresholds, except that an upload has no
    threshold. A custom workflow's score condition is checked by the engine only. Errors building
    the command or setting permissions are not caught.

    :param ctx: run state.
    :param artifact: file given to the command.
    :param transform: step settings; without a command text, ``general.postprocessing_cmd`` is used.
    :return: the outcome; the artifact is unchanged.
    """
    is_default = ctx.workflow.is_default
    if is_default and settings.general.use_postprocessing is not True:
        return StepOutcome("skipped", artifact)

    command = transform.command if transform.command is not None else settings.general.postprocessing_cmd
    code3, _, _ = language_details(artifact)
    subtitle = artifact.subtitle

    if ctx.media_type == "series":
        series_id, episode_id = ctx.sonarr_series_id, ctx.sonarr_episode_id
    elif ctx.media_type == "sports":
        series_id, episode_id = ctx.sportarr_league_id, ctx.sports_event_id
    else:
        series_id, episode_id = "", ctx.radarr_id

    status = run_command(command=command,
                         media_type=ctx.media_type,
                         path=ctx.path,
                         subtitle_path=artifact.path,
                         language=language_from_alpha3(code3),
                         language_code2=alpha2_from_alpha3(code3),
                         language_code3=code3,
                         audio_language=ctx.audio_language,
                         audio_language_code2=alpha2_from_language(ctx.audio_language),
                         audio_language_code3=alpha3_from_language(ctx.audio_language),
                         score=to_percent(artifact.score, artifact.max_score),
                         # A missing value is an empty one: None would reach the command as a text.
                         subtitle_id=subtitle.id if subtitle is not None else "",
                         provider=(subtitle.provider_name if subtitle is not None else artifact.provider) or "",
                         uploader=(subtitle.uploader if subtitle is not None else None) or "",
                         release_info=(subtitle.release_info if subtitle is not None else None) or "",
                         series_id=series_id,
                         episode_id=episode_id,
                         apply_global_threshold=is_default and ctx.origin != "upload")
    return StepOutcome(status, artifact)
