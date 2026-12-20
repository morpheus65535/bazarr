import hashlib
import os
from pathlib import Path
from unittest.mock import Mock
import subprocess
import sys

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import scoped_session, sessionmaker
from subliminal import utils
from subliminal_patch import core

import subtitles.video_hash_cache as cache_module

SIZE = 11 * 1024 * 1024
OPENSUBTITLES_HASH = '0000000000b00000'
OTHER_HASHES = {
    'thesubdb': hashlib.md5(bytes(128 * 1024)).hexdigest(),
    'napiprojekt': hashlib.md5(bytes(10 * 1024 * 1024)).hexdigest(),
    'shooter': ';'.join([hashlib.md5(bytes(4096)).hexdigest()] * 4),
}


@pytest.fixture
def media(tmp_path, monkeypatch):
    video = tmp_path / 'Taxi.Driver.1976.1080p.mkv'
    with video.open('wb') as f:
        f.truncate(SIZE)
    db_path = tmp_path / 'bazarr.db'
    engine = create_engine(f'sqlite:///{db_path}', isolation_level='AUTOCOMMIT')
    with engine.begin() as conn:
        for table, pk, file_id in [
            ('table_movies', 'radarrId', 'movie_file_id'),
            ('table_episodes', 'sonarrEpisodeId', 'episode_file_id'),
            ('table_sports_events', 'id', 'file_id'),
        ]:
            conn.execute(text(f'CREATE TABLE {table} ("{pk}" INTEGER PRIMARY KEY, {file_id} INTEGER, '
                              'file_size INTEGER, path TEXT, video_hashes JSON)'))
            conn.execute(text(f'INSERT INTO {table} ("{pk}", {file_id}, file_size, path) '
                              'VALUES (1, 101, :size, :path)'), {'size': SIZE, 'path': str(video)})
    session = scoped_session(sessionmaker(bind=engine))
    monkeypatch.setattr(cache_module, 'database', session)
    yield video, db_path, session
    session.remove()
    engine.dispose()


def forbid_media_open(*_args, **_kwargs):
    pytest.fail('the search reopened a video whose hash was already cached')


def scan(video, media_type, providers):
    cache = cache_module.video_hash_cache(str(video), media_type, 1)
    return core.scan_video(str(video), providers=providers, hash_cache=cache)


@pytest.mark.parametrize('media_type', ['movie', 'series', 'sports'])
def test_hashes_reused_and_provider_aliases(media, monkeypatch, media_type):
    video, _, _ = media
    assert scan(video, media_type, ['opensubtitlescom', *OTHER_HASHES]).hashes == {
        'opensubtitlescom': OPENSUBTITLES_HASH, **OTHER_HASHES}
    monkeypatch.setattr(utils, 'open', forbid_media_open, raising=False)
    assert scan(video, media_type, ['bsplayer', 'napisy24', *OTHER_HASHES]).hashes == {
        'bsplayer': OPENSUBTITLES_HASH, 'napisy24': OPENSUBTITLES_HASH, **OTHER_HASHES}


@pytest.mark.parametrize('media_type,table,file_id', [
    ('movie', 'table_movies', 'movie_file_id'), ('series', 'table_episodes', 'episode_file_id'),
    ('sports', 'table_sports_events', 'file_id'),
])
def test_file_id_change_invalidates(media, media_type, table, file_id):
    video, _, session = media
    assert scan(video, media_type, ['opensubtitlescom']).hashes['opensubtitlescom'] == OPENSUBTITLES_HASH
    with video.open('r+b') as f:
        f.write(b'\x01')
    session.execute(text(f'UPDATE {table} SET {file_id} = 102'))
    assert scan(video, media_type, ['opensubtitlescom']).hashes['opensubtitlescom'] == '0000000000b00001'


def test_hash_survives_process_restart(media):
    video, db_path, _ = media
    scan(video, 'movie', ['opensubtitlescom'])
    code = '''
import sys
import bazarr.app.libs
from sqlalchemy import create_engine
from sqlalchemy.orm import scoped_session, sessionmaker
from subliminal import utils
from subliminal_patch import core
import subtitles.video_hash_cache as module
engine = create_engine("sqlite:///" + sys.argv[2], isolation_level="AUTOCOMMIT")
module.database = scoped_session(sessionmaker(bind=engine))
def forbid(*args, **kwargs): raise AssertionError("video reopened")
utils.open = forbid
cache = module.video_hash_cache(sys.argv[1], "movie", 1)
assert core.scan_video(sys.argv[1], providers=["opensubtitlescom"], hash_cache=cache).hashes["opensubtitlescom"] == sys.argv[3]
'''
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2] / 'bazarr'))
    subprocess.run([sys.executable, '-c', code, str(video), str(db_path), OPENSUBTITLES_HASH],
                   cwd=Path(__file__).resolve().parents[2], env=env, check=True)


def test_skip_hashing(media, monkeypatch):
    video, _, _ = media
    monkeypatch.setattr(utils, 'open', forbid_media_open, raising=False)
    cache = cache_module.video_hash_cache(str(video), 'movie', 1)
    assert core.scan_video(str(video), providers=['opensubtitlescom'], skip_hashing=True, hash_cache=cache).hashes == {}


def test_unavailable_cache_falls_back(media, monkeypatch):
    video, _, _ = media
    cache = cache_module.video_hash_cache(str(video), 'movie', 1)
    def fail():
        raise OperationalError('select', {}, Exception('offline'))
    monkeypatch.setattr(cache, '_row', fail)
    assert core.scan_video(str(video), providers=['opensubtitlescom'], hash_cache=cache).hashes['opensubtitlescom'] == OPENSUBTITLES_HASH


def test_disappearing_row_does_not_retry_calculation_errors(media):
    video, _, session = media
    cache = cache_module.video_hash_cache(str(video), 'movie', 1)
    session.execute(text('DELETE FROM table_movies'))
    calculate = Mock(side_effect=ValueError('hash failed'))
    with pytest.raises(ValueError, match='hash failed'):
        cache(str(video), video.stat(), 'opensubtitles', calculate)
    calculate.assert_called_once_with(str(video))


def test_empty_cached_digest_is_recomputed_and_replaced(media):
    video, _, session = media
    session.execute(text('UPDATE table_movies SET video_hashes = :cache'), {
        'cache': '{"file_id":101,"file_size":11534336,"hashes":{"opensubtitles":""}}',
    })
    cache = cache_module.video_hash_cache(str(video), 'movie', 1)
    assert cache(str(video), video.stat(), 'opensubtitles', utils.hash_opensubtitles) == OPENSUBTITLES_HASH
    assert cache(str(video), video.stat(), 'opensubtitles', forbid_media_open) == OPENSUBTITLES_HASH


def test_failed_hash_is_retried(media, monkeypatch):
    video, _, _ = media
    def fail(*_args, **_kwargs):
        raise PermissionError('temporary media read failure')
    with monkeypatch.context() as temporary:
        temporary.setattr(utils, 'open', fail, raising=False)
        with pytest.raises(PermissionError):
            scan(video, 'movie', ['opensubtitlescom'])
    assert scan(video, 'movie', ['opensubtitlescom']).hashes['opensubtitlescom'] == OPENSUBTITLES_HASH


def test_file_modified_during_hash_not_cached(media):
    video, _, _ = media
    cache = cache_module.video_hash_cache(str(video), 'movie', 1)
    before = video.stat()
    def mutate(path):
        with open(path, 'ab') as f:
            f.write(b'x')
        return 'digest'
    assert cache(str(video), before, 'opensubtitles', mutate) == 'digest'
    assert cache._row()[0] is None


def test_compact_json_is_preserved_when_adding_an_algorithm(media, monkeypatch):
    video, _, session = media
    session.execute(text("UPDATE table_movies SET video_hashes = :cache"), {
        'cache': '{"file_id":101,"file_size":11534336,"hashes":{"opensubtitles":"cached"}}',
    })
    cache = cache_module.video_hash_cache(str(video), 'movie', 1)
    assert cache(str(video), video.stat(), 'shooter', lambda _: 'shooter-hash') == 'shooter-hash'
    monkeypatch.setattr(utils, 'open', forbid_media_open, raising=False)
    assert scan(video, 'movie', ['opensubtitlescom', 'shooter']).hashes == {
        'opensubtitlescom': 'cached', 'shooter': 'shooter-hash'}


def test_search_entry_uses_database_cache(media, monkeypatch):
    from subtitles import utils as subtitle_utils
    video, _, _ = media
    monkeypatch.setattr(subtitle_utils, 'registered_refiners', {})
    monkeypatch.setattr(subtitle_utils.settings.general, 'skip_hashing', False)
    first = subtitle_utils.get_video(str(video), 'Taxi Driver', None,
                                    providers=['opensubtitlescom'], media_type='movie', media_id=1)
    assert first.hashes['opensubtitlescom'] == OPENSUBTITLES_HASH
    monkeypatch.setattr(utils, 'open', forbid_media_open, raising=False)
    second = subtitle_utils.get_video(str(video), 'Taxi Driver', None,
                                     providers=['opensubtitlescom'], media_type='movie', media_id=1)
    assert second.hashes['opensubtitlescom'] == OPENSUBTITLES_HASH


def test_migration_upgrade_and_downgrade():
    import importlib.util
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect
    migration_path = Path(__file__).resolve().parents[2] / 'migrations/versions/7a18cc50f39e_.py'
    spec = importlib.util.spec_from_file_location('hash_migration', migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine('sqlite://')
    tables = ('table_episodes', 'table_movies', 'table_sports_events')
    with engine.begin() as conn:
        for table in tables:
            conn.execute(text(f'CREATE TABLE {table} (id INTEGER PRIMARY KEY)'))
        migration.op = Operations(MigrationContext.configure(conn))
        migration.upgrade()
        migration.upgrade()  # Some startup paths already created columns from the current model.
        for table in tables:
            assert 'video_hashes' in {c['name'] for c in inspect(conn).get_columns(table)}
        migration.downgrade()
        for table in tables:
            assert 'video_hashes' in {c['name'] for c in inspect(conn).get_columns(table)}
    engine.dispose()


def test_concurrent_algorithms_do_not_overwrite_one_another(media):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    video, _, _ = media
    barrier = Barrier(2)
    def worker(algorithm):
        cache = cache_module.video_hash_cache(str(video), 'movie', 1)
        def calculate(_path):
            barrier.wait(timeout=10)
            return algorithm + '-digest'
        try:
            return cache(str(video), video.stat(), algorithm, calculate)
        finally:
            cache_module.database.remove()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, ['opensubtitles', 'shooter']))
    assert results == ['opensubtitles-digest', 'shooter-digest']
    cache = cache_module.video_hash_cache(str(video), 'movie', 1)
    assert cache(str(video), video.stat(), 'opensubtitles', forbid_media_open) == 'opensubtitles-digest'
    assert cache(str(video), video.stat(), 'shooter', forbid_media_open) == 'shooter-digest'


def test_missing_or_broken_row_does_not_prevent_search(media, monkeypatch):
    from subtitles import utils as subtitle_utils
    video, _, _ = media
    monkeypatch.setattr(subtitle_utils, 'registered_refiners', {})
    monkeypatch.setattr(subtitle_utils.settings.general, 'skip_hashing', False)
    def broken_execute(*args, **kwargs):
        raise OperationalError('connect', {}, Exception('offline'))
    monkeypatch.setattr(cache_module.database, 'execute', broken_execute)
    result = subtitle_utils.get_video(str(video), 'Taxi Driver', None,
                                      providers=['opensubtitlescom'], media_type='movie', media_id=1)
    assert result.hashes['opensubtitlescom'] == OPENSUBTITLES_HASH


def test_same_path_multiple_episodes_use_requested_row(media):
    video, _, session = media
    session.execute(text('INSERT INTO table_episodes ("sonarrEpisodeId", episode_file_id, file_size, path) '
                         'VALUES (2, 102, :size, :path)'), {'size': SIZE, 'path': str(video)})
    one = cache_module.video_hash_cache(str(video), 'series', 1)
    two = cache_module.video_hash_cache(str(video), 'series', 2)
    assert one.identity == 101
    assert two.identity == 102
    assert one(str(video), video.stat(), 'opensubtitles', lambda _: 'one') == 'one'
    assert two(str(video), video.stat(), 'opensubtitles', lambda _: 'two') == 'two'
    assert one(str(video), video.stat(), 'opensubtitles', forbid_media_open) == 'one'
    assert two(str(video), video.stat(), 'opensubtitles', forbid_media_open) == 'two'
    assert cache_module.video_hash_cache(str(video), 'series', 3) is None


def test_postgresql_migration_and_concurrent_hashes(tmp_path, monkeypatch):
    import importlib
    import importlib.util
    import uuid
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import event, inspect
    from sqlalchemy.engine import Engine
    url = os.environ.get('BAZARR_HASH_TEST_POSTGRES_URL')
    if not url:
        pytest.skip('set BAZARR_HASH_TEST_POSTGRES_URL to a PostgreSQL test database')
    # The SQLite test bootstrap installs this listener on every Engine class.
    # A production PostgreSQL configuration does not install it.
    db_module = importlib.import_module('app.database')
    listener = getattr(db_module, 'set_sqlite_pragma', None)
    if listener:
        event.remove(Engine, 'connect', listener)
    schema = 'bazarr_hash_test_' + uuid.uuid4().hex
    admin = create_engine(url, isolation_level='AUTOCOMMIT')
    engine = create_engine(url, isolation_level='AUTOCOMMIT',
                           connect_args={'options': '-csearch_path=' + schema})
    video = tmp_path / 'Taxi.Driver.1976.1080p.mkv'
    with video.open('wb') as f:
        f.truncate(SIZE)
    migration_path = Path(__file__).resolve().parents[2] / 'migrations/versions/7a18cc50f39e_.py'
    spec = importlib.util.spec_from_file_location('hash_pg_migration', migration_path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    tables = ('table_episodes', 'table_movies', 'table_sports_events')
    session = scoped_session(sessionmaker(bind=engine))
    created = False
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE SCHEMA {schema}'))
            created = True
        with engine.connect() as conn:
            conn.execute(text('CREATE TABLE table_episodes (id INTEGER PRIMARY KEY, video_hashes JSON)'))
            conn.execute(text('CREATE TABLE table_sports_events (id INTEGER PRIMARY KEY)'))
            conn.execute(text('CREATE TABLE table_movies ("radarrId" INTEGER PRIMARY KEY, '
                              'movie_file_id INTEGER, file_size BIGINT, path TEXT)'))
            migration.op = Operations(MigrationContext.configure(conn))
            migration.upgrade()
            migration.upgrade()
            for table in tables:
                assert 'video_hashes' in {c['name'] for c in inspect(conn).get_columns(table)}
            conn.execute(text('INSERT INTO table_movies ("radarrId", movie_file_id, file_size, path, video_hashes) '
                              'VALUES (1, 101, :size, :path, CAST(:cache AS JSON))'), {
                'size': SIZE, 'path': str(video),
                'cache': '{"file_id":101,"file_size":11534336,"hashes":{"original":"old"}}',
            })
        monkeypatch.setattr(cache_module, 'database', session)
        barrier = Barrier(2)
        def worker(algorithm):
            cache = cache_module.video_hash_cache(str(video), 'movie', 1)
            def calculate(_):
                barrier.wait(timeout=10)
                return algorithm + '-digest'
            try:
                return cache(str(video), video.stat(), algorithm, calculate)
            finally:
                cache_module.database.remove()
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert list(pool.map(worker, ['opensubtitles', 'shooter'])) == [
                'opensubtitles-digest', 'shooter-digest']
        cache = cache_module.video_hash_cache(str(video), 'movie', 1)
        for key, digest in [('original', 'old'), ('opensubtitles', 'opensubtitles-digest'),
                            ('shooter', 'shooter-digest')]:
            assert cache(str(video), video.stat(), key, forbid_media_open) == digest
        with engine.connect() as conn:
            conn.execute(text("UPDATE table_movies SET video_hashes = CAST('null' AS JSON)"))
        assert cache(str(video), video.stat(), 'opensubtitles', lambda _: 'after-null') == 'after-null'
        assert cache(str(video), video.stat(), 'opensubtitles', forbid_media_open) == 'after-null'
        with engine.connect() as conn:
            migration.op = Operations(MigrationContext.configure(conn))
            migration.downgrade()
            for table in tables:
                assert 'video_hashes' in {c['name'] for c in inspect(conn).get_columns(table)}
        assert cache(str(video), video.stat(), 'opensubtitles', forbid_media_open) == 'after-null'
    finally:
        session.remove()
        engine.dispose()
        if created:
            with admin.connect() as conn:
                conn.execute(text(f'DROP SCHEMA {schema} CASCADE'))
        admin.dispose()
        if listener:
            event.listen(Engine, 'connect', listener)


def test_cache_uses_forward_mapping_for_overlapping_destinations(media, monkeypatch):
    video, _, session = media
    server_path = '/srv/video/Taxi.Driver.1976.1080p.mkv'
    session.execute(text('UPDATE table_movies SET path = :path'), {'path': server_path})
    # The shorter destination comes first, so reversing the mapped path is ambiguous.
    monkeypatch.setattr(cache_module.path_mappings, 'path_mapping_movies', [
        ('/mnt/media', str(video.parent.parent)), ('/srv/video', str(video.parent)),
    ])
    cache = cache_module.video_hash_cache(str(video), 'movie', 1)
    assert cache is not None
    assert cache_module.video_hash_cache(str(video.with_name('other.mkv')), 'movie', 1) is None
    assert cache(str(video), video.stat(), 'opensubtitles', lambda _: 'expected') == 'expected'
    assert cache(str(video), video.stat(), 'opensubtitles', forbid_media_open) == 'expected'


def test_json_null_can_be_replaced_with_a_hash(media):
    video, _, session = media
    session.execute(text("UPDATE table_movies SET video_hashes = 'null'"))
    cache = cache_module.video_hash_cache(str(video), 'movie', 1)
    assert cache(str(video), video.stat(), 'opensubtitles', lambda _: 'expected') == 'expected'
    assert cache(str(video), video.stat(), 'opensubtitles', forbid_media_open) == 'expected'


def test_cache_retries_after_three_concurrent_write_conflicts(media, monkeypatch):
    video, _, _ = media
    target = cache_module.video_hash_cache(str(video), 'movie', 1)
    contender = cache_module.video_hash_cache(str(video), 'movie', 1)
    original_row = target._row
    competing_algorithms = iter([None, 'shooter', 'thesubdb', 'napiprojekt'])

    def read_with_competing_write():
        snapshot = original_row()
        algorithm = next(competing_algorithms, None)
        if algorithm:
            contender(str(video), video.stat(), algorithm, lambda _: algorithm + '-digest')
        return snapshot

    monkeypatch.setattr(target, '_row', read_with_competing_write)
    assert target(str(video), video.stat(), 'opensubtitles', lambda _: 'opensubtitles-digest') == 'opensubtitles-digest'
    for algorithm in ('opensubtitles', 'shooter', 'thesubdb', 'napiprojekt'):
        assert contender(str(video), video.stat(), algorithm, forbid_media_open) == algorithm + '-digest'


@pytest.mark.parametrize('manager_size', [SIZE + 1, 0, None])
def test_manager_size_that_differs_from_disk_still_caches(media, monkeypatch, manager_size):
    video, _, session = media
    session.execute(text('UPDATE table_movies SET file_size = :size'), {'size': manager_size})
    assert scan(video, 'movie', ['opensubtitlescom']).hashes['opensubtitlescom'] == OPENSUBTITLES_HASH
    with monkeypatch.context() as m:
        m.setattr(utils, 'open', forbid_media_open, raising=False)
        assert scan(video, 'movie', ['opensubtitlescom']).hashes['opensubtitlescom'] == OPENSUBTITLES_HASH

    # Same row and manager size, but the file on disk grew.
    with video.open('r+b') as f:
        f.truncate(SIZE + 4096)
    assert scan(video, 'movie', ['opensubtitlescom']).hashes['opensubtitlescom'] == '0000000000b01000'


def test_entries_without_disk_size_are_still_used(media, monkeypatch):
    video, _, session = media
    session.execute(text('UPDATE table_movies SET video_hashes = :cache'), {
        'cache': '{"file_id":101,"file_size":11534336,"hashes":{"opensubtitles":"cached"}}'})
    monkeypatch.setattr(utils, 'open', forbid_media_open, raising=False)
    assert scan(video, 'movie', ['opensubtitlescom']).hashes['opensubtitlescom'] == 'cached'


def test_manager_size_change_recalculates_once(media, monkeypatch):
    video, _, session = media
    assert scan(video, 'movie', ['opensubtitlescom']).hashes['opensubtitlescom'] == OPENSUBTITLES_HASH

    # The cache follows the manager's identity, so a new manager size means a new
    # entry even though the file on disk is unchanged.
    session.execute(text('UPDATE table_movies SET file_size = :size'), {'size': SIZE + 1})
    calculate = Mock(wraps=core.hash_opensubtitles)
    monkeypatch.setattr(core, 'hash_opensubtitles', calculate)
    for _ in range(2):
        assert scan(video, 'movie', ['opensubtitlescom']).hashes['opensubtitlescom'] == OPENSUBTITLES_HASH
    calculate.assert_called_once()
