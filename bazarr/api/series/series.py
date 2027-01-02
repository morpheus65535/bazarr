# coding=utf-8

import operator

from flask_restx import Resource, Namespace, reqparse, fields, marshal
from functools import reduce

from app.database import get_exclusion_clause, TableEpisodes, TableShows, TableMissingSubtitles, database, select, \
    update, func
from sonarr.sync.series import update_one_series
from subtitles.indexer.series import list_missing_subtitles, series_scan_subtitles
from subtitles.mass_download import series_download_subtitles
from subtitles.wanted import wanted_search_missing_subtitles_series
from app.event_handler import event_stream
from api.swaggerui import subtitles_model, subtitles_language_model, audio_language_model
from subtitles.workflows.repository import workflow_exists

from api.utils import JsonObject, authenticate, None_Keys, postprocess, add_list_query_args, profile_filter_clause, \
    monitored_filter_clause, tags_filter_clause, series_audio_language_filter_clause, apply_sort, ended_filter_clause, \
    get_series_audio_languages

api_ns_series = Namespace('Series', description='List series metadata, update series languages profile or run actions '
                                                'for specific series.')


@api_ns_series.route('series')
class Series(Resource):
    get_request_parser = reqparse.RequestParser()
    get_request_parser.add_argument('start', type=int, required=False, default=0, help='Paging start integer')
    get_request_parser.add_argument('length', type=int, required=False, default=-1, help='Paging length integer')
    get_request_parser.add_argument('seriesid[]', type=int, action='append', required=False, default=[],
                                    help='Series IDs to get metadata for')
    add_list_query_args(get_request_parser)

    get_subtitles_model = api_ns_series.model('subtitles_model', subtitles_model)
    get_subtitles_language_model = api_ns_series.model('subtitles_language_model', subtitles_language_model)
    get_audio_language_model = api_ns_series.model('audio_language_model', audio_language_model)

    data_model = api_ns_series.model('series_data_model', {
        'alternativeTitles': fields.List(fields.String),
        'audio_language': fields.Nested(get_audio_language_model),
        'created_at_timestamp': fields.String(),
        'episodeFileCount': fields.Integer(default=0),
        'ended': fields.Boolean(),
        'episodeMissingCount': fields.Integer(default=0),
        'fanart': fields.String(),
        'imdbId': fields.String(),
        'lastAired': fields.String(),
        'monitored': fields.Boolean(),
        'overview': fields.String(),
        'path': fields.String(),
        'poster': fields.String(),
        'profileId': fields.Integer(),
        'seriesType': fields.String(),
        'sonarrSeriesId': fields.Integer(),
        'tags': fields.List(fields.String),
        'title': fields.String(),
        'tvdbId': fields.Integer(),
        'workflowId': fields.Integer(),
        'year': fields.String(),
    })

    get_response_model = api_ns_series.model('SeriesGetResponse', {
        'data': fields.Nested(data_model),
        'total': fields.Integer(),
    })

    @authenticate
    @api_ns_series.expect(get_request_parser)
    @api_ns_series.response(200, 'Success')
    @api_ns_series.response(401, 'Not Authenticated')
    def get(self) -> JsonObject:
        """List series metadata for specific series

        :return: the series and their total count.
        """
        args = self.get_request_parser.parse_args()
        start = args.get('start')
        length = args.get('length')
        seriesId = args.get('seriesid[]')
        sort_by = args.get('sort_by')
        sort_order = args.get('sort_order')
        monitored = args.get('monitored')
        profile_id = args.get('profileid')
        missing = args.get('missing')
        ended = args.get('ended')
        audio_language = args.get('audio_language')
        tags = args.get('tags[]')

        episodeFileCount = select(TableShows.sonarrSeriesId,
                                  func.count(TableEpisodes.sonarrSeriesId).label('episodeFileCount')) \
            .select_from(TableEpisodes) \
            .join(TableShows) \
            .group_by(TableShows.sonarrSeriesId)\
            .subquery()

        episodes_missing_conditions = [(TableMissingSubtitles.media_type == 'series'),
                                       (TableMissingSubtitles.media_id == TableEpisodes.sonarrEpisodeId)]
        episodes_missing_conditions += get_exclusion_clause('series')

        episodeMissingCount = select(TableShows.sonarrSeriesId,
                                     func.count(func.distinct(TableEpisodes.sonarrEpisodeId))
                                     .label('episodeMissingCount')) \
            .select_from(TableEpisodes) \
            .join(TableShows) \
            .join(TableMissingSubtitles, TableMissingSubtitles.media_id == TableEpisodes.sonarrEpisodeId) \
            .where(reduce(operator.and_, episodes_missing_conditions)) \
            .group_by(TableShows.sonarrSeriesId)\
            .subquery()

        stmt = select(TableShows.tvdbId,
                      TableShows.alternativeTitles,
                      TableShows.audio_language,
                      TableShows.created_at_timestamp,
                      TableShows.fanart,
                      TableShows.imdbId,
                      TableShows.monitored,
                      TableShows.overview,
                      TableShows.path,
                      TableShows.poster,
                      TableShows.profileId,
                      TableShows.seriesType,
                      TableShows.sonarrSeriesId,
                      TableShows.tags,
                      TableShows.title,
                      TableShows.year,
                      TableShows.ended,
                      TableShows.lastAired,
                      TableShows.workflowId,
                      episodeFileCount.c.episodeFileCount,
                      episodeMissingCount.c.episodeMissingCount) \
            .select_from(TableShows) \
            .join(episodeFileCount, TableShows.sonarrSeriesId == episodeFileCount.c.sonarrSeriesId, isouter=True) \
            .join(episodeMissingCount, TableShows.sonarrSeriesId == episodeMissingCount.c.sonarrSeriesId, isouter=True)

        where_clauses = []

        if len(seriesId) != 0:
            where_clauses.append(TableShows.sonarrSeriesId.in_(seriesId))
        if monitored is not None:
            where_clauses.append(monitored_filter_clause(TableShows.monitored, monitored))
        if profile_id is not None:
            where_clauses.append(profile_filter_clause(TableShows.profileId, profile_id))
        if args.get('workflowid') is not None:
            where_clauses.append(TableShows.workflowId == args['workflowid'])
        if missing is not None:
            missing_clause = func.coalesce(episodeMissingCount.c.episodeMissingCount, 0) > 0
            if missing != 'true':
                missing_clause = func.coalesce(episodeMissingCount.c.episodeMissingCount, 0) == 0
            where_clauses.append(missing_clause)
        if ended is not None:
            where_clauses.append(ended_filter_clause(TableShows.ended, ended))
        if audio_language is not None:
            where_clauses.append(series_audio_language_filter_clause(audio_language))
        if tags:
            where_clauses.append(tags_filter_clause(TableShows.tags, tags))

        if where_clauses:
            stmt = stmt.where(reduce(operator.and_, where_clauses))

        stmt = apply_sort(stmt, {
            'title': TableShows.sortTitle,
            'year': TableShows.year,
            'episodeFileCount': episodeFileCount.c.episodeFileCount,
            'episodeMissingCount': episodeMissingCount.c.episodeMissingCount,
            'profileId': TableShows.profileId,
            'createdAtTimestamp': TableShows.created_at_timestamp,
        }, TableShows.sortTitle, sort_by, sort_order)

        if length > 0:
            stmt = stmt.limit(length).offset(start)

        series = database.execute(stmt).all()
        audio_languages = get_series_audio_languages([
            row.sonarrSeriesId for row in series if row.audio_language == '[]'
        ])
        results = [postprocess({
            'tvdbId': x.tvdbId,
            'alternativeTitles': x.alternativeTitles,
            'audio_language': audio_languages[x.sonarrSeriesId] if x.audio_language == '[]' else x.audio_language,
            'created_at_timestamp': x.created_at_timestamp,
            'fanart': x.fanart,
            'imdbId': x.imdbId,
            'monitored': x.monitored,
            'overview': x.overview,
            'path': x.path,
            'poster': x.poster,
            'profileId': x.profileId,
            'workflowId': x.workflowId,
            'seriesType': x.seriesType,
            'sonarrSeriesId': x.sonarrSeriesId,
            'tags': x.tags,
            'title': x.title,
            'year': x.year,
            'ended': x.ended,
            'lastAired': x.lastAired,
            'episodeFileCount': x.episodeFileCount,
            'episodeMissingCount': x.episodeMissingCount,
        }) for x in series]

        count_stmt = select(func.count()) \
            .select_from(TableShows) \
            .join(episodeFileCount, TableShows.sonarrSeriesId == episodeFileCount.c.sonarrSeriesId, isouter=True) \
            .join(episodeMissingCount, TableShows.sonarrSeriesId == episodeMissingCount.c.sonarrSeriesId, isouter=True)
        if where_clauses:
            count_stmt = count_stmt.where(reduce(operator.and_, where_clauses))

        count = database.execute(count_stmt).scalar()

        return marshal({'data': results, 'total': count}, self.get_response_model)

    post_request_parser = reqparse.RequestParser()
    post_request_parser.add_argument('seriesid', type=int, action='append', required=False, default=[],
                                     help='Sonarr series ID')
    post_request_parser.add_argument('profileid', type=str, action='append', required=False, default=[],
                                     help='Languages profile(s) ID or "none"')
    post_request_parser.add_argument('workflowid', type=str, action='append', required=False, default=[],
                                     help='Subtitle workflow(s) ID, 65535 for the default workflow')

    @authenticate
    @api_ns_series.expect(post_request_parser)
    @api_ns_series.response(204, 'Success')
    @api_ns_series.response(401, 'Not Authenticated')
    @api_ns_series.response(400, 'A list does not have one value per series')
    @api_ns_series.response(404, 'Languages profile or subtitle workflow not found')
    def post(self) -> tuple[str, int]:
        """Update specific series languages profile or subtitle workflow

        ``profileid`` and ``workflowid`` are independent. Each one, when sent, has one value per ID.

        :return: the response body and status code.
        """
        args = self.post_request_parser.parse_args()
        seriesIdList = args.get('seriesid')
        profileIdList = args.get('profileid')

        # Everything about the lists is checked before anything is changed
        try:
            workflowIdList = [int(value) for value in args.get('workflowid')]
        except (TypeError, ValueError):
            return 'Subtitle workflow not found', 404
        if not all(workflow_exists(workflow_id) for workflow_id in workflowIdList):
            return 'Subtitle workflow not found', 404
        if workflowIdList and len(workflowIdList) != len(seriesIdList):
            return 'workflowid must have one value per series', 400
        if profileIdList and len(profileIdList) < len(seriesIdList):
            return 'profileid must have one value per series', 400
        # A workflow-only update must not do anything a profile change does
        workflow_only = bool(workflowIdList) and not profileIdList

        for idx in range(len(seriesIdList)):
            seriesId = seriesIdList[idx]

            if profileIdList:
                profileId = profileIdList[idx]

                if profileId in None_Keys:
                    profileId = None
                else:
                    try:
                        profileId = int(profileId)
                    except Exception:
                        return 'Languages profile not found', 404

            if workflowIdList:
                database.execute(
                    update(TableShows)
                    .values(workflowId=workflowIdList[idx])
                    .where(TableShows.sonarrSeriesId == seriesId))

            if profileIdList:
                database.execute(
                    update(TableShows)
                    .values(profileId=profileId)
                    .where(TableShows.sonarrSeriesId == seriesId))

                list_missing_subtitles(no=seriesId)

            event_stream(type='series', payload=seriesId)

            if workflow_only:
                continue

            episode_id_list = database.execute(
                select(TableEpisodes.sonarrEpisodeId)
                .where(TableEpisodes.sonarrSeriesId == seriesId))\
                .all()

            for item in episode_id_list:
                event_stream(type='episode-wanted', payload=item.sonarrEpisodeId)

        if not workflow_only:
            event_stream(type='badges')

        return '', 204

    patch_request_parser = reqparse.RequestParser()
    patch_request_parser.add_argument('seriesid', type=int, required=False, help='Sonarr series ID')
    patch_request_parser.add_argument('action', type=str, required=False, help='Action to perform from ["scan-disk", '
                                                                               '"search-missing", "search-wanted", "sync"]')

    @authenticate
    @api_ns_series.expect(patch_request_parser)
    @api_ns_series.response(204, 'Success')
    @api_ns_series.response(400, 'Unknown action')
    @api_ns_series.response(401, 'Not Authenticated')
    @api_ns_series.response(500, 'Series directory not found. Path mapping issue?')
    def patch(self):
        """Run actions on specific series"""
        args = self.patch_request_parser.parse_args()
        seriesid = args.get('seriesid')
        action = args.get('action')
        if action == "scan-disk":
            series_scan_subtitles(seriesid)
            return '', 204
        elif action == "search-missing":
            try:
                series_download_subtitles(seriesid)
            except OSError:
                return 'Series directory not found. Path mapping issue?', 500
            else:
                return '', 204
        elif action == "search-wanted":
            wanted_search_missing_subtitles_series()
            return '', 204
        elif action == "sync":
            update_one_series(seriesid, 'updated')
            return '', 204

        return 'Unknown action', 400
