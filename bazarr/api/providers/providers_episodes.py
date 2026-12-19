# coding=utf-8

from typing import cast

from api.utils import JsonObject

import os

from flask_restx import Resource, Namespace, reqparse, fields, marshal

from app.database import TableEpisodes, TableShows, database, select, get_subtitles
from utilities.path_mappings import path_mappings
from app.get_providers import get_providers
from subtitles.manual import manual_search, episode_manually_download_specific_subtitle
from subtitles.indexer.series import store_subtitles, list_missing_subtitles
from subtitles.language_utils import has_unindexed_external_subtitle

from ..utils import authenticate, normalize_flag_token

api_ns_providers_episodes = Namespace('Providers Episodes', description='List and download episodes subtitles manually')


@api_ns_providers_episodes.route('providers/episodes')
class ProviderEpisodes(Resource):
    get_request_parser = reqparse.RequestParser()
    get_request_parser.add_argument('episodeid', type=int, required=True, help='Episode ID')

    get_response_model = api_ns_providers_episodes.model('ProviderEpisodesGetResponse', {
        'dont_matches': fields.List(fields.String),
        'forced': fields.String(),
        'hearing_impaired': fields.String(),
        'language': fields.String(),
        'matches': fields.List(fields.String),
        'original_format': fields.String(),
        'orig_score': fields.Integer(),
        'provider': fields.String(),
        'release_info': fields.List(fields.String),
        'score': fields.Integer(),
        'score_without_hash': fields.Integer(),
        'subtitle': fields.String(),
        'uploader': fields.String(),
        'url': fields.String(),
    })

    @authenticate
    @api_ns_providers_episodes.response(401, 'Not Authenticated')
    @api_ns_providers_episodes.response(404, 'Episode not found')
    @api_ns_providers_episodes.response(500, 'Custom error messages')
    @api_ns_providers_episodes.expect(get_request_parser)
    def get(self) -> JsonObject | tuple[str, int]:
        """Search manually for an episode subtitles"""
        args = self.get_request_parser.parse_args()
        sonarrEpisodeId = args.get('episodeid')
        stmt = select(TableEpisodes.path,
                      TableEpisodes.sceneName,
                      TableShows.title,
                      TableShows.profileId,
                      TableEpisodes.missing_subtitles_calculated) \
            .select_from(TableEpisodes) \
            .join(TableShows) \
            .where(TableEpisodes.sonarrEpisodeId == sonarrEpisodeId)
        episodeInfo = database.execute(stmt).first()

        previously_indexed_subtitles = get_subtitles(sonarr_episode_id=sonarrEpisodeId) or []

        if not episodeInfo:
            return 'Episode not found', 404
        elif not len(previously_indexed_subtitles) or has_unindexed_external_subtitle(previously_indexed_subtitles):
            # subtitles indexing for this episode might be incomplete, we'll do it again
            store_subtitles(sonarrEpisodeId)
            episodeInfo = database.execute(stmt).first()
            if not episodeInfo:
                return 'Episode not found', 404
        elif not episodeInfo.missing_subtitles_calculated:
            # missing subtitles calculation for this episode is incomplete, we'll do it again
            list_missing_subtitles(epno=sonarrEpisodeId)
            episodeInfo = database.execute(stmt).first()
            if not episodeInfo:
                return 'Episode not found', 404

        title = episodeInfo.title
        if not episodeInfo.path:
            return 'Episode file not found. Path mapping issue?', 500
        episodePath = path_mappings.path_replace(episodeInfo.path)

        if not os.path.exists(episodePath):
            return 'Episode file not found. Path mapping issue?', 500

        sceneName = episodeInfo.sceneName
        profileId = episodeInfo.profileId

        providers_list = get_providers()

        data = manual_search(episodePath, profileId, providers_list, sceneName, title, 'series', media_id=sonarrEpisodeId)
        if isinstance(data, str):
            return data, 500
        return cast(JsonObject, marshal(data, self.get_response_model, envelope='data'))

    post_request_parser = reqparse.RequestParser()
    post_request_parser.add_argument('seriesid', type=int, required=True, help='Series ID')
    post_request_parser.add_argument('episodeid', type=int, required=True, help='Episode ID')
    post_request_parser.add_argument('hi', type=str, required=True, help='HI subtitles from ["True", "False"]')
    post_request_parser.add_argument('forced', type=str, required=True, help='Forced subtitles from ["True", "False"]')
    post_request_parser.add_argument('original_format', type=str, required=True,
                                     help='Use original subtitles format from ["True", "False"]')
    post_request_parser.add_argument('provider', type=str, required=True, help='Provider name')
    post_request_parser.add_argument('subtitle', type=str, required=True, help='Subtitle ID as returned by GET')

    @authenticate
    @api_ns_providers_episodes.expect(post_request_parser)
    @api_ns_providers_episodes.response(204, 'Success')
    @api_ns_providers_episodes.response(401, 'Not Authenticated')
    @api_ns_providers_episodes.response(404, 'Episode not found')
    @api_ns_providers_episodes.response(500, 'Custom error messages')
    def post(self):
        """Manually download an episode subtitles"""
        args = self.post_request_parser.parse_args()

        episode_manually_download_specific_subtitle(sonarr_series_id=args.get('seriesid'),
                                                    sonarr_episode_id=args.get('episodeid'),
                                                    hi=normalize_flag_token(args.get('hi')),
                                                    forced=normalize_flag_token(args.get('forced')),
                                                    use_original_format=normalize_flag_token(args.get('original_format')),
                                                    selected_provider=args.get('provider'),
                                                    subtitle=args.get('subtitle'),
                                                    job_id=None)

        return '', 204
