# coding=utf-8
# fmt: off

import logging
import json

from subliminal import Movie
from guessit.jsonutils import GuessitEncoder

from utilities.path_mappings import path_mappings
from app.database import TableEpisodes, TableMovies, TableSportsEvents, database, select
from utilities.video_analyzer import parse_video_metadata
from languages.get_languages import language_from_alpha3


def refine_from_ffprobe(path, video, require_streams=False, media_type=None, media_id=None):
    if media_id is not None:
        # Reverse mappings can overlap. Resolve the exact search row and check its mapped path.
        if media_type == 'movie':
            table, pk, key = TableMovies, TableMovies.radarrId, TableMovies.movie_file_id
            map_path = path_mappings.path_replace_movie
        elif media_type == 'sports':
            table, pk, key = TableSportsEvents, TableSportsEvents.id, TableSportsEvents.id.label('sports_event_id')
            map_path = path_mappings.path_replace_sports
        else:
            table, pk, key = TableEpisodes, TableEpisodes.sonarrEpisodeId, TableEpisodes.episode_file_id
            map_path = path_mappings.path_replace
        query = select(key, table.file_size, table.path)
        if media_type == 'sports':
            query = query.add_columns(TableSportsEvents.file_id)
        file_id = database.execute(query.where(pk == media_id)).first()
        if not file_id or map_path(file_id.path) != path:
            return video
    elif isinstance(video, Movie):
        file_id = database.execute(
            select(TableMovies.movie_file_id, TableMovies.file_size)
            .where(TableMovies.path == path_mappings.path_replace_reverse_movie(path))) \
            .first()
    else:
        file_id = database.execute(
            select(TableEpisodes.episode_file_id, TableEpisodes.file_size)
            .where(TableEpisodes.path == path_mappings.path_replace_reverse(path)))\
            .first()
        if not file_id:
            # A sports event is searched as an episode, but its row is in its own table.
            file_id = database.execute(
                select(TableSportsEvents.id.label('sports_event_id'), TableSportsEvents.file_size,
                       TableSportsEvents.file_id, TableSportsEvents.path)
                .where(TableSportsEvents.path == path_mappings.path_replace_reverse_sports(path))) \
                .first()

    if not file_id:
        return video

    if hasattr(file_id, 'movie_file_id'):
        identity = dict(movie_file_id=file_id.movie_file_id)
    elif hasattr(file_id, 'sports_event_id'):
        identity = dict(sports_event_id=file_id.sports_event_id, sports_file=(file_id.file_id, file_id.path))
    else:
        identity = dict(episode_file_id=file_id.episode_file_id)
    if require_streams:
        identity['require_streams'] = True
    data = parse_video_metadata(file=path, file_size=file_id.file_size, **identity)

    if not data or ('ffprobe' not in data and 'mediainfo' not in data):
        logging.debug(f"No cache available for this file: {path}")
        return video

    if data['ffprobe']:
        logging.debug('FFprobe found: %s', json.dumps(data['ffprobe'], cls=GuessitEncoder, indent=4,
                                                      ensure_ascii=False))
        parser_data = data['ffprobe']
        if require_streams and 'subtitle_streams' in parser_data and 'stream_mtime_ns' in parser_data:
            setattr(video, 'indexed_subtitles', (file_id.file_size, parser_data['stream_mtime_ns'],
                                                 parser_data['subtitle_streams']))
    elif data['mediainfo']:
        logging.debug('Mediainfo found: %s', json.dumps(data['mediainfo'], cls=GuessitEncoder, indent=4,
                                                        ensure_ascii=False))
        parser_data = data['mediainfo']
    else:
        parser_data = {}

    if 'video' not in parser_data:
        logging.debug('BAZARR parser was unable to find video tracks in the file!')
    else:
        if 'resolution' in parser_data['video'][0]:
            if not video.resolution:
                video.resolution = parser_data['video'][0]['resolution']
        if 'codec' in parser_data['video'][0]:
            if not video.video_codec:
                video.video_codec = parser_data['video'][0]['codec']
        if 'frame_rate' in parser_data['video'][0]:
            if not video.fps:
                if isinstance(parser_data['video'][0]['frame_rate'], float):
                    video.fps = parser_data['video'][0]['frame_rate']
                else:
                    try:
                        video.fps = parser_data['video'][0]['frame_rate'].magnitude
                    except AttributeError:
                        video.fps = parser_data['video'][0]['frame_rate']

    if 'audio' not in parser_data:
        logging.debug('BAZARR parser was unable to find audio tracks in the file!')
    else:
        if 'codec' in parser_data['audio'][0]:
            if not video.audio_codec:
                video.audio_codec = parser_data['audio'][0]['codec']
        for track in parser_data['audio']:
            if 'language' in track:
                language = track['language']
                if language is not None:
                    if hasattr(language, 'alpha3'):
                        alpha3 = language.alpha3
                    elif isinstance(language, str) and len(language) == 3 and language_from_alpha3(language) is not None:
                        alpha3 = str(language)
                    else:
                        continue
                    video.audio_languages.add(alpha3)

    return video
