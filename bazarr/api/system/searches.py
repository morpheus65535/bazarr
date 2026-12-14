# coding=utf-8

from flask_restx import Resource, Namespace, reqparse
from unidecode import unidecode

from app.config import base_url, settings
from app.database import TableShows, TableMovies, TableSportsLeagues, database, select

from ..utils import authenticate

import textdistance 

api_ns_system_searches = Namespace('System Searches', description='Search for series, movies or sports leagues by '
                                                                  'name')


@api_ns_system_searches.route('system/searches')
class Searches(Resource):
    get_request_parser = reqparse.RequestParser()
    get_request_parser.add_argument('query', type=str, required=True,
                                    help='Series, movie or sports league name to search for')

    @authenticate
    @api_ns_system_searches.expect(get_request_parser)
    @api_ns_system_searches.response(200, 'Success')
    @api_ns_system_searches.response(401, 'Not Authenticated')
    def get(self):
        """List results from query"""
        args = self.get_request_parser.parse_args()
        query = unidecode(args.get('query')).lower()
        search_list = []

        if query:
            if settings.general.use_sonarr:
                # Get matching series
                search_list += database.execute(
                    select(TableShows.title,
                           TableShows.sonarrSeriesId,
                           TableShows.poster,
                           TableShows.year)
                    .order_by(TableShows.title)) \
                    .all()

            if settings.general.use_radarr:
                # Get matching movies
                search_list += database.execute(
                    select(TableMovies.title,
                           TableMovies.radarrId,
                           TableMovies.poster,
                           TableMovies.year)
                    .order_by(TableMovies.title)) \
                    .all()

            if settings.general.use_sportarr:
                # Get matching sports leagues
                search_list += database.execute(
                    select(TableSportsLeagues.title,
                           TableSportsLeagues.sportarrLeagueId,
                           TableSportsLeagues.poster,
                           TableSportsLeagues.sport)
                    .order_by(TableSportsLeagues.title)) \
                    .all()

        results = []

        for x in search_list:
            if query in unidecode(x.title).lower():
                if hasattr(x, 'sportarrLeagueId'):
                    # A league has no release year. The sport takes that place, as on the league poster card.
                    # Sportarr gives a complete image URL, so the poster needs no proxy.
                    results.append({
                        'title': x.title,
                        'sport': x.sport,
                        'sportarrLeagueId': x.sportarrLeagueId,
                        'poster': x.poster or None,
                    })
                    continue

                result = {
                    'title': x.title,
                    'year': x.year,
                }

                if hasattr(x, 'sonarrSeriesId'):
                    result['sonarrSeriesId'] = x.sonarrSeriesId
                    result['poster'] = f"{base_url}/images/series{x.poster}" if x.poster else None

                else:
                    result['radarrId'] = x.radarrId
                    result['poster'] = f"{base_url}/images/movies{x.poster}" if x.poster else None

                results.append(result)

        # sort results by how closely they match the query
        results = sorted(results, key=lambda x: textdistance.hamming.distance(query, x['title']))
        return results
