# coding=utf-8

import os
import re
import sys
import logging

from flask_restx import Resource, Namespace, reqparse, fields, marshal

from app.database import (TableShows, TableEpisodes, TableMovies, database, select, get_subtitles,
                          is_indexed_subtitle_path)
from utilities.path_mappings import path_mappings
from utilities.video_analyzer import subtitles_sync_references
from subtitles.tools.translate.main import translate_subtitles_file, extract_and_translate_embedded
from subtitles.tools.translate.core.translator_utils import resolve_translation_source
from subtitles.tools.mods import subtitles_apply_mods
from subtitles.indexer.series import store_subtitles
from subtitles.indexer.movies import store_subtitles_movie
from subtitles.embedded import (extract_embedded_subtitle, embedded_subtitle_destination,
                                BitmapSubtitlesNotSupportedError, EmbeddedSubtitlesExtractionError)
from subtitles.sync import sync_subtitles
from app.config import settings, empty_values
from app.event_handler import event_stream
from plex.operations import plex_refresh_item
from jellyfin.operations import jellyfin_refresh_item


from ..utils import authenticate

api_ns_subtitles = Namespace('Subtitles', description='Apply mods/tools on external subtitles')

# Code of the response telling that an extraction would replace an existing subtitles file.
SUBTITLES_EXIST_CODE = 'subtitles_exist'


def existing_extraction_destination(subtitles_id: int, media_type: str) -> str | None:
    """Return the existing file an embedded track extraction would replace, if any.

    A destination that cannot be worked out (missing record or video, unsupported track) gives ``None``: the
    queued job then reports the failure as before.

    :param subtitles_id: primary key of the embedded subtitles record.
    :param media_type: ``episode`` or ``movie``.
    :returns: the path of the existing file, or ``None`` if nothing would be replaced.
    """
    try:
        destination = embedded_subtitle_destination(subtitles_id, media_type)
    except (EmbeddedSubtitlesExtractionError, OSError) as error:
        logging.debug(f"BAZARR could not find where embedded subtitles {subtitles_id} would be extracted: {error}")
        return None
    return destination if os.path.lexists(destination) else None


def subtitles_exist_response(path: str) -> tuple[dict[str, str], int]:
    """Build the response asking the client to confirm the replacement of an existing subtitles file.

    :param path: path of the existing file.
    :returns: the JSON body and the 412 status.
    """
    name = os.path.basename(path)
    return {'code': SUBTITLES_EXIST_CODE, 'message': f'{name} already exists', 'name': name, 'path': path}, 412


@api_ns_subtitles.route('subtitles')
class Subtitles(Resource):
    get_request_parser = reqparse.RequestParser()
    get_request_parser.add_argument('subtitlesPath', type=str, required=True, help='External subtitles file path')
    get_request_parser.add_argument('sonarrEpisodeId', type=int, required=False, help='Sonarr Episode ID')
    get_request_parser.add_argument('radarrMovieId', type=int, required=False, help='Radarr Movie ID')

    audio_tracks_data_model = api_ns_subtitles.model('audio_tracks_data_model', {
        'stream': fields.String(),
        'name': fields.String(),
        'language': fields.String(),
    })

    embedded_subtitles_data_model = api_ns_subtitles.model('embedded_subtitles_data_model', {
        'stream': fields.String(),
        'name': fields.String(),
        'language': fields.String(),
        'forced': fields.Boolean(),
        'hearing_impaired': fields.Boolean(),
    })

    external_subtitles_data_model = api_ns_subtitles.model('external_subtitles_data_model', {
        'name': fields.String(),
        'path': fields.String(),
        'language': fields.String(),
        'forced': fields.Boolean(),
        'hearing_impaired': fields.Boolean(),
    })

    get_response_model = api_ns_subtitles.model('SubtitlesGetResponse', {
        'audio_tracks': fields.Nested(audio_tracks_data_model),
        'embedded_subtitles_tracks': fields.Nested(embedded_subtitles_data_model),
        'external_subtitles_tracks': fields.Nested(external_subtitles_data_model),
    })

    @authenticate
    @api_ns_subtitles.response(200, 'Success')
    @api_ns_subtitles.response(401, 'Not Authenticated')
    @api_ns_subtitles.expect(get_request_parser)
    def get(self):
        """Return available audio and embedded subtitles tracks with external subtitles. Used for manual subsync
        modal"""
        args = self.get_request_parser.parse_args()
        subtitlesPath = args.get('subtitlesPath')
        episodeId = args.get('sonarrEpisodeId', None)
        movieId = args.get('radarrMovieId', None)

        result = subtitles_sync_references(subtitles_path=subtitlesPath, sonarr_episode_id=episodeId,
                                           radarr_movie_id=movieId)

        return marshal(result, self.get_response_model, envelope='data')

    patch_request_parser = reqparse.RequestParser()
    patch_request_parser.add_argument('action', type=str, required=True,
                                      help='Action from ["sync", "translate", "extract" or mods name]')
    patch_request_parser.add_argument('language', type=str, required=True, help='Language code2')
    patch_request_parser.add_argument('path', type=str, required=False, help='Subtitles file path')
    patch_request_parser.add_argument('type', type=str, required=True, help='Media type from ["episode", "movie"]')
    patch_request_parser.add_argument('id', type=int, required=True, help='Media ID (episodeId, radarrId)')
    patch_request_parser.add_argument('forced', type=str, required=False,
                                      help='Forced subtitles from ["True", "False"]')
    patch_request_parser.add_argument('hi', type=str, required=False, help='HI subtitles from ["True", "False"]')
    patch_request_parser.add_argument('original_format', type=str, required=False,
                                      help='Use original subtitles format from ["True", "False"]')
    patch_request_parser.add_argument('reference', type=str, required=False,
                                      help='Reference to use for sync from video file track number (a:0) or some '
                                           'subtitles file path')
    patch_request_parser.add_argument('max_offset_seconds', type=str, required=False,
                                      help='Maximum offset seconds to allow')
    patch_request_parser.add_argument('no_fix_framerate', type=str, required=False,
                                      help='Don\'t try to fix framerate from ["True", "False"]')
    patch_request_parser.add_argument('gss', type=str, required=False,
                                      help='Use Golden-Section Search from ["True", "False"]')
    patch_request_parser.add_argument('quality_min_score', type=str, required=False,
                                      help='Minimum quality score for sync (0.0-1.0)')
    patch_request_parser.add_argument('quality_max_offset_seconds', type=str, required=False,
                                      help='Maximum offset in seconds for quality checks')
    patch_request_parser.add_argument('quality_max_framerate_deviation', type=str, required=False,
                                      help='Maximum framerate deviation (0.0-1.0)')
    patch_request_parser.add_argument('subtitles_id', type=int, required=False,
                                      help='Subtitles database ID (required for the "extract" action)')
    patch_request_parser.add_argument('overwrite', type=str, required=False,
                                      help='Replace the existing file an embedded track extraction would write '
                                           '(extract and embedded translate actions) from ["True", "False"]')

    @authenticate
    @api_ns_subtitles.expect(patch_request_parser)
    @api_ns_subtitles.response(200, 'Mod applied, returns the resulting subtitles path')
    @api_ns_subtitles.response(204, 'Success')
    @api_ns_subtitles.response(400, 'Subtitles ID is required for extraction or unknown media type')
    @api_ns_subtitles.response(401, 'Not Authenticated')
    @api_ns_subtitles.response(404, 'Episode/movie not found or subtitles file not indexed')
    @api_ns_subtitles.response(409, 'Unable to take action on subtitles file. Check logs.')
    @api_ns_subtitles.response(412, 'The extracted subtitles file already exists: send overwrite=True to replace '
                                    'it. The JSON body has code "subtitles_exist", the file name and path.')
    @api_ns_subtitles.response(415, 'Image based embedded subtitles cannot be extracted')
    @api_ns_subtitles.response(500, 'Subtitles file not found. Path mapping issue?')
    @api_ns_subtitles.response(501, 'Path not provided and is required with this action.')
    @api_ns_subtitles.response(502, 'Translation failed. Check logs for more details.')
    def patch(self):
        """Apply mods/tools on external subtitles"""
        args = self.patch_request_parser.parse_args()
        action = args.get('action')

        language = args.get('language')
        subtitles_path = args.get('path')
        media_type = args.get('type')
        id = args.get('id')
        forced = True if args.get('forced') == 'True' else False
        hi = True if args.get('hi') == 'True' else False

        subtitles_id = args.get('subtitles_id')
        overwrite = args.get('overwrite') == 'True'

        if media_type not in ('episode', 'movie'):
            return 'Unknown media type', 400

        if subtitles_path and not is_indexed_subtitle_path(path_mappings.path_replace_reverse(subtitles_path),
                                                           path_mappings.path_replace_reverse_movie(subtitles_path)):
            return 'Subtitles file is not indexed by Bazarr', 404

        if action not in ('extract', 'translate'):
            if subtitles_path and not os.path.exists(subtitles_path):
                return 'Subtitles file not found. Path mapping issue?', 500
            if not subtitles_path:
                return f'Path not provided and is required with this action: {action}', 501
        elif action == 'translate':
            # translate can target either an external file (path) or an embedded track
            # identified by its subtitles database id (which is extracted first).
            if subtitles_path and not os.path.exists(subtitles_path):
                return 'Subtitles file not found. Path mapping issue?', 500
            if not subtitles_path and not subtitles_id:
                return f'Path not provided and is required with this action: {action}', 501

        if media_type == 'episode':
            metadata = database.execute(
                select(TableEpisodes.path, TableEpisodes.sonarrSeriesId, TableEpisodes.season,
                       TableEpisodes.episode, TableShows.imdbId, TableShows.tvdbId)
                .join(TableShows)
                .where(TableEpisodes.sonarrEpisodeId == id)) \
                .first()

            if not metadata:
                return 'Episode not found', 404

            video_path = path_mappings.path_replace(metadata.path)
        else:
            metadata = database.execute(
                select(TableMovies.path, TableMovies.imdbId, TableMovies.tmdbId)
                .where(TableMovies.radarrId == id))\
                .first()

            if not metadata:
                return 'Movie not found', 404

            video_path = path_mappings.path_replace_movie(metadata.path)

        reference = args.get('reference')
        # A reference is an audio or subtitles track of the video (a:N, s:N), the video itself, or a subtitles file
        if action == 'sync' and reference and reference not in empty_values \
                and not (reference[:2] in ('a:', 's:') and reference[2:].isdigit()) \
                and reference != video_path and not is_indexed_subtitle_path(
                    path_mappings.path_replace_reverse(reference), path_mappings.path_replace_reverse_movie(reference)):
            return 'Reference subtitles file is not indexed by Bazarr', 404

        if action == 'sync':
            try:
                postprocess_callback = lambda: postprocess_subtitles(subtitles_path, media_type, metadata, id)
                sync_subtitles(video_path=video_path, srt_path=subtitles_path, srt_lang=language, hi=hi, forced=forced,
                               percent_score=0,  # make sure to always sync when requested manually
                               reference=args.get('reference') if args.get('reference') not in empty_values else
                               video_path,
                               max_offset_seconds=args.get('max_offset_seconds') if
                               args.get('max_offset_seconds') not in empty_values else
                               str(settings.subsync.max_offset_seconds),
                               no_fix_framerate=args.get('no_fix_framerate') == 'True',
                               gss=args.get('gss') == 'True',
                               quality_min_score=args.get('quality_min_score') if
                               args.get('quality_min_score') not in empty_values else None,
                               quality_max_offset_seconds=args.get('quality_max_offset_seconds') if
                               args.get('quality_max_offset_seconds') not in empty_values else None,
                               quality_max_framerate_deviation=args.get('quality_max_framerate_deviation') if
                               args.get('quality_max_framerate_deviation') not in empty_values else None,
                               sonarr_series_id=metadata.sonarrSeriesId if media_type == "episode" else None,
                               sonarr_episode_id=id if media_type == "episode" else None,
                               radarr_id=id if media_type == "movie" else None,
                               force_sync=True,
                               callback=postprocess_callback
                               )
            except OSError:
                return 'Unable to edit subtitles file. Check logs.', 409
        elif action == 'translate':
            dest_language = language

            subtitles = get_subtitles(sonarr_episode_id=id if media_type == "episode" else None,
                                      radarr_id=id if media_type == "movie" else None)

            try:
                from_language, embedded_subtitle_id = resolve_translation_source(
                    subtitles, subtitles_path, subtitles_id)
            except ValueError as e:
                return str(e), 400

            # Translating an embedded track requires extracting it to an external file first. Both steps must run
            # inside the same job: called outside a job context, extract_embedded_subtitle self-enqueues and
            # returns False, so handling them separately would enqueue the translation with an invalid source
            # path before the extraction job has even started.
            if embedded_subtitle_id is not None:
                existing = None if overwrite else existing_extraction_destination(embedded_subtitle_id, media_type)
                if existing:
                    return subtitles_exist_response(existing)
                try:
                    extract_and_translate_embedded(
                        subtitles_id=embedded_subtitle_id, media_type=media_type, video_path=video_path,
                        from_lang=from_language, to_lang=dest_language, forced=forced, hi=hi,
                        sonarr_series_id=metadata.sonarrSeriesId if media_type == "episode" else None,
                        sonarr_episode_id=id if media_type == "episode" else None,
                        radarr_id=id if media_type == "movie" else None,
                        metadata=metadata,
                        original_format=args.get('original_format') == 'True',
                        overwrite=overwrite)
                except BitmapSubtitlesNotSupportedError:
                    return 'Image based embedded subtitles cannot be extracted', 415
                except (EmbeddedSubtitlesExtractionError, OSError):
                    return 'Unable to take action on subtitles file. Check logs.', 409
            else:
                try:
                    translate_subtitles_file(video_path=video_path, source_srt_file=subtitles_path,
                                             from_lang=from_language, to_lang=dest_language, forced=forced, hi=hi,
                                             media_type=media_type,
                                             original_format=args.get('original_format') == 'True',
                                             sonarr_series_id=metadata.sonarrSeriesId if media_type == "episode" else None,
                                             sonarr_episode_id=id,
                                             radarr_id=id,
                                             metadata=metadata)

                except OSError:
                    return 'Unable to edit subtitles file. Check logs.', 409
        elif action == 'extract':
            if not subtitles_id:
                return 'Subtitles ID is required for extraction', 400
            existing = None if overwrite else existing_extraction_destination(subtitles_id, media_type)
            if existing:
                return subtitles_exist_response(existing)
            try:
                extract_embedded_subtitle(subtitles_id=subtitles_id, media_type=media_type, overwrite=overwrite)
            except BitmapSubtitlesNotSupportedError:
                return 'Image based embedded subtitles cannot be extracted', 415
            except (EmbeddedSubtitlesExtractionError, OSError):
                return 'Unable to take action on subtitles file. Check logs.', 409
        else:
            try:
                if os.path.splitext(subtitles_path)[1] != '.srt':
                    logging.debug(f"BAZARR can't apply mods on unsupported subtitles file (not srt): {subtitles_path}")
                    return 'Unable to take action on subtitles file. Check logs.', 409
                modded_subtitles_path = subtitles_apply_mods(language=language, subtitle_path=subtitles_path, mods=[action],
                                                             video_path=video_path)
                if modded_subtitles_path:
                    postprocess_subtitles(modded_subtitles_path, media_type, metadata, id)
                    # Mods can rename the file (e.g. .eng.srt to .en.srt), so the client needs the new path to
                    # update any queued action that still references the old one.
                    return {'path': modded_subtitles_path}, 200
            except OSError:
                return 'Unable to edit subtitles file. Check logs.', 409

        return '', 204


def postprocess_subtitles(subtitles_path, media_type, metadata, id):
    # apply chmod if required
    chmod = int(settings.general.chmod, 8) if not sys.platform.startswith('win') and settings.general.chmod_enabled else None
    if chmod:
        os.chmod(subtitles_path, chmod)

    if media_type == 'episode':
        store_subtitles(id)
        event_stream(type='series', payload=metadata.sonarrSeriesId)
        event_stream(type='episode', payload=id)

        if settings.general.use_plex and settings.plex.update_series_library:
            plex_refresh_item(metadata.imdbId, is_movie=False, season=metadata.season,
                              episode=metadata.episode)
        if settings.general.use_jellyfin and settings.jellyfin.update_series_library:
            jellyfin_refresh_item(metadata.imdbId, is_movie=False, season=metadata.season,
                                  episode=metadata.episode, tvdb_id=metadata.tvdbId)
    else:
        store_subtitles_movie(id)
        event_stream(type='movie', payload=id)

        if settings.general.use_plex and settings.plex.update_movie_library:
            plex_refresh_item(metadata.imdbId, is_movie=True)
        if settings.general.use_jellyfin and settings.jellyfin.update_movie_library:
            jellyfin_refresh_item(metadata.imdbId, is_movie=True,
                                  tmdb_id=metadata.tmdbId)

    return '', 204
