# coding=utf-8

import os
import logging
import re

from subliminal_patch.subtitle import Subtitle
from subliminal_patch.core import get_subtitle_path
from subzero.language import Language

from app.config import settings
from languages.custom_lang import CustomLanguage
from languages.get_languages import alpha3_from_alpha2

# A forced subtitle is told by its file name.
_FORCED_FILE = re.compile(r"\.forced\.[^./\\]+$", re.IGNORECASE)


def subtitles_apply_mods(language: str, subtitle_path: str, mods: list[str], video_path: str,
                         in_place: bool = False, keep_existing: bool = False) -> str | None:
    """Apply modifications to a subtitle file.

    Removing the hearing impaired tags also renames the file, in the folder it is in, to the name without the HI tag.

    :param language: two letter code of the subtitle.
    :param subtitle_path: path of the subtitle file.
    :param mods: modifications to apply.
    :param video_path: path of the video file.
    :param in_place: keep the name of the file.
    :param keep_existing: keep the name of the file rather than replace another one with the new name.
    :return: the path of the modified file; ``None`` if the file is not valid or nothing is left of it.
    """
    language = alpha3_from_alpha2(language)
    custom = CustomLanguage.from_value(language, "alpha3")
    if custom is None:
        lang_obj = Language(language)
    else:
        lang_obj = custom.subzero_language()
    if _FORCED_FILE.search(subtitle_path):
        lang_obj = Language.rebuild(lang_obj, forced=True)
    single = settings.general.single_language

    sub = Subtitle(lang_obj, mods=mods, original_format=True)
    with open(subtitle_path, 'rb') as f:
        sub.content = f.read()

    if not sub.is_valid():
        logging.exception(f'BAZARR Invalid subtitle file: {subtitle_path}')
        return

    content = sub.get_modified_content(format=sub.format)
    if not content:
        return

    modded_path = subtitle_path
    # a temporary file keeps its path: a renamed one would be written next to the video
    if not in_place and isinstance(getattr(sub, 'mods', None), list) and 'remove_HI' in sub.mods:
        name = os.path.basename(get_subtitle_path(
            video_path,
            language=None if single else sub.language,
            forced_tag=sub.language.forced,
            hi_tag=False,
            tags=[],
            extension=f".{sub.format}",
            m49_language_tag=settings.general.use_m49_language_tag,
        ))
        renamed = os.path.join(os.path.dirname(subtitle_path), name)
        if not (keep_existing and renamed != subtitle_path and os.path.exists(renamed)):
            modded_path = renamed

    # The new file is complete before anything is removed.
    temporary = f"{modded_path}.tmp"
    with open(temporary, 'wb') as f:
        f.write(content)
    os.replace(temporary, modded_path)
    if modded_path != subtitle_path and os.path.exists(subtitle_path) \
            and not os.path.samefile(subtitle_path, modded_path):
        os.remove(subtitle_path)

    return modded_path
