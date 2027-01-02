# coding=utf-8
"""Subtitle modifications transform."""

import logging
from dataclasses import replace

from subzero.language import Language

from app.config import settings, get_array_from
from languages.custom_lang import CustomLanguage
from languages.get_languages import alpha2_from_alpha3
from subtitles.tools.mods import subtitles_apply_mods
from subtitles.workflows.model import Artifact, RunContext, StepOutcome, Transform


def _mods_code2(language: Language) -> str:
    """Return the code2 ``subtitles_apply_mods`` expects, ``pb`` rather than ``pt`` for a custom language.

    :param language: language of the subtitle.
    :return: the two letter code.
    """
    custom = CustomLanguage.from_value(language.basename, "language")
    return custom.alpha2 if custom else alpha2_from_alpha3(language.alpha3)


def apply(ctx: RunContext, artifact: Artifact, transform: Transform) -> StepOutcome:
    """Apply subtitle modifications to a saved file.

    Nothing is done for a provider or uploaded subtitle whose modifications are those applied while it was saved
    (``ctx.save_mods``). The HI tags of a translated or extracted file are not removed when the wanted language is
    the hearing impaired one: the file would lose its HI name and that language would stay missing.

    :param ctx: run state.
    :param artifact: file to modify.
    :param transform: step settings; without mods, ``general.subzero_mods`` is used.
    :return: the outcome; its artifact has the new path if the file was renamed (removal of HI tags).
    """
    mods = list(transform.mods) if transform.mods is not None else get_array_from(settings.general.subzero_mods)
    wanted = ctx.language.language if ctx.language else artifact.language
    if artifact.history_action is not None and wanted.hi:
        mods = [mod for mod in mods if mod != "remove_HI"]
    if not mods:
        return StepOutcome("skipped", artifact)
    saved_with_mods = artifact.subtitle is not None or ctx.origin == "upload"
    if saved_with_mods and tuple(mods) == ctx.save_mods:
        return StepOutcome("skipped", artifact, "Applied while saving the subtitle.")

    try:
        path = subtitles_apply_mods(language=_mods_code2(artifact.language), subtitle_path=artifact.path,
                                    mods=mods, video_path=ctx.path,
                                    in_place=artifact.temporary or ctx.recorded, keep_existing=True)
    except Exception as e:
        logging.exception(f'BAZARR Error applying modifications to this subtitle file: {artifact.path}')
        return StepOutcome("failed", artifact, str(e))

    if not path:
        return StepOutcome("failed", artifact, "The modifications could not be applied.")
    language = artifact.language
    if "remove_HI" in mods:
        language = Language.rebuild(language, hi=False)
    if path == artifact.path and language == artifact.language:
        return StepOutcome("ok", artifact)
    created_paths = [path if created == artifact.path else created for created in artifact.created_paths]
    return StepOutcome("ok", replace(artifact, path=path, language=language, created_paths=created_paths))
