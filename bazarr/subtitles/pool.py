# coding=utf-8
# fmt: off

import logging
import time

from inspect import getfullargspec
from subliminal_patch.core import SZProviderPool

from radarr.blacklist import get_blacklist_movie
from sportarr.blacklist import get_blacklist_sports
from sonarr.blacklist import get_blacklist
from app.get_providers import get_providers, get_providers_auth, provider_throttle, provider_pool, get_language_equals

from subtitles.workflows.whisper_slot import whisper_slot

from .utils import get_ban_list


# fmt: on
def _blacklist_for(media_type):
    if media_type == "series":
        return get_blacklist()
    elif media_type == "sports":
        return get_blacklist_sports()
    return get_blacklist_movie()


def _provider_configs() -> dict:
    """Return the providers configuration, with the Whisper concurrency limit given to the Whisper provider.

    :return: configuration by provider name.
    """
    configs = get_providers_auth()
    if "whisperai" in configs:
        configs["whisperai"]["download_guard"] = whisper_slot
    return configs


def _init_pool(media_type, profile_id=None, providers=None):
    pool = provider_pool()
    return pool(
        providers=providers or get_providers(),
        provider_configs=_provider_configs(),
        blacklist=_blacklist_for(media_type),
        throttle_callback=provider_throttle,
        ban_list=get_ban_list(profile_id),
        language_hook=None,
        language_equals=get_language_equals(),
    )


_pools = {}


def _get_pool(media_type, profile_id=None):
    try:
        return _pools[f'{media_type}_{profile_id or ""}']
    except KeyError:
        _update_pool(media_type, profile_id)

        return _pools[f'{media_type}_{profile_id or ""}']


_EMBEDDED_PROVIDER = "embeddedsubtitles"
_embedded_pools = {}


def _get_embedded_pool(media_type, profile_id=None):
    """Return a pool restricted to the embedded subtitles provider.

    Used by the "prefer embedded" behavior to search embedded tracks before
    querying external providers. Returns None when the embedded provider is not
    enabled.
    """
    if _EMBEDDED_PROVIDER not in (get_providers() or []):
        return None

    pool_key = f'{media_type}_{profile_id or ""}'
    pool = _embedded_pools.get(pool_key)
    if pool is None:
        pool = _init_pool(media_type, profile_id, providers=[_EMBEDDED_PROVIDER])
        _embedded_pools[pool_key] = pool
    else:
        pool.update(
            [_EMBEDDED_PROVIDER],
            _provider_configs(),
            _blacklist_for(media_type),
            get_ban_list(profile_id),
            get_language_equals(),
        )
    return pool


#: Providers a custom workflow reaches only through its ``embedded`` and ``whisper`` attempts.
WORKFLOW_LOCAL_PROVIDERS = frozenset({_EMBEDDED_PROVIDER, "whisperai"})
_WHISPER_PROVIDER = "whisperai"
_workflow_pools = {}
_whisper_pools = {}


def _restricted_pool(cache: dict, providers: list[str], media_type: str,
                     profile_id: int | None = None) -> SZProviderPool:
    """Return a cached provider pool limited to some providers, brought up to date with the settings.

    :param cache: pools of this kind, by media type and profile; filled here.
    :param providers: names of the providers the pool searches; must not be empty, or the pool would fall back
        to every provider.
    :param media_type: series, movie or sports, for the blacklist.
    :param profile_id: languages profile id, for the ban list.
    :return: the pool.
    """
    pool_key = f'{media_type}_{profile_id or ""}'
    pool = cache.get(pool_key)
    if pool is None:
        pool = _init_pool(media_type, profile_id, providers=providers)
        cache[pool_key] = pool
    else:
        pool.update(
            providers,
            _provider_configs(),
            _blacklist_for(media_type),
            get_ban_list(profile_id),
            get_language_equals(),
        )
    return pool


def get_workflow_pool(media_type: str, profile_id: int | None = None) -> SZProviderPool | None:
    """Return the pool of the ``providers`` source of a custom workflow.

    It holds the enabled and unthrottled providers except the embedded subtitles and Whisper providers, which a
    custom workflow reaches only through its ``embedded`` and ``whisper`` attempts. The default workflow and the
    manual search keep using :func:`_get_pool`.

    :param media_type: series, movie or sports.
    :param profile_id: languages profile id.
    :return: the pool, or ``None`` when no such provider is enabled and unthrottled.
    """
    providers = [name for name in (get_providers() or []) if name not in WORKFLOW_LOCAL_PROVIDERS]
    if not providers:
        return None
    return _restricted_pool(_workflow_pools, providers, media_type, profile_id)


def get_whisper_pool(media_type: str, profile_id: int | None = None) -> SZProviderPool | None:
    """Return a pool restricted to the Whisper provider, for the ``whisper`` source of a custom workflow.

    The Whisper concurrency limit is part of the provider configuration (see :func:`_provider_configs`).

    :param media_type: series, movie or sports.
    :param profile_id: languages profile id.
    :return: the pool, or ``None`` when the Whisper provider is not enabled or is throttled.
    """
    if _WHISPER_PROVIDER not in (get_providers() or []):
        return None
    return _restricted_pool(_whisper_pools, [_WHISPER_PROVIDER], media_type, profile_id)


def _update_pool(media_type, profile_id=None):
    pool_key = f'{media_type}_{profile_id or ""}'
    logging.debug("BAZARR updating pool: %s", pool_key)

    # Init a new pool if not present
    if pool_key not in _pools:
        logging.debug("BAZARR pool not initialized: %s. Initializing", pool_key)
        _pools[pool_key] = _init_pool(media_type, profile_id)

    pool = _pools[pool_key]
    if pool is None:
        return False

    return pool.update(
        get_providers(),
        _provider_configs(),
        _blacklist_for(media_type),
        get_ban_list(profile_id),
        get_language_equals(),
    )


def _pool_update(pool, media_type, profile_id=None):
    return pool.update(
        get_providers(),
        _provider_configs(),
        _blacklist_for(media_type),
        get_ban_list(profile_id),
        get_language_equals(),
    )


def update_pools(f):
    """Decorator that ensures all pools are updated on each function run.
    It will detect any config changes in Bazarr"""

    def decorated(*args, **kwargs):
        logging.debug("BAZARR updating pools: %s", _pools)

        start = time.time()
        args_spec = getfullargspec(f).args

        try:
            profile_id = kwargs["profile_id"]
        except KeyError:
            try:
                profile_id = args[args_spec.index("profile_id")]
            except (ValueError, IndexError):
                profile_id = None

        try:
            media_type = kwargs["media_type"]
        except KeyError:
            try:
                media_type = args[args_spec.index("media_type")]
            except (ValueError, IndexError):
                media_type = None

        updated = _update_pool(media_type, profile_id)

        if updated:
            logging.debug(
                "BAZARR pools update elapsed time: %sms",
                round((time.time() - start) * 1000, 2),
            )

        return f(*args, **kwargs)

    return decorated
