# coding=utf-8

import os
import logging

from guess_language import guess_language
from subliminal_patch import core
from subzero.language import Language
from charset_normalizer import from_path

from constants import MAXIMUM_SUBTITLE_SIZE
from app.config import settings
from utilities.path_mappings import path_mappings
from languages.custom_lang import CustomLanguage


def get_external_subtitles_path(file, subtitle):
    fld = os.path.dirname(file)

    if settings.general.subfolder == "current":
        path = os.path.join(fld, subtitle)
    elif settings.general.subfolder == "absolute":
        custom_fld = settings.general.subfolder_custom
        if os.path.exists(os.path.join(fld, subtitle)):
            path = os.path.join(fld, subtitle)
        elif os.path.exists(os.path.join(custom_fld, subtitle)):
            path = os.path.join(custom_fld, subtitle)
        else:
            path = None
    elif settings.general.subfolder == "relative":
        custom_fld = os.path.join(fld, settings.general.subfolder_custom)
        if os.path.exists(os.path.join(fld, subtitle)):
            path = os.path.join(fld, subtitle)
        elif os.path.exists(os.path.join(custom_fld, subtitle)):
            path = os.path.join(custom_fld, subtitle)
        else:
            path = None
    else:
        path = None

    return path


def guess_external_subtitles(dest_folder, subtitles, previously_indexed_subtitles_to_exclude=None):
    for subtitle, language in subtitles.items():
        subtitle_path = os.path.join(dest_folder, subtitle)

        if previously_indexed_subtitles_to_exclude and not language:
            for external_subtitles in previously_indexed_subtitles_to_exclude:
                if (external_subtitles['path'] == subtitle_path and
                        external_subtitles['file_size'] == os.stat(subtitle_path).st_size):
                    subtitles[subtitle] = _get_lang_from_str(external_subtitles['code2'],
                                                             external_subtitles['forced'],
                                                             external_subtitles['hi'])
                    break

        if not language:
            if os.path.exists(subtitle_path) and os.path.splitext(subtitle_path)[1] in core.SUBTITLE_EXTENSIONS:
                logging.debug("BAZARR falling back to file content analysis to detect language.")
                detected_language = None

                # detect forced subtitles
                forced = True if os.path.splitext(os.path.splitext(subtitle)[0])[1] == '.forced' else False

                # to improve performance, skip detection of files larger that 1M
                if os.path.getsize(subtitle_path) > MAXIMUM_SUBTITLE_SIZE:
                    logging.debug(f"BAZARR subtitles file is too large to be text based. Skipping this file: "
                                  f"{subtitle_path}")
                    continue

                encoding = detect_encoding(subtitle_path)
                if encoding is None:
                    continue

                with open(subtitle_path, 'r', encoding=encoding) as f:
                    text = f.read()

                detected_language = guess_language(text)

                # add simplified and traditional chinese detection
                if detected_language == 'zh':
                    traditional_chinese_fuzzy = [u"繁", u"雙語"]
                    traditional_chinese = [".cht", ".tc", ".zh-tw", ".zht", ".zh-hant", ".zhhant", ".zh_hant",
                                           ".hant", ".big5", ".traditional"]
                    if str(os.path.splitext(subtitle)[0]).lower().endswith(tuple(traditional_chinese)) or \
                            (str(subtitle_path).lower())[:-5] in traditional_chinese_fuzzy:
                        detected_language = 'zt'

                if detected_language:
                    logging.debug(f"BAZARR external subtitles detected and guessed this language: {detected_language}")
                    try:
                        subtitles[subtitle] = Language.rebuild(Language.fromietf(detected_language), forced=forced,
                                                               hi=False)
                    except Exception:
                        pass

        # If language is still None (undetected), skip it
        if hasattr(subtitles[subtitle], 'basename') and not subtitles[subtitle].basename:
            continue

        # Skip HI detection if forced
        if hasattr(language, 'forced') and language.forced:
            continue

        # Detect hearing-impaired external subtitles not identified in filename
        if hasattr(subtitles[subtitle], 'hi') and not subtitles[subtitle].hi:
            subtitle_path = os.path.join(dest_folder, subtitle)

            # check if file exist:
            if os.path.exists(subtitle_path) and os.path.splitext(subtitle_path)[1] in core.SUBTITLE_EXTENSIONS:
                # to improve performance, skip detection of files larger that 1M
                if os.path.getsize(subtitle_path) > MAXIMUM_SUBTITLE_SIZE:
                    logging.debug(f"BAZARR subtitles file is too large to be text based. Skipping this file: "
                                  f"{subtitle_path}")
                    continue

                encoding = detect_encoding(subtitle_path)
                if encoding is None:
                    continue

                with open(subtitle_path, 'r', encoding=encoding) as f:
                    text = f.read()

                if os.path.splitext(subtitle_path)[1] == '.srt':
                    if core.parse_for_hi_regex(subtitle_text=text,
                                               alpha3_language=language.alpha3 if hasattr(language, 'alpha3') else
                                               None):
                        subtitles[subtitle] = Language.rebuild(subtitles[subtitle], forced=False, hi=True)
    return subtitles


def _get_lang_from_str(x_found_lang, x_forced, x_hi):
    if len(x_found_lang) == 2:
        x_custom_lang_attr = "alpha2"
    elif len(x_found_lang) == 3:
        x_custom_lang_attr = "alpha3"
    else:
        x_custom_lang_attr = "language"

    x_custom_lang = CustomLanguage.from_value(x_found_lang, attr=x_custom_lang_attr)

    if x_custom_lang is not None:
        return Language.rebuild(x_custom_lang.subzero_language(), hi=x_hi, forced=x_forced)
    else:
        return Language.rebuild(Language.fromietf(x_found_lang), hi=x_hi, forced=x_forced)


def detect_encoding(subtitle_path: str) -> str | None:
    """
    Detect the encoding of a subtitle file.

    Attempts to determine the encoding of a subtitle file by analyzing its
    content. Logs appropriate messages if the encoding cannot be determined,
    or if errors occur during file access or detection.

    Parameters:
        subtitle_path (str): The file path to the subtitle file.

    Returns:
        str | None: The detected encoding of the subtitle file, or None if the
        encoding could not be determined or an error occurs.
    """
    try:
        detection = from_path(subtitle_path).best()
        if detection is None:
            logging.debug(f"BAZARR can't detect encoding for: {subtitle_path}")
            return None

        encoding = detection.encoding
        if not encoding:
            logging.debug(f"BAZARR can't guess this subtitles encoding. It's probably a binary file: {subtitle_path}")
            return None
        
        return encoding
        
    except (FileNotFoundError, IOError) as e:
        logging.warning(f"BAZARR can't read subtitle file: {subtitle_path} - {e}")
        return None
    except AttributeError:
        logging.debug(f"BAZARR detection object missing encoding attribute for: {subtitle_path}")
        return None
    except Exception as e:
        logging.exception(f"BAZARR unhandled exception while detecting encoding for: {subtitle_path}: {e}")
        return None
