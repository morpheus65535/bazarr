# coding=utf-8

import logging
import os

from app.config import settings
from app.database import get_audio_profile_languages
from languages.get_languages import alpha3_from_alpha2, language_from_alpha2
from subtitles.post_processing import postprocessing
from utilities.post_processing import pp_replace, set_chmod

logger = logging.getLogger(__name__)


def resolve_post_translation_command():
    """Return the configured post-translation command template, or None when disabled/empty."""
    if not getattr(settings.translator, 'use_postprocessing', False):
        return None

    mode = getattr(settings.translator, 'postprocessing_mode', 'global') or 'global'
    if mode == 'custom':
        cmd = getattr(settings.translator, 'postprocessing_cmd', '') or ''
    else:
        cmd = getattr(settings.general, 'postprocessing_cmd', '') or ''

    return cmd if cmd.strip() else None


def extract_audio_language_info(metadata):
    """Extract primary audio language (name, code2, code3) from episode or movie metadata."""
    if metadata is None:
        return '', '', ''

    raw_audio = metadata.get('audio_language') if isinstance(metadata, dict) else getattr(metadata, 'audio_language', None)
    if not raw_audio:
        return '', '', ''

    if isinstance(raw_audio, list):
        first = raw_audio[0] if raw_audio else None
        if isinstance(first, dict):
            return (
                str(first.get('name') or ''),
                str(first.get('code2') or ''),
                str(first.get('code3') or ''),
            )
        raw_audio = str(raw_audio)

    audio_languages = get_audio_profile_languages(raw_audio)
    if not audio_languages:
        return '', '', ''

    first = audio_languages[0]
    return (
        str(first.get('name') or ''),
        str(first.get('code2') or ''),
        str(first.get('code3') or ''),
    )


def build_post_translation_env(
    video_path,
    dest_srt_file,
    from_lang,
    translated_language,
    translated_language_code2,
    translated_language_code3,
    episode_language,
    episode_language_code2,
    episode_language_code3,
    score,
    provider,
    series_id,
    episode_id,
):
    """Build BAZARR_* environment variables matching standard post-processing context."""
    return {
        'BAZARR_DIRECTORY': os.path.dirname(video_path),
        'BAZARR_EPISODE': str(video_path),
        'BAZARR_EPISODE_NAME': os.path.splitext(os.path.basename(video_path))[0],
        'BAZARR_SUBTITLES': str(dest_srt_file),
        'BAZARR_SUBTITLES_LANGUAGE': str(translated_language),
        'BAZARR_SUBTITLES_LANGUAGE_CODE2': str(translated_language_code2),
        'BAZARR_SUBTITLES_LANGUAGE_CODE3': str(translated_language_code3),
        'BAZARR_EPISODE_LANGUAGE': str(episode_language),
        'BAZARR_EPISODE_LANGUAGE_CODE2': str(episode_language_code2),
        'BAZARR_EPISODE_LANGUAGE_CODE3': str(episode_language_code3),
        'BAZARR_SCORE': str(score),
        'BAZARR_PROVIDER': str(provider),
        'BAZARR_SERIES_ID': str(series_id),
        'BAZARR_EPISODE_ID': str(episode_id),
        'BAZARR_FROM_LANGUAGE': str(from_lang or ''),
    }


def run_post_translation_hook(
    video_path,
    dest_srt_file,
    from_lang,
    orig_to_lang,
    forced,
    hi,
    translator_type,
    media_type,
    sonarr_series_id,
    sonarr_episode_id,
    radarr_id,
    metadata=None,
):
    """Execute the configured post-translation command with standard placeholders and environment variables."""
    command_template = resolve_post_translation_command()
    if not command_template:
        return False

    modifier_string = ' HI' if hi else (' forced' if forced else '')
    modifier_code = ':hi' if hi else (':forced' if forced else '')

    base_name = language_from_alpha2(orig_to_lang) or str(orig_to_lang)
    base_code3 = alpha3_from_alpha2(orig_to_lang) or str(orig_to_lang)

    translated_language = f'{base_name}{modifier_string}'
    translated_language_code2 = f'{orig_to_lang}{modifier_code}'
    translated_language_code3 = f'{base_code3}{modifier_code}'

    episode_language, episode_language_code2, episode_language_code3 = extract_audio_language_info(metadata)
    score = getattr(settings.translator, 'default_score', 50)
    provider = translator_type or getattr(settings.translator, 'translator_type', '') or ''
    series_id = sonarr_series_id if media_type == 'episode' and sonarr_series_id is not None else ''
    raw_episode_id = sonarr_episode_id if media_type == 'episode' else radarr_id
    episode_id = '' if raw_episode_id is None else raw_episode_id

    args = pp_replace(
        command_template,
        video_path,
        dest_srt_file,
        translated_language,
        translated_language_code2,
        translated_language_code3,
        episode_language,
        episode_language_code2,
        episode_language_code3,
        score,
        '',
        provider,
        '',
        '',
        series_id,
        episode_id,
    )
    if not args:
        logger.debug('BAZARR post-translation command produced no arguments after placeholder substitution.')
        return False

    env_vars = build_post_translation_env(
        video_path=video_path,
        dest_srt_file=dest_srt_file,
        from_lang=from_lang,
        translated_language=translated_language,
        translated_language_code2=translated_language_code2,
        translated_language_code3=translated_language_code3,
        episode_language=episode_language,
        episode_language_code2=episode_language_code2,
        episode_language_code3=episode_language_code3,
        score=score,
        provider=provider,
        series_id=series_id,
        episode_id=episode_id,
    )

    logger.debug(f'BAZARR running post-translation command: {args}')
    postprocessing(args, video_path, env=env_vars)
    set_chmod(subtitles_path=dest_srt_file)
    return True
