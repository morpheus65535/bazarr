# coding=utf-8
# fmt: off

import logging
import time
import requests
from collections import namedtuple
from datetime import timedelta

from app.config import settings
from subliminal import Episode, region, __short_version__

logger = logging.getLogger(__name__)
refined_providers = {'animesubinfo', 'jimaku', 'tsukihime'}


class AniListClient(object):    
    def __init__(self, session=None, timeout=10):
        self.session = session or requests.Session()
        self.timeout = timeout
        self.session.headers['Content-Type'] = 'application/json'
        self.session.headers['User-Agent'] = 'Subliminal/%s' % __short_version__
    
    @region.cache_on_arguments(expiration_time=timedelta(days=1).total_seconds())
    def get_series_mappings(self):
        r = self.session.get(
            'https://raw.githubusercontent.com/Fribb/anime-lists/master/anime-list-mini.json',
            timeout=self.timeout
        )

        r.raise_for_status()
        return r.json()

    def get_series_entry(self, candidate_id_name, candidate_id_value):
        anime_list = self.get_series_mappings()
        
        tag_map = {
            "series_anidb_id": "anidb_id",
            "imdb_id": "imdb_id"
        }
        mapped_tag = tag_map.get(candidate_id_name, candidate_id_name)        
        
        def matches(value):
            # IMDb IDs are listed, as an anime can have several of them
            values = value if isinstance(value, list) else [value]
            return str(candidate_id_value) in map(str, values)

        obj = [obj for obj in anime_list if mapped_tag in obj and matches(obj[mapped_tag])]
        logger.debug(f"Based on '{mapped_tag}': '{candidate_id_value}', anime-list matched: {obj}")

        if len(obj) > 0:
            if candidate_id_name == "imdb_id":
                # Only movies are looked up by IMDb ID, which a movie can share with its series
                return next((entry for entry in obj if entry.get("type") == "MOVIE"), obj[0])
            return obj[0]
        else:
            logger.debug(f"Could not find corresponding entry with '{mapped_tag}': {candidate_id_value}")
        
        return None


def refine_from_anilist(path, video):
    # Safety checks
    if isinstance(video, Episode):
        if not video.series_anidb_id:
            return

    if refined_providers.intersection(settings.general.enabled_providers) and video.anilist_id is None:
        try:
            refine_anilist_ids(video)
        except Exception:
            # Providers that do not need these IDs must still be searched
            logger.exception("AniList refinement failed")


def refine_anilist_ids(video):
    anilist_client = AniListClient()
    
    if isinstance(video, Episode):
        candidate_id_name = "series_anidb_id"
    else:
        candidate_id_name = "imdb_id"
        
    candidate_id_value = getattr(video, candidate_id_name, None)
    if not candidate_id_value:
        logger.error(f"Found no value for property {candidate_id_name} of video.")
        return video
    
    entry = anilist_client.get_series_entry(candidate_id_name, candidate_id_value)
    if not entry:
        return video

    video.mal_id = entry.get("mal_id")

    anilist_id = entry.get("anilist_id")
    if not anilist_id:
        logger.error("This entry does not have an AniList ID")
        return video

    video.anilist_id = anilist_id
