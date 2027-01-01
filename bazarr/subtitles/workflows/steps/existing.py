# coding=utf-8
"""Existing source of the custom workflows: a subtitle file the media already has, in the translation source language.

The attempt always has a translate step (the schema enforces it). Nothing is written by the source, and the file
is never removed, whatever the translate step says about its source: it existed before the attempt.
"""

import logging
import os
from dataclasses import replace

from subzero.language import Language

from app.database import get_sports_subtitles, get_subtitles
from subtitles.workflows.model import Artifact, Attempt, MediaType, RunContext
from subtitles.workflows.steps.translate import translation_source_language


def _external_files(media_type: MediaType, media_id: int | None) -> list[dict]:
    """Read the external subtitle files indexed for a media.

    :param media_type: series, movie or sports.
    :param media_id: Sonarr episode id, Radarr movie id or sports event id.
    :return: the indexed rows of external files that are on disk, as ``get_subtitles`` returns them.
    """
    if not media_id:
        return []
    if media_type == 'series':
        rows = get_subtitles(sonarr_episode_id=media_id)
    elif media_type == 'sports':
        rows = get_sports_subtitles(sports_event_id=media_id)
    else:
        rows = get_subtitles(radarr_id=media_id)
    return [row for row in rows
            if row['embedded_track_id'] is None and row['path'] and os.path.isfile(row['path'])]


def _indexed_files(ctx: RunContext) -> list[dict]:
    """Read the external subtitle files indexed for the media of the run.

    :param ctx: run state.
    :return: the rows of :func:`_external_files`.
    """
    attribute, media_id = {'series': ('sonarrEpisodeId', ctx.sonarr_episode_id),
                           'sports': ('sportsEventId', ctx.sports_event_id)}.get(ctx.media_type,
                                                                                 ('radarrId', ctx.radarr_id))
    return _external_files(ctx.media_type, getattr(ctx.video, attribute, None) or media_id)


def has_source_file(media_type: MediaType, media_id: int | None, code2: str) -> bool:
    """Tell whether a media has a subtitle file in a language, before its video is read.

    :param media_type: series, movie or sports.
    :param media_id: Sonarr episode id, Radarr movie id or sports event id.
    :param code2: code2 of the language.
    :return: ``True`` if there is one.
    """
    return any(row['code2'] == code2 for row in _external_files(media_type, media_id))


class ExistingSource:
    """Use a subtitle the media already has as the source of the translation."""

    def search(self, ctx: RunContext, attempt: Attempt) -> Artifact | None:
        """Find the file to translate, without writing anything.

        A translation source kept earlier in the run (``ctx.intermediates``) comes first. Then the indexed external
        files in the source language: forced files for a forced wanted subtitle and full ones for a full one, the
        file with the hearing impaired flag of the wanted subtitle first. A file found adds the attempt to
        ``ctx.found_sources``.

        :param ctx: run state.
        :param attempt: attempt being run.
        :return: the file, with no created path; ``None`` if there is none or the attempt does not translate.
        """
        transform = attempt.translate_transform
        if transform is None:
            logging.warning(f"BAZARR workflow attempt {attempt.id} skipped: the existing source needs a translation")
            return None
        source_language = translation_source_language(transform)
        if source_language == ctx.language.code2:
            return None
        wanted = ctx.language.language

        intermediate = ctx.intermediates.get(source_language)
        if intermediate is not None and bool(intermediate.language.forced) == bool(wanted.forced) \
                and os.path.isfile(intermediate.path):
            ctx.found_sources.add(attempt.id)
            return replace(intermediate, source=attempt.source, created_paths=[], backups={}, history_action=None,
                           description=None)

        from subtitles.embedded import _language_from_alpha2
        rows = [row for row in _indexed_files(ctx)
                if row['code2'] == source_language and bool(row['forced']) == bool(wanted.forced)]
        if not rows:
            logging.debug(f"BAZARR no existing {source_language} subtitle to translate for {ctx.path}")
            return None
        row = min(rows, key=lambda item: (bool(item['hi']) != bool(wanted.hi), item['path']))
        ctx.found_sources.add(attempt.id)
        language = Language.rebuild(_language_from_alpha2(source_language), forced=bool(row['forced']),
                                    hi=bool(row['hi']))
        return Artifact(path=row['path'],
                        language=language,
                        source=attempt.source,
                        provider=None,
                        score=None,
                        max_score=ctx.max_score,
                        subtitle=None)

    def fetch(self, ctx: RunContext, attempt: Attempt) -> list[Artifact]:
        """Return the file to translate. The translation itself is the attempt's translate step.

        :param ctx: run state.
        :param attempt: attempt being run.
        :return: the file, or an empty list.
        """
        artifact = self.search(ctx, attempt)
        return [artifact] if artifact is not None else []
