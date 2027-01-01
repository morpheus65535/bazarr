# coding=utf-8
"""Translation step of the subtitle workflows."""

import logging

from subzero.language import Language

from app.config import settings
from app.jobs_queue import JobCanceled
from languages.custom_lang import CustomLanguage
from languages.get_languages import alpha2_from_alpha3
from subtitles.tools.translate.main import TranslatedFile, translate_to_file
from subtitles.workflows.model import Artifact, MediaType, RunContext, StepOutcome, Transform
from subtitles.workflows.steps.source_text import utf8_source

#: History action of a translated subtitle.
TRANSLATED_ACTION = 6


def profile_code2(language: Language) -> str:
    """Return the code2 of a language as profiles, the translator and the HI/forced lookup use it.

    A custom language returns its own code (pb, zt or ea). Any other language returns the alpha2 of its alpha3.
    ``alpha2_from_alpha3`` alone would turn Portuguese (Brazil) into pt.

    :param language: the subzero language to convert.
    :return: the two-letter code used in profiles.
    """
    custom = CustomLanguage.from_value(language.basename, "language")
    return custom.alpha2 if custom else alpha2_from_alpha3(language.alpha3)


def translation_media_type(media_type: MediaType) -> str:
    """Return the media type as the translation tools name it: a series item is an episode.

    :param media_type: series, movie or sports.
    :return: ``episode``, ``movie`` or ``sports``.
    """
    return {'series': 'episode', 'sports': 'sports'}.get(media_type, 'movie')


def translation_source_language(transform: Transform) -> str:
    """Return the code2 of the language a translate step translates from.

    :param transform: translate step.
    :return: its own source language, else the global fallback source language.
    """
    return transform.from_language or settings.translator.translate_fallback_source_language


def source_for(language: Language, wanted: Language) -> Language:
    """Return the language to obtain as a translation source: forced for a forced wanted subtitle.

    A forced subtitle holds only the foreign parts, so a full one is never translated into it.

    :param language: translation source language.
    :param wanted: wanted language, with its forced flag.
    :return: the source language, with the forced flag of the wanted one.
    """
    return Language.rebuild(language, forced=True) if wanted.forced else language


def intermediate_key(source_language: str, wanted: Language) -> tuple[str, bool]:
    """Return the key of a translation source in ``RunContext.intermediates``.

    :param source_language: code2 of the source language.
    :param wanted: wanted language, with its forced flag.
    :return: the source language and whether the source is a forced one.
    """
    return source_language, bool(wanted.forced)


def translate_fallback_source(video_path: str, source_srt_file: str, from_lang: str, to_lang: str, forced: bool,
                              hi: bool, media_type: str, sonarr_series_id: int | None,
                              sonarr_episode_id: int | None, radarr_id: int | None, original_format: bool,
                              job_id: int | None, sportarr_league_id: int | None = None,
                              sports_event_id: int | None = None) -> TranslatedFile | None:
    """Translate a source subtitle inline, in the running job, without recording it.

    The job is not renamed and no history is written: the engine records the translation as a result of its own
    (indexing, history, notification) once its final steps ran.

    :param video_path: path of the video file.
    :param source_srt_file: path of the subtitle to translate.
    :param from_lang: code2 of the source language.
    :param to_lang: code2 of the target language.
    :param forced: whether the wanted subtitle is forced.
    :param hi: whether the wanted subtitle is for the hearing impaired.
    :param media_type: ``episode``, ``movie`` or ``sports``.
    :param sonarr_series_id: Sonarr series id, for an episode.
    :param sonarr_episode_id: Sonarr episode id, for an episode.
    :param radarr_id: Radarr movie id, for a movie.
    :param original_format: keep the source subtitle format.
    :param job_id: id of the running job.
    :param sportarr_league_id: Sportarr league id, for a sports event.
    :param sports_event_id: Sportarr event id, for a sports event.
    :return: the translated file with its history description; ``None`` if the translator wrote nothing.
    :raises JobCanceled: if the job is canceled during the translation.
    """
    # Imported here: subtitles.embedded imports the workflow steps.
    from subtitles.embedded import _language_from_alpha2
    with utf8_source(source_srt_file, _language_from_alpha2(from_lang)) as readable_file:
        translated = translate_to_file(
            video_path=video_path,
            source_srt_file=readable_file,
            from_lang=from_lang,
            to_lang=to_lang,
            forced=forced,
            hi=hi,
            media_type=media_type,
            sonarr_series_id=sonarr_series_id,
            sonarr_episode_id=sonarr_episode_id,
            radarr_id=radarr_id,
            original_format=original_format,
            job_id=job_id,
            sportarr_league_id=sportarr_league_id,
            sports_event_id=sports_event_id)
    if not translated or not translated.path or translated.history is None:
        return None
    return translated


def translated_artifact(ctx: RunContext, translated: TranslatedFile, source: str) -> Artifact:
    """Describe a translation into the wanted language, scored ``translator.default_score``.

    :param ctx: run state.
    :param translated: the translated file, with its history description.
    :param source: source type of the attempt.
    :return: the artifact of the translated file.
    """
    return Artifact(path=translated.path,
                    language=ctx.language.language,
                    source=source,
                    provider=None,
                    score=int((ctx.translation_score / 100) * ctx.max_score),
                    max_score=ctx.max_score,
                    subtitle=None,
                    history_action=TRANSLATED_ACTION,
                    description=translated.history.message if translated.history is not None else None)


class TranslateStep:
    """Translate the file of a source into the wanted language. The source file is kept."""

    def applies(self, ctx: RunContext, artifact: Artifact, transform: Transform) -> bool:
        """Tell whether the step translates an artifact: it is in the source language, the wanted one is not.

        :param ctx: run state.
        :param artifact: file to translate.
        :param transform: translate step settings.
        :return: ``True`` if :meth:`apply` would translate the artifact.
        """
        source_language = translation_source_language(transform)
        return ctx.language.code2 != source_language and profile_code2(artifact.language) == source_language

    def apply(self, ctx: RunContext, artifact: Artifact, transform: Transform) -> StepOutcome:
        """Translate an artifact that is in the source language of the step.

        An artifact in another language is left alone: it is either a regular subtitle or already translated.

        :param ctx: run state.
        :param artifact: file to translate.
        :param transform: translate step settings.
        :return: ``ok`` with the translated artifact, else ``skipped`` or ``failed`` with the input one.
        :raises JobCanceled: if the job is canceled during the translation.
        """
        if not self.applies(ctx, artifact, transform):
            return StepOutcome("skipped", artifact)
        source_language = translation_source_language(transform)
        to_language = ctx.language.code2

        video = ctx.video
        try:
            translated = translate_fallback_source(
                video_path=ctx.path,
                source_srt_file=artifact.path,
                from_lang=source_language,
                to_lang=to_language,
                forced=ctx.language.language.forced,
                hi=ctx.language.language.hi,
                media_type=translation_media_type(ctx.media_type),
                sonarr_series_id=getattr(video, 'sonarrSeriesId', None),
                sonarr_episode_id=getattr(video, 'sonarrEpisodeId', None),
                radarr_id=getattr(video, 'radarrId', None),
                sportarr_league_id=getattr(video, 'sportarrLeagueId', None),
                sports_event_id=getattr(video, 'sportsEventId', None),
                original_format=ctx.original_format,
                job_id=ctx.job_id)
        except JobCanceled:
            raise
        except Exception as e:
            logging.exception('BAZARR failed translating fallback subtitle; keeping downloaded source subtitle')
            return StepOutcome("failed", artifact, str(e))

        if not translated:
            return StepOutcome("failed", artifact, "No translation was written")
        return StepOutcome("ok", translated_artifact(ctx, translated, artifact.source))
