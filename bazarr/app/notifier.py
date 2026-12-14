# coding=utf-8

from apprise import Apprise, AppriseAsset, NotifyFormat
import logging
import re
from urllib.parse import quote

from .config import settings
from .database import TableSettingsNotifier, TableEpisodes, TableShows, TableMovies, TableSportsEvents, \
    TableSportsLeagues, database, insert, delete, select


def update_notifier():
    # define apprise object
    a = Apprise()

    # Retrieve all the details
    results = a.details()

    notifiers_added = []
    notifiers_kept = []

    notifiers_in_db = [row.name for row in
                       database.execute(
                           select(TableSettingsNotifier.name))
                       .all()]

    for x in results['schemas']:
        if x['service_name'] not in notifiers_in_db:
            notifiers_added.append({'name': str(x['service_name']), 'enabled': 0})
            logging.debug(f'Adding new notifier agent: {x["service_name"]}')
        else:
            notifiers_kept.append(x['service_name'])

    notifiers_to_delete = [item for item in notifiers_in_db if item not in notifiers_kept]

    for item in notifiers_to_delete:
        database.execute(
            delete(TableSettingsNotifier)
            .where(TableSettingsNotifier.name == item))

    database.execute(
        insert(TableSettingsNotifier)
        .values(notifiers_added)
        .on_conflict_do_nothing())


def get_notifier_providers():
    return database.execute(
        select(TableSettingsNotifier.name, TableSettingsNotifier.url)
        .where(
            TableSettingsNotifier.enabled == 1,
            TableSettingsNotifier.url.is_not(None),
        ))\
        .all()


def send_notifications(sonarr_series_id, sonarr_episode_id, message):
    providers = get_notifier_providers()
    if not len(providers):
        return
    series = database.execute(
        select(TableShows)
        .where(TableShows.sonarrSeriesId == sonarr_series_id))\
        .scalars()\
        .first()
    if not series:
        return
    series_title = series.title
    series_year = series.year
    if series_year not in [None, '', '0']:
        series_year = f' ({series_year})'
    else:
        series_year = ''
    episode = database.execute(
        select(TableEpisodes)
        .where(TableEpisodes.sonarrEpisodeId == sonarr_episode_id))\
        .scalars()\
        .first()
    if not episode:
        return

    media_variables = {}
    media_variables.update(_build_media_variables(series, 'series'))
    media_variables.update(_build_media_variables(episode, 'episode'))

    _send(providers, media_variables,
          f"{series_title}{series_year} - S{episode.season:02d}E{episode.episode:02d} - {episode.title}", message,
          _series_links(series))


def send_notifications_movie(radarr_id, message):
    providers = get_notifier_providers()
    if not len(providers):
        return
    movie = database.execute(
        select(TableMovies)
        .where(TableMovies.radarrId == radarr_id))\
        .scalars()\
        .first()
    if not movie:
        return
    movie_title = movie.title
    movie_year = movie.year
    if movie_year not in [None, '', '0']:
        movie_year = f' ({movie_year})'
    else:
        movie_year = ''

    media_variables = _build_media_variables(movie, 'movie')

    _send(providers, media_variables, f"{movie_title}{movie_year}", message,
          _movie_links(movie))


def _movie_links(movie):
    # Same links as Radarr's Telegram notification
    links = []
    if movie.tmdbId:
        links.append(('TMDb', f'https://www.themoviedb.org/movie/{movie.tmdbId}'))
    if movie.imdbId:
        links.append(('IMDb', f'https://www.imdb.com/title/{movie.imdbId}'))
        links.append(('Trakt', f'https://trakt.tv/movies/{movie.imdbId}'))
    return links


def _series_links(series):
    # Same links as Sonarr's Telegram notification (TVMaze is not known to Bazarr)
    links = []
    if series.imdbId:
        links.append(('IMDb', f'https://www.imdb.com/title/{series.imdbId}'))
    if series.tvdbId:
        links.append(('TVDb', f'http://www.thetvdb.com/?tab=series&id={series.tvdbId}'))
        links.append(('Trakt', f'http://trakt.tv/search/tvdb/{series.tvdbId}?id_type=show'))
    return links


# Matches the message built in subtitles/processing.py (process_subtitle)
_RESULT_RE = re.compile(r'^(?P<language>.+) subtitles (?P<action>upgraded|manually downloaded|downloaded) '
                        r'from (?P<provider>.+) with a score of (?P<score>[\d.]+)%\.$')


def _send(providers, media_variables, media_title, message, links):
    asset = AppriseAsset(async_mode=False)
    apobj = Apprise(asset=asset)
    enhanced = Apprise(asset=asset)

    for provider in providers:
        if provider.name in {"Form", "XML", "JSON"}:
            # Machine-readable endpoints always get the legacy message
            apobj.add(_expand_notifier_url(provider.url, media_variables))
        elif settings.general.enhanced_notifications:
            enhanced.add(provider.url)
        else:
            apobj.add(provider.url)

    if len(apobj):
        apobj.notify(title='Bazarr notification', body=f"{media_title} : {message}")

    if len(enhanced):
        # Radarr/Sonarr layout: title, media, details, one link per line. Plain text: Apprise applies the
        # native formatting (bold title, escaping) of each service.
        title = 'Bazarr - Notification'
        lines = [media_title, message]
        if message.startswith('There are no missing subtitles'):
            title = 'Bazarr - No Missing Subtitles'
        elif m := _RESULT_RE.match(message):
            title = f"Bazarr - Subtitle {m['action'].title()}"
            lines = [media_title, f"Language: {m['language']}", f"Provider: {m['provider']}",
                     f"Score: {m['score']}%"]
        lines += [f"{label}: {url}" for label, url in links]
        enhanced.notify(title=title, body='\n'.join(lines), body_format=NotifyFormat.TEXT)


def send_notifications_sports(sportarr_league_id, sports_event_id, message):
    providers = get_notifier_providers()
    if not len(providers):
        return
    league = database.execute(
        select(TableSportsLeagues)
        .where(TableSportsLeagues.sportarrLeagueId == sportarr_league_id))\
        .scalars()\
        .first()
    if not league:
        return
    event = database.execute(
        select(TableSportsEvents)
        .where(TableSportsEvents.id == sports_event_id))\
        .scalars()\
        .first()
    if not event:
        return

    media_variables = {}
    media_variables.update(_build_media_variables(league, 'league'))
    media_variables.update(_build_media_variables(event, 'event'))

    asset = AppriseAsset(async_mode=False)

    apobj = Apprise(asset=asset)

    for provider in providers:
        if provider.name in {"Form", "XML", "JSON"}:
            apobj.add(_expand_notifier_url(provider.url, media_variables))
        else:
            apobj.add(provider.url)

    # One event can have several files. The part name tells them apart.
    part = f" - {event.partName}" if event.partName else ""
    apobj.notify(
        title='Bazarr notification',
        body=f"{league.title} - {event.title}{part} : {message}",
    )


def _build_media_variables(record, prefix):
    if record is None or not prefix:
        return {}

    return {f'bazarr_{prefix}_{key}': value for key, value in record.to_dict().items()}


def _expand_notifier_url(url, media_variables):
    if url is None or not media_variables:
        return url

    # Looks for {bazarr_*} placeholders in the URL string
    placeholder_pattern = re.compile(r'\{(bazarr_[A-Za-z0-9_]+)\}')

    def replace(match):
        key = match.group(1)
        if key not in media_variables:
            return ''

        value = media_variables[key]
        if value is None:
            return ''

        return quote(str(value), safe='')

    return placeholder_pattern.sub(replace, url)
