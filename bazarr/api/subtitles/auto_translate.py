# coding=utf-8

from flask_restx import Namespace, Resource, reqparse

from app.config import settings
from app.database import TableEpisodes, TableMovies, TableShows, database, select
from subtitles.tools.translate.auto_translate import (
    AutoTranslationDisabledError,
    auto_translate_media,
    parse_auto_translate_pairs,
)

from ..utils import authenticate

api_ns_subtitles_auto_translate = Namespace(
    'Subtitles Auto Translate',
    description='Trigger automatic subtitle translation on demand',
)


@api_ns_subtitles_auto_translate.route('subtitles/auto-translate')
class SubtitlesAutoTranslate(Resource):
    post_request_parser = reqparse.RequestParser()
    post_request_parser.add_argument('type', type=str, required=True, help='Media type from ["episode", "movie", "series"]')
    post_request_parser.add_argument('id', type=int, required=True, help='Media ID (sonarrEpisodeId, radarrId, or sonarrSeriesId)')
    post_request_parser.add_argument('source_language', type=str, required=False, help='Optional source language code2 override or "auto"')
    post_request_parser.add_argument('target_language', type=str, required=False, help='Optional target language code2 override')
    post_request_parser.add_argument('original_format', type=str, required=False, help='Preserve original subtitle format ["True", "False"]')

    @authenticate
    @api_ns_subtitles_auto_translate.doc(parser=post_request_parser)
    @api_ns_subtitles_auto_translate.response(204, 'Success')
    @api_ns_subtitles_auto_translate.response(400, 'Invalid request or no language pairs configured')
    @api_ns_subtitles_auto_translate.response(401, 'Not Authenticated')
    @api_ns_subtitles_auto_translate.response(404, 'Episode, series, or movie not found')
    @api_ns_subtitles_auto_translate.response(409, 'On-demand automatic translation is disabled')
    def post(self):
        """Queue automatic subtitle translation (external or embedded) for an episode, movie, or series."""
        args = self.post_request_parser.parse_args()
        media_type = (args.get('type') or '').strip().lower()
        media_id = args.get('id')
        source_language = args.get('source_language')
        target_language = args.get('target_language')
        raw_original_format = args.get('original_format')

        if not getattr(settings.translator, 'auto_translate_manual_enabled', True):
            return 'On-demand automatic translation is disabled in settings', 409

        if media_type not in ('episode', 'movie', 'series'):
            return 'Invalid media type; expected episode, movie, or series', 400

        if bool(source_language) != bool(target_language):
            return 'Both source_language and target_language are required when specifying a custom pair', 400

        if source_language and target_language:
            pairs = parse_auto_translate_pairs([f'{source_language}:{target_language}'])
            if not pairs:
                return 'Invalid source_language or target_language pair', 400
        else:
            pairs = parse_auto_translate_pairs()
            if not pairs:
                return 'No automatic translation language pairs configured', 400

        original_format = None
        if raw_original_format is not None:
            original_format = str(raw_original_format).strip().lower() == 'true'

        pair_strings = [f'{src}:{dst}' for src, dst in pairs]

        try:
            if media_type == 'episode':
                row = database.execute(
                    select(TableEpisodes.sonarrEpisodeId).where(TableEpisodes.sonarrEpisodeId == media_id)
                ).first()
                if not row:
                    return 'Episode not found', 404
                auto_translate_media(
                    media_type='episode',
                    media_id=media_id,
                    trigger='manual',
                    pairs=pair_strings,
                    original_format=original_format,
                )
            elif media_type == 'movie':
                row = database.execute(
                    select(TableMovies.radarrId).where(TableMovies.radarrId == media_id)
                ).first()
                if not row:
                    return 'Movie not found', 404
                auto_translate_media(
                    media_type='movie',
                    media_id=media_id,
                    trigger='manual',
                    pairs=pair_strings,
                    original_format=original_format,
                )
            else:
                show = database.execute(
                    select(TableShows.sonarrSeriesId).where(TableShows.sonarrSeriesId == media_id)
                ).first()
                if not show:
                    return 'Series not found', 404
                episodes = database.execute(
                    select(TableEpisodes.sonarrEpisodeId).where(TableEpisodes.sonarrSeriesId == media_id)
                ).all()
                for ep in episodes:
                    auto_translate_media(
                        media_type='episode',
                        media_id=ep.sonarrEpisodeId,
                        trigger='manual',
                        pairs=pair_strings,
                        original_format=original_format,
                    )
        except AutoTranslationDisabledError as error:
            return str(error), 409

        return '', 204
