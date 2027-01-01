# coding=utf-8
"""Providers source of the subtitle workflows: search the provider pool and save what it returns."""

import logging
import os
import sys
from dataclasses import dataclass, field
from typing import Any

from subliminal_patch.core import save_subtitles
from subliminal_patch.core_persistent import download_best_subtitles
from subliminal_patch.exceptions import SubtitleNotSaved
from subliminal_patch.subtitle import Subtitle
from subzero.language import Language

from app.config import settings
from app.get_providers import blacklist_subtitle
from subtitles.embedded import _language_from_alpha2
from subtitles.workflows.model import Artifact, Attempt, MediaType, RunContext
from subtitles.workflows.steps.translate import source_for, translation_source_language
from utilities.helper import force_unicode, get_target_folder


@dataclass(frozen=True)
class SaveResult:
    """What saving downloaded subtitles did.

    :ivar artifacts: one artifact per saved subtitle.
    :ivar saved: a save succeeded, even one that wrote no subtitle. The run then counts as having saved.
    """

    artifacts: list[Artifact] = field(default_factory=list)
    saved: bool = False


def parse_language_object(language: Language | str) -> str:
    """Format a language for the logs, with its hi and forced flags.

    :param language: subzero language, or a value returned as is.
    :return: the text naming the language.
    """
    if isinstance(language, Language):
        hi = ":hi" if language.hi else ""
        forced = ":forced" if language.forced else ""
        return language.basename + hi + forced
    else:
        return language


class _ExcludingPool:
    """A provider pool that leaves out some subtitles when listing, without changing the shared pool.

    :ivar excluded: ``(provider, subtitle id)`` pairs left out.
    """

    def __init__(self, pool: Any, excluded: frozenset[tuple[str | None, str]]) -> None:
        """Wrap a pool.

        :param pool: the shared provider pool.
        :param excluded: ``(provider, subtitle id)`` pairs left out.
        :return: None
        """
        self._pool = pool
        self.excluded = excluded

    def list_subtitles(self, video: Any, languages: set) -> list:
        """List the subtitles of the pool, without the excluded ones.

        :param video: video searched.
        :param languages: languages searched.
        :return: the subtitles found.
        """
        return [subtitle for subtitle in self._pool.list_subtitles(video, languages)
                if (getattr(subtitle, 'provider_name', None), str(subtitle.id)) not in self.excluded]

    def __getattr__(self, name: str) -> Any:
        """Delegate everything else to the wrapped pool.

        :param name: attribute name.
        :return: the attribute of the pool.
        """
        return getattr(self._pool, name)


def search_pool(ctx: RunContext, attempt: Attempt, pool: Any, language: Language,
                excluded: frozenset[tuple[str | None, str]] = frozenset()) -> dict:
    """Download the best subtitles of a provider pool for one language.

    :param ctx: run state.
    :param attempt: attempt being run.
    :param pool: provider pool to search.
    :param language: language searched.
    :param excluded: ``(provider, subtitle id)`` pairs rejected earlier in the run, never downloaded again.
    :return: subtitles by video, as returned by ``download_best_subtitles``. Provider errors propagate.
    """
    if excluded:
        pool = _ExcludingPool(pool, excluded)
    return download_best_subtitles(videos={ctx.video},
                                   languages={language},
                                   pool_instance=pool,
                                   min_score=int(ctx.min_score),
                                   hearing_impaired=ctx.language.hi_mode,
                                   use_original_format=ctx.original_format,
                                   fallback_allowed=attempt.whisper_last_resort)


def save_downloaded(ctx: RunContext, attempt: Attempt, downloaded: dict | None) -> SaveResult:
    """Save downloaded subtitles with the save time mods, and remove the subtitle an upgrade replaced.

    A subtitle that cannot be decoded or parsed is blacklisted. Save errors are logged, not raised.

    :param ctx: run state.
    :param attempt: attempt that obtained the subtitles.
    :param downloaded: subtitles by video.
    :return: the saved files, and whether a save succeeded.
    """
    artifacts: list[Artifact] = []
    saved = False
    if not downloaded:
        return SaveResult()

    language = ctx.language.language
    save_mods = list(ctx.save_mods)
    for video, subtitles in downloaded.items():
        if not subtitles:
            continue

        subtitle_formats = set()
        for s in subtitles:
            s.mods = save_mods
            subtitle_formats.add(s.format)

        try:
            fld = get_target_folder(ctx.path)
            chmod = int(settings.general.chmod, 8) if not sys.platform.startswith(
                'win') and settings.general.chmod_enabled else None
            saved_subtitles = save_subtitles(video.original_path, subtitles,
                                             single=settings.general.single_language,
                                             tags=None,  # fixme
                                             m49_language_tag=settings.general.use_m49_language_tag,
                                             directory=fld,
                                             chmod=chmod,
                                             formats=subtitle_formats,
                                             path_decoder=force_unicode
                                             )
        # for decode/reencode errors and subtitles the mods can't parse ONLY, add the subtitles file to the
        # blacklist so they're not re-tried endlessly. Purposely doesn't catch anything else as an IO error etc
        # should not blacklist a file. UnicodeError handles UnicodeEncodeError, UnicodeDecodeError and
        # UnicodeTranslateError cases.
        except (UnicodeError, SubtitleNotSaved) as e:
            logging.exception(f'BAZARR Cannot decode or parse Subtitles file for this file {ctx.path}: {str(e)}')
            _blacklist_unusable_subtitles(video, subtitles, ctx.media_type, language,
                                          getattr(e, 'bazarr_failed_subtitle', None))
        except Exception as e:
            logging.exception(f'BAZARR Error saving Subtitles file to disk for this file {ctx.path}: {str(e)}')
        else:
            saved = True
            # Remove the replaced subtitle only once its replacement is on disk, and never when the upgrade wrote
            # to the same path. Only a subtitle in the language being upgraded replaces it, never one in another
            # language (such as a fallback source).
            replacements = [s for s in saved_subtitles if s.language.basename == language.basename]
            if ctx.is_upgrade and ctx.previous_subtitles_to_delete and replacements:
                _remove_superseded_subtitle(ctx.previous_subtitles_to_delete, replacements, subtitle_formats)
            artifacts.extend(_artifact(ctx, attempt, subtitle) for subtitle in saved_subtitles)
    return SaveResult(artifacts, saved)


def _artifact(ctx: RunContext, attempt: Attempt, subtitle: Subtitle) -> Artifact:
    """Describe a saved provider subtitle, reducing the matches of a hash match for the history.

    :param ctx: run state.
    :param attempt: attempt that obtained the subtitle.
    :param subtitle: saved subtitle.
    :return: the artifact of the saved file.
    """
    if "hash" in subtitle.matches:
        # make matches set cleaner for history purpose when hash matches
        subtitle.matches = {match for match in subtitle.matches if match in ("hash", "hearing_impaired")}
    return Artifact(path=subtitle.storage_path,
                    language=subtitle.language,
                    source=attempt.source,
                    provider=getattr(subtitle, 'provider_name', None),
                    score=getattr(subtitle, 'score', None),
                    max_score=ctx.max_score,
                    subtitle=subtitle)


def _blacklist_unusable_subtitles(video: Any, subtitles: list, media_type: MediaType, language: Language,
                                  failed_subtitle: Subtitle | None = None) -> None:
    """Blacklist subtitles that cannot be saved, so they are not downloaded again and again.

    :param video: video the subtitles were downloaded for.
    :param subtitles: subtitles of the failed save.
    :param media_type: series, movie or sports.
    :param language: wanted language.
    :param failed_subtitle: subtitle the save choked on, if known.
    :return: None
    """
    ids = {
        'radarrId': getattr(video, 'radarrId', None),
        'sonarrSeriesId': getattr(video, 'sonarrSeriesId', None),
        'sonarrEpisodeId': getattr(video, 'sonarrEpisodeId', None),
        'sportarrLeagueId': getattr(video, 'sportarrLeagueId', None),
        'sportsEventId': getattr(video, 'sportsEventId', None),
    }

    # save_subtitles tags the exception with the subtitle it choked on. Without
    # that tag we cannot tell which one failed, so fall back to the whole batch.
    for subtitle in [failed_subtitle] if failed_subtitle is not None else subtitles:
        logging.info(f'BAZARR blacklisting unusable subtitle {subtitle.id} from {subtitle.provider_name}')
        blacklist_subtitle(subtitle.provider_name, subtitle.id, media_type, ids, language)


def _remove_superseded_subtitle(previous_path: str, saved_subtitles: list, formats: set[str]) -> None:
    """Delete the subtitle that an upgrade replaced, unless the upgrade wrote to the same file.

    Must run only after a successful save. ``save_subtitles`` writes one file per format but keeps
    only the last path in ``storage_path``, so every format's path is rebuilt from the stem. A
    candidate is the same file when both paths exist and are identical on disk (this also covers
    case differences on case-insensitive filesystems, symlinks and hardlinks). Otherwise the
    normalized absolute paths are compared.

    A file tagged ``.forced`` is never deleted by a replacement that is not forced. Otherwise the upgrade
    job would swap a forced subtitle for a normal one and the missing-subtitles search would download the
    forced one again, in a loop.

    :param previous_path: path of the subtitle being replaced.
    :param saved_subtitles: subtitles returned by ``save_subtitles``.
    :param formats: formats requested from ``save_subtitles``.
    :return: None
    """
    previous_is_forced = os.path.splitext(os.path.splitext(previous_path)[0])[1] == '.forced'
    if previous_is_forced and not any(getattr(subtitle.language, 'forced', False) for subtitle in saved_subtitles):
        return

    for subtitle in saved_subtitles:
        stem = os.path.splitext(subtitle.storage_path)[0]
        for fmt in formats:
            written = stem + ('.srt' if fmt == 'srt' else f'.{fmt}')
            if os.path.exists(previous_path) and os.path.exists(written):
                try:
                    if os.path.samefile(previous_path, written):
                        return
                    continue
                except OSError:
                    pass
            if os.path.normcase(os.path.abspath(previous_path)) == os.path.normcase(os.path.abspath(written)):
                return
    try:
        os.remove(previous_path)
    except OSError:
        pass


class ProvidersSource:
    """Search the provider pool of the run and save the best subtitle."""

    def search(self, ctx: RunContext, attempt: Attempt) -> dict | None:
        """Search the wanted language, or the translation source language of a translating attempt.

        Nothing is saved. A found subtitle adds the attempt to ``ctx.found_sources``.

        :param ctx: run state.
        :param attempt: attempt being run.
        :return: subtitles by video, to give to :func:`save_downloaded`. Provider errors propagate.
        """
        language = ctx.language.language
        transform = attempt.translate_transform
        if transform is not None:
            source_language = translation_source_language(transform)
            language = source_for(_language_from_alpha2(source_language), ctx.language.language)

        downloaded = search_pool(ctx, attempt, ctx.pool, language)
        if downloaded and any(downloaded.values()):
            ctx.found_sources.add(attempt.id)
            if transform is not None:
                logging.info(f'BAZARR translating fallback subtitle {source_language} to {ctx.language.code2}')
        return downloaded

    def fetch(self, ctx: RunContext, attempt: Attempt) -> list[Artifact]:
        """Search, then save what was found.

        :param ctx: run state.
        :param attempt: attempt being run.
        :return: the saved subtitles; empty if nothing was found or saved.
        """
        return save_downloaded(ctx, attempt, self.search(ctx, attempt)).artifacts
