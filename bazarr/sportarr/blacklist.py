# coding=utf-8

from datetime import datetime

from sqlalchemy import func

from app.database import TableBlacklistSports, TableSportsEvents, database, insert, delete, select
from app.event_handler import event_stream


def get_blacklist_sports():
    return [(item.provider, item.subs_id) for item in
            database.execute(
                select(TableBlacklistSports.provider, TableBlacklistSports.subs_id))
            .all()]


def blacklist_log_sports(sportarr_league_id, sports_event_id, provider, subs_id, language):
    database.execute(
        insert(TableBlacklistSports)
        .values(
            # The event can move to another league after the caller read it,
            # so the event row gives the league.
            sportarr_league_id=func.coalesce(
                select(TableSportsEvents.sportarrLeagueId)
                .where(TableSportsEvents.id == sports_event_id).scalar_subquery(),
                sportarr_league_id),
            sports_event_id=sports_event_id,
            timestamp=datetime.now(),
            provider=provider,
            subs_id=subs_id,
            language=language
        ))
    event_stream(type='sports-event-blacklist')


def blacklist_delete_sports(provider, subs_id):
    database.execute(
        delete(TableBlacklistSports)
        .where((TableBlacklistSports.provider == provider) & (TableBlacklistSports.subs_id == subs_id)))
    event_stream(type='sports-event-blacklist', action='delete')


def blacklist_delete_all_sports():
    database.execute(delete(TableBlacklistSports))
    event_stream(type='sports-event-blacklist', action='delete')
