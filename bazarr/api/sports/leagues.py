# coding=utf-8

import operator

from flask_restx import Resource, Namespace, reqparse, fields, marshal
from functools import reduce

from app.database import get_exclusion_clause, TableSportsEvents, TableSportsLeagues, TableMissingSubtitles, database, \
    select, update, func
from subtitles.indexer.sports import list_missing_subtitles_sports, sports_scan_subtitles
from subtitles.mass_download import league_download_subtitles
from subtitles.wanted import wanted_search_missing_subtitles_sports
from app.config import settings
from sportarr.sync import state as sync_state
from sportarr.sync.events import league_in_bazarr, read_league_events, write_league_events
from sportarr.sync.leagues import update_one_league
from sportarr.sync.utils import get_leagues_from_sportarr_api, get_tags
from app.event_handler import event_stream
from api.swaggerui import subtitles_language_model
from subtitles.workflows.repository import workflow_exists

from ..utils import JsonObject, authenticate, None_Keys, postprocess, add_list_query_args, profile_filter_clause, \
    monitored_filter_clause, tags_filter_clause, audio_language_filter_clause, apply_sort

api_ns_sports_leagues = Namespace('Sports Leagues', description='List sports leagues metadata, update languages '
                                                                'profile or run actions on specific leagues.')


@api_ns_sports_leagues.route('sports/leagues')
class SportsLeagues(Resource):
    get_request_parser = reqparse.RequestParser()
    get_request_parser.add_argument('start', type=int, required=False, default=0, help='Paging start integer')
    get_request_parser.add_argument('length', type=int, required=False, default=-1, help='Paging length integer')
    get_request_parser.add_argument('leagueid[]', type=int, action='append', required=False, default=[],
                                    help='Sportarr league IDs to get')
    add_list_query_args(get_request_parser)

    get_subtitles_language_model = api_ns_sports_leagues.model('subtitles_language_model', subtitles_language_model)

    data_model = api_ns_sports_leagues.model('sports_leagues_data_model', {
        'sportarrLeagueId': fields.Integer(),
        'externalId': fields.String(),
        'title': fields.String(),
        'sortTitle': fields.String(),
        'sport': fields.String(),
        'path': fields.String(),
        'poster': fields.String(),
        'fanart': fields.String(),
        'overview': fields.String(),
        'monitored': fields.Boolean(),
        'profileId': fields.Integer(),
        'workflowId': fields.Integer(),
        'tags': fields.List(fields.String),
        'audio_language': fields.Nested(get_subtitles_language_model),
        'created_at_timestamp': fields.String(),
        'alternativeTitles': fields.List(fields.String),
        'episodeFileCount': fields.Integer(),
        'episodeMissingCount': fields.Integer(),
    })

    get_response_model = api_ns_sports_leagues.model('SportsLeaguesGetResponse', {
        'data': fields.Nested(data_model),
        'total': fields.Integer(),
    })

    @authenticate
    @api_ns_sports_leagues.response(401, 'Not Authenticated')
    @api_ns_sports_leagues.doc(parser=get_request_parser)
    def get(self) -> JsonObject:
        """List sports leagues metadata

        :return: the leagues and their total count.
        """
        args = self.get_request_parser.parse_args()
        start = args.get('start')
        length = args.get('length')
        leagueId = args.get('leagueid[]')

        # Counted per playable file, because a row is one part. An event with
        # two parts needs subtitles for both.
        file_count = select(TableSportsEvents.sportarrLeagueId,
                            func.count().label('episodeFileCount')) \
            .group_by(TableSportsEvents.sportarrLeagueId).subquery()

        missing_conditions = [TableMissingSubtitles.media_type == 'sports']
        missing_conditions += get_exclusion_clause('sports')
        missing_count = select(TableSportsEvents.sportarrLeagueId,
                               func.count(func.distinct(TableSportsEvents.id)).label('episodeMissingCount')) \
            .select_from(TableSportsEvents) \
            .join(TableSportsLeagues) \
            .join(TableMissingSubtitles, TableMissingSubtitles.media_id == TableSportsEvents.id) \
            .where(reduce(operator.and_, missing_conditions)) \
            .group_by(TableSportsEvents.sportarrLeagueId).subquery()

        stmt = select(TableSportsLeagues.sportarrLeagueId,
                      TableSportsLeagues.externalId,
                      TableSportsLeagues.title,
                      TableSportsLeagues.sortTitle,
                      TableSportsLeagues.sport,
                      TableSportsLeagues.path,
                      TableSportsLeagues.poster,
                      TableSportsLeagues.fanart,
                      TableSportsLeagues.overview,
                      TableSportsLeagues.monitored,
                      TableSportsLeagues.profileId,
                      TableSportsLeagues.workflowId,
                      TableSportsLeagues.tags,
                      TableSportsLeagues.audio_language,
                      TableSportsLeagues.created_at_timestamp,
                      func.coalesce(file_count.c.episodeFileCount, 0).label('episodeFileCount'),
                      func.coalesce(missing_count.c.episodeMissingCount, 0).label('episodeMissingCount')) \
            .select_from(TableSportsLeagues) \
            .join(file_count, TableSportsLeagues.sportarrLeagueId == file_count.c.sportarrLeagueId, isouter=True) \
            .join(missing_count, TableSportsLeagues.sportarrLeagueId == missing_count.c.sportarrLeagueId, isouter=True)

        where_clauses = []
        if leagueId:
            where_clauses.append(TableSportsLeagues.sportarrLeagueId.in_(leagueId))
        if args.get('monitored') is not None:
            where_clauses.append(monitored_filter_clause(TableSportsLeagues.monitored, args['monitored']))
        if args.get('profileid') is not None:
            where_clauses.append(profile_filter_clause(TableSportsLeagues.profileId, args['profileid']))
        if args.get('workflowid') is not None:
            where_clauses.append(TableSportsLeagues.workflowId == args['workflowid'])
        if args.get('missing') is not None:
            missing_clause = func.coalesce(missing_count.c.episodeMissingCount, 0) > 0
            if args['missing'] == 'false':
                missing_clause = func.coalesce(missing_count.c.episodeMissingCount, 0) == 0
            where_clauses.append(missing_clause)
        if args.get('audio_language') is not None:
            where_clauses.append(audio_language_filter_clause(TableSportsLeagues.audio_language,
                                                               args['audio_language']))
        if args.get('tags[]'):
            where_clauses.append(tags_filter_clause(TableSportsLeagues.tags, args['tags[]']))
        if where_clauses:
            stmt = stmt.where(reduce(operator.and_, where_clauses))

        stmt = apply_sort(stmt, {
            'title': TableSportsLeagues.sortTitle,
            'sport': TableSportsLeagues.sport,
            'episodeFileCount': file_count.c.episodeFileCount,
            'episodeMissingCount': missing_count.c.episodeMissingCount,
            'profileId': TableSportsLeagues.profileId,
            'createdAtTimestamp': TableSportsLeagues.created_at_timestamp,
        }, TableSportsLeagues.sortTitle, args.get('sort_by'), args.get('sort_order'))

        if length > 0:
            stmt = stmt.limit(length).offset(start)

        results = [postprocess({
                'sportarrLeagueId': x.sportarrLeagueId,
                'externalId': x.externalId,
                'title': x.title,
                'sortTitle': x.sortTitle,
                'sport': x.sport,
                'path': x.path,
                'poster': x.poster,
                'fanart': x.fanart,
                'overview': x.overview,
                'monitored': x.monitored,
                'profileId': x.profileId,
                'workflowId': x.workflowId,
                'tags': x.tags,
                'audio_language': x.audio_language,
                'created_at_timestamp': x.created_at_timestamp,
                'alternativeTitles': [],
                'episodeFileCount': x.episodeFileCount,
                'episodeMissingCount': x.episodeMissingCount,
            }) for x in database.execute(stmt).all()]

        count_stmt = select(func.count()).select_from(TableSportsLeagues) \
            .join(missing_count, TableSportsLeagues.sportarrLeagueId == missing_count.c.sportarrLeagueId, isouter=True)
        if where_clauses:
            count_stmt = count_stmt.where(reduce(operator.and_, where_clauses))
        count = database.execute(count_stmt).scalar()

        return marshal({'data': results, 'total': count}, self.get_response_model)

    post_request_parser = reqparse.RequestParser()
    post_request_parser.add_argument('leagueid', type=int, action='append', required=False, default=[],
                                     help='Sportarr league ID')
    post_request_parser.add_argument('profileid', type=str, action='append', required=False, default=[],
                                     help='Languages profile(s) ID or "none"')
    post_request_parser.add_argument('workflowid', type=str, action='append', required=False, default=[],
                                     help='Subtitle workflow(s) ID, 65535 for the default workflow')

    @authenticate
    @api_ns_sports_leagues.doc(parser=post_request_parser)
    @api_ns_sports_leagues.response(204, 'Success')
    @api_ns_sports_leagues.response(401, 'Not Authenticated')
    @api_ns_sports_leagues.response(400, 'A list does not have one value per league')
    @api_ns_sports_leagues.response(404, 'Languages profile or subtitle workflow not found')
    def post(self) -> tuple[str, int]:
        """Update specific sports leagues languages profile or subtitle workflow

        ``profileid`` and ``workflowid`` are independent. Each one, when sent, has one value per ID.

        :return: the response body and status code.
        """
        args = self.post_request_parser.parse_args()
        leagueIdList = args.get('leagueid')
        profileIdList = args.get('profileid')

        # Everything about the lists is checked before anything is changed
        try:
            workflowIdList = [int(value) for value in args.get('workflowid')]
        except (TypeError, ValueError):
            return 'Subtitle workflow not found', 404
        if not all(workflow_exists(workflow_id) for workflow_id in workflowIdList):
            return 'Subtitle workflow not found', 404
        if workflowIdList and len(workflowIdList) != len(leagueIdList):
            return 'workflowid must have one value per league', 400
        if profileIdList and len(profileIdList) < len(leagueIdList):
            return 'profileid must have one value per league', 400
        # A workflow-only update must not do anything a profile change does
        workflow_only = bool(workflowIdList) and not profileIdList

        for idx in range(len(leagueIdList)):
            leagueId = leagueIdList[idx]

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
                    update(TableSportsLeagues)
                    .values(workflowId=workflowIdList[idx])
                    .where(TableSportsLeagues.sportarrLeagueId == leagueId))

            if profileIdList:
                database.execute(
                    update(TableSportsLeagues)
                    .values(profileId=profileId)
                    .where(TableSportsLeagues.sportarrLeagueId == leagueId))

                list_missing_subtitles_sports(no=leagueId)

            event_stream(type='sports-league', payload=leagueId)

            if workflow_only:
                continue

            event_id_list = database.execute(
                select(TableSportsEvents.id)
                .where(TableSportsEvents.sportarrLeagueId == leagueId))\
                .all()

            for item in event_id_list:
                event_stream(type='sports-event-wanted', payload=item.id)

        if not workflow_only:
            event_stream(type='badges')

        return '', 204

    patch_request_parser = reqparse.RequestParser()
    patch_request_parser.add_argument('leagueid', type=int, required=False, help='Sportarr league ID')
    patch_request_parser.add_argument('action', type=str, required=False,
                                      help='Action to perform from ["scan-disk", "search-missing", "search-wanted", '
                                           '"sync"]')

    @authenticate
    @api_ns_sports_leagues.doc(parser=patch_request_parser)
    @api_ns_sports_leagues.response(204, 'Success')
    @api_ns_sports_leagues.response(400, 'Unknown action')
    @api_ns_sports_leagues.response(401, 'Not Authenticated')
    @api_ns_sports_leagues.response(409, 'Another Sportarr sync holds the sports rows')
    @api_ns_sports_leagues.response(500, 'League directory not found. Path mapping issue?')
    def patch(self):
        """Run actions on specific sports leagues"""
        args = self.patch_request_parser.parse_args()
        leagueid = args.get('leagueid')
        action = args.get('action')
        if action == "scan-disk":
            sports_scan_subtitles(leagueid)
            return '', 204
        elif action == "search-missing":
            try:
                league_download_subtitles(leagueid)
            except OSError:
                return 'League directory not found. Path mapping issue?', 500
            else:
                return '', 204
        elif action == "search-wanted":
            wanted_search_missing_subtitles_sports()
            return '', 204
        elif action == "sync":
            # Every read of Sportarr comes first, with the rows free. A full
            # sync or the event stream can hold the rows, so the request then
            # waits briefly to write the league and its events in one hold,
            # and else answers busy before it wrote anything.
            league_data = get_leagues_from_sportarr_api(apikey_sportarr=settings.sportarr.apikey,
                                                        sportarr_league_id=leagueid)
            if not league_data:
                # The read logged why Sportarr did not answer.
                return '', 204
            tags = get_tags()
            with sync_state.syncing_league(leagueid):
                read = read_league_events(leagueid)
                try:
                    with sync_state.wait_limit(sync_state.STREAM_WRITE_WAIT):
                        with sync_state.writing():
                            update_one_league(leagueid, 'updated', sync_events_after_update=False,
                                              league_data=league_data, tagsDict=tags)
                            if read is not None and league_in_bazarr(leagueid):
                                write_league_events(leagueid, read)
                except sync_state.WriterBusy:
                    return 'Another Sportarr sync is running. Try again shortly.', 409
            return '', 204

        return 'Unknown action', 400
