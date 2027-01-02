# coding=utf-8
"""Whisper source of the custom workflows: generate a subtitle from the audio with the Whisper provider.

The default workflow keeps reaching Whisper through the provider pool (``fallback_allowed``). A custom workflow
reaches it only through this source, in the order the user wrote. The minimum score is ignored. The concurrency
limit of one transcription at a time is held by the provider itself (``download_guard``, see
``subtitles.pool._provider_configs``): waiting for it honours the cancellation of the job.
"""

import logging

from subliminal_patch.core_persistent import download_best_subtitles

from subtitles.embedded import _language_from_alpha2
from subtitles.pool import get_whisper_pool
from subtitles.workflows.model import Artifact, Attempt, RunContext
from subtitles.workflows.steps.providers import save_downloaded
from subtitles.workflows.steps.translate import translation_source_language


class WhisperSource:
    """Generate a subtitle with Whisper and save it like a provider subtitle, with its computed score."""

    def search(self, ctx: RunContext, attempt: Attempt) -> dict | None:
        """Generate the wanted language, or the translation source language of a translating attempt.

        Nothing is saved. A generated subtitle adds the attempt to ``ctx.found_sources``. Whisper transcribes the
        audio language, or translates it to English only.

        :param ctx: run state.
        :param attempt: attempt being run.
        :return: subtitles by video, to give to ``save_downloaded``; ``None`` if the Whisper provider is not enabled
            or is throttled. Provider errors propagate, a cancellation while waiting for Whisper included.
        """
        pool = get_whisper_pool(ctx.media_type, ctx.profile_id)
        if pool is None:
            logging.debug(f"BAZARR workflow attempt {attempt.id} skipped: Whisper is not enabled or is throttled")
            return None

        language = ctx.language.language
        transform = attempt.translate_transform
        if transform is not None:
            if language.forced:
                # Whisper transcribes everything: it cannot make the source of a forced subtitle.
                return None
            language = _language_from_alpha2(translation_source_language(transform))

        downloaded = download_best_subtitles(videos={ctx.video},
                                             languages={language},
                                             pool_instance=pool,
                                             min_score=0,
                                             hearing_impaired=ctx.language.hi_mode,
                                             use_original_format=ctx.original_format,
                                             fallback_allowed=False)
        if downloaded and any(downloaded.values()):
            ctx.found_sources.add(attempt.id)
        return downloaded

    def fetch(self, ctx: RunContext, attempt: Attempt) -> list[Artifact]:
        """Generate, then save with the save time mods.

        :param ctx: run state.
        :param attempt: attempt being run.
        :return: the saved subtitle; empty if nothing was generated or saved.
        """
        return save_downloaded(ctx, attempt, self.search(ctx, attempt)).artifacts
