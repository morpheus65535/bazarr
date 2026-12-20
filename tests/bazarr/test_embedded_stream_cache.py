"""The indexer and the embedded provider should share one ffprobe read."""
from datetime import timedelta
import json
import os
import pickle
import shutil
import subprocess
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import OperationalError

from app.database import TableEpisodes, TableMovies, TableSportsEvents
from subliminal_patch.providers import embeddedsubtitles as embedded
from subtitles import utils
from subtitles.refiners import ffprobe
from subzero.language import Language
from utilities import video_analyzer as analyzer


# Times as ffprobe -sexagesimal prints them. A negative value signs every field.
TRACK = {'codec_type': 'subtitle', 'index': 3, 'codec_name': 'subrip',
         'tags': {'language': 'eng', 'title': 'English'},
         'start_time': '0:00:-0.125000', 'duration': '1:02:03.500000'}
DATA = os.path.join(os.path.dirname(__file__), '..', 'subliminal_patch', 'data')


@pytest.fixture
def media(tmp_path, memory_session, monkeypatch):
    path = tmp_path / 'Demo.2020.mkv'
    path.write_bytes(b'abc')
    monkeypatch.setattr(analyzer, 'database', memory_session)
    monkeypatch.setattr(ffprobe, 'database', memory_session)
    monkeypatch.setattr(analyzer.settings.general, 'embedded_subtitles_parser', 'ffprobe')
    monkeypatch.setattr(utils.settings.general, 'skip_hashing', True)
    monkeypatch.setattr(utils, 'registered_refiners', {'ffprobe': ffprobe.refine_from_ffprobe})
    monkeypatch.setattr('utilities.binaries.get_binary', lambda _: 'ffprobe')
    raw = [{'codec_type': 'video', 'index': 0}, TRACK]

    def know(video_path, context):
        context['debug_data'] = lambda: json.dumps({'streams': raw})
        return {'container': 'Matroska'}

    probe = Mock(side_effect=know)
    monkeypatch.setattr(analyzer, 'know', probe)
    return path, raw, probe


def search(path, kind='movie', providers=('embeddedsubtitles',)):
    title = 'Demo' if kind == 'movie' else 'Demo.S01E01'
    return utils.get_video(str(path), title, None, providers=providers, media_type=kind, media_id=1)


def subtitles(video):
    return embedded.EmbeddedSubtitlesProvider().list_subtitles(video, {Language('eng')})


@pytest.mark.parametrize('kind', ['movie', 'series', 'sports'])
def test_index_then_search(media, memory_session, monkeypatch, kind):
    path, _, probe = media
    fields = dict(path=str(path), title='Demo', file_size=3)
    if kind == 'movie':
        row = TableMovies(**fields, radarrId=1, tmdbId='1', movie_file_id=11)
        identity = {'movie_file_id': 11}
    else:
        path = path.rename(path.with_name('Demo.S01E01.mkv'))
        fields.update(path=str(path), season=1, episode=1)
        if kind == 'series':
            row = TableEpisodes(**fields, sonarrEpisodeId=1, episode_file_id=11)
            identity = {'episode_file_id': 11}
        else:
            row = TableSportsEvents(**fields, id=1, sportarrEventId=2, file_id=11)
            identity = {'sports_event_id': 1, 'sports_file': (11, str(path))}
    memory_session.add(row)
    memory_session.commit()
    analyzer.parse_video_metadata(str(path), 3, **identity)
    memory_session.commit()
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: pytest.fail('unexpected second probe'))
    for _ in range(2):
        embedded._get_memoized_video_container.cache_clear()
        found, = subtitles(search(path, kind))
        assert found.stream.index == 3
        assert found.stream.duration == timedelta(hours=1, minutes=2, seconds=3.5)
        assert found.stream.start_time == timedelta(milliseconds=-125)
        assert found.container.get_subtitles()[0].index == 3
    assert probe.call_count == 1

    # Same path, size and mtime, but a new file in the manager.
    if kind == 'sports':
        row.file_id = 12
    elif kind == 'series':
        row.episode_file_id = 12
    else:
        row.movie_file_id = 12
    memory_session.commit()
    assert subtitles(search(path, kind))[0].stream.index == 3
    assert probe.call_count == 2


def test_legacy_cache_is_upgraded_only_on_provider_search(media, memory_session, monkeypatch):
    path, raw, probe = media
    raw.clear()
    old = dict(ffprobe={'container': 'Matroska'}, mediainfo={}, file_id=11, file_size=3)
    memory_session.add(TableMovies(path=str(path), title='Demo', radarrId=1, tmdbId='1',
                                   movie_file_id=11, file_size=3, ffprobe_cache=pickle.dumps(old)))
    memory_session.commit()
    search(path, providers=['opensubtitlescom'])
    probe.assert_not_called()
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: pytest.fail('empty is a valid result'))
    assert subtitles(search(path)) == []
    assert subtitles(search(path)) == []
    assert probe.call_count == 1


def test_file_changes_while_indexing(media, memory_session):
    path, _, probe = media
    row = TableMovies(path=str(path), title='Demo', radarrId=1, tmdbId='1', movie_file_id=11, file_size=3)
    memory_session.add(row)
    memory_session.commit()
    original = probe.side_effect

    def replace(**kwargs):
        path.write_bytes(b'changed')
        return original(**kwargs)

    probe.side_effect = replace
    analyzer.parse_video_metadata(str(path), 3, movie_file_id=11)
    memory_session.refresh(row)
    assert row.ffprobe_cache is None


@pytest.mark.parametrize('invalid', [None, {}, [{'index': 'bad'}]])
def test_unusable_index_falls_back_to_fese(media, monkeypatch, invalid):
    path, _, _ = media
    video = embedded.Movie(str(path), 'Demo')
    video.original_path = str(path)
    video.indexed_subtitles = (3, path.stat().st_mtime_ns, invalid)
    run = Mock(return_value=Mock(stdout=json.dumps({'streams': [dict(TRACK, duration='60', start_time='0')]})))
    monkeypatch.setattr(subprocess, 'run', run)
    assert subtitles(video)[0].stream.index == 3
    run.assert_called_once()


def test_file_changes_between_refinement_and_search(media, memory_session, monkeypatch):
    path, _, _ = media
    memory_session.add(TableMovies(path=str(path), title='Demo', radarrId=1, tmdbId='1',
                                   movie_file_id=11, file_size=3))
    memory_session.commit()
    video = search(path)
    path.write_bytes(b'replaced')
    run = Mock(return_value=Mock(stdout='{"streams": []}'))
    monkeypatch.setattr(subprocess, 'run', run)
    assert subtitles(video) == []
    run.assert_called_once()


@pytest.mark.parametrize('write', [False, True])
def test_cache_failure_still_returns_probed_streams(media, memory_session, monkeypatch, write):
    path, _, probe = media
    memory_session.add(TableMovies(path=str(path), title='Demo', radarrId=1, tmdbId='1',
                                   movie_file_id=11, file_size=3))
    memory_session.commit()
    execute = memory_session.execute

    def unavailable(stmt):
        if stmt.is_update == write:
            raise OperationalError('cache', {}, Exception('unavailable'))
        return execute(stmt)

    monkeypatch.setattr(analyzer, 'database', Mock(execute=unavailable))
    assert subtitles(search(path))[0].stream.index == 3
    probe.assert_called_once()


def test_overlapping_mappings_use_the_requested_row(media, memory_session, monkeypatch):
    path, _, probe = media
    memory_session.add(TableMovies(path='/srv/video/' + path.name, title='Demo', radarrId=1, tmdbId='1',
                                   movie_file_id=11, file_size=3))
    memory_session.commit()
    monkeypatch.setattr(ffprobe.path_mappings, 'path_mapping_movies', [
        ('/mnt/media', str(path.parent.parent)), ('/srv/video', str(path.parent)),
    ])
    assert subtitles(search(path))[0].stream.index == 3
    probe.assert_called_once()
    other = path.with_name('Other.2020.mkv')
    other.write_bytes(b'abc')
    assert getattr(search(other), 'indexed_subtitles', None) is None


def test_missing_raw_output_keeps_metadata_and_provider_fallback(media, memory_session, monkeypatch):
    path, _, probe = media
    memory_session.add(TableMovies(path=str(path), title='Demo', radarrId=1, tmdbId='1',
                                   movie_file_id=11, file_size=3))
    memory_session.commit()
    probe.side_effect = lambda **kwargs: {'container': 'Matroska'}
    run = Mock(return_value=Mock(stdout='{"streams": []}'))
    monkeypatch.setattr(subprocess, 'run', run)
    assert subtitles(search(path)) == []
    assert subtitles(search(path)) == []
    run.assert_called_once()
    assert analyzer.parse_video_metadata(str(path), 3, movie_file_id=11)['ffprobe']['container'] == 'Matroska'
    probe.assert_called_once()


def test_touch_refreshes_persistent_streams_once(media, memory_session, monkeypatch):
    path, raw, probe = media
    memory_session.add(TableMovies(path=str(path), title='Demo', radarrId=1, tmdbId='1',
                                   movie_file_id=11, file_size=3))
    memory_session.commit()
    assert subtitles(search(path))[0].stream.index == 3
    timestamp = path.stat().st_mtime_ns + 2_000_000_000
    os.utime(path, ns=(timestamp, timestamp))
    raw[1] = dict(TRACK, index=4)
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: pytest.fail('stale stream index'))
    for _ in range(2):
        embedded._get_memoized_video_container.cache_clear()
        assert subtitles(search(path))[0].stream.index == 4
        memory_session.commit()
    assert probe.call_count == 2


@pytest.mark.parametrize('reported_size', [0, 99])
def test_stale_manager_size_reuses_tracks_after_restart(media, memory_session, monkeypatch, reported_size):
    path, raw, probe = media
    memory_session.add(TableMovies(path=str(path), title='Demo', radarrId=1, tmdbId='1',
                                   movie_file_id=11, file_size=reported_size))
    memory_session.commit()
    assert search(path, providers=['opensubtitlescom'])
    memory_session.commit()
    run = Mock(return_value=Mock(stdout='{"streams": []}'))
    monkeypatch.setattr(subprocess, 'run', run)
    for _ in range(2):
        embedded._get_memoized_video_container.cache_clear()
        found = subtitles(search(path))
        run.assert_not_called()
        assert found[0].stream.index == 3
    probe.assert_called_once()

    # A size change alone must invalidate the persisted tracks.
    timestamp = path.stat().st_mtime_ns
    path.write_bytes(b'longer')
    os.utime(path, ns=(timestamp, timestamp))
    raw[1] = dict(TRACK, index=4)
    for _ in range(2):
        embedded._get_memoized_video_container.cache_clear()
        assert subtitles(search(path))[0].stream.index == 4
        memory_session.commit()
    assert probe.call_count == 2
    run.assert_not_called()


@pytest.mark.parametrize('same_path', [True, False])
def test_sports_replacement_between_row_lookup_and_probe(media, memory_session, monkeypatch, same_path):
    path, raw, _ = media
    path = path.rename(path.with_name('Demo.S01E01.mkv'))
    new = path if same_path else path.with_name('New.S01E01.mkv')
    row = TableSportsEvents(id=1, title='Demo', season=1, episode=1, sportarrEventId=2,
                            file_id=11, path=str(path), file_size=3)
    memory_session.add(row)
    memory_session.commit()
    timestamp = path.stat().st_mtime_ns

    def replace(**kwargs):
        new.write_bytes(b'new')
        os.utime(new, ns=(timestamp, timestamp))
        row.file_id, row.path = 12, str(new)
        memory_session.commit()
        return analyzer.parse_video_metadata(**kwargs)

    monkeypatch.setattr(ffprobe, 'parse_video_metadata', replace)
    search(path, 'sports')
    memory_session.refresh(row)
    assert row.ffprobe_cache is None
    monkeypatch.setattr(ffprobe, 'parse_video_metadata', analyzer.parse_video_metadata)
    raw[1] = dict(TRACK, index=4)
    assert subtitles(search(new, 'sports'))[0].stream.index == 4


@pytest.mark.parametrize('text, seconds', [
    ('0:00:00.000000', 0), ('0:00:-0.023000', -0.023), ('0:-1:-1.500000', -61.5),
    ('-1:-1:-1.000000', -3661), ('1:52:05.844000', 6725.844),
])
def test_sexagesimal_times_are_converted_to_seconds(text, seconds):
    context = {'debug_data': lambda: json.dumps({'streams': [dict(TRACK, start_time=text)]})}
    assert analyzer._subtitle_streams(context)[0]['start_time'] == pytest.approx(seconds)


@pytest.mark.skipif(not shutil.which('ffprobe'), reason='needs ffprobe')
@pytest.mark.parametrize('name', ['file_1.mkv', 'file_2.mkv'])
def test_real_knowit_streams_match_a_direct_probe(tmp_path, memory_session, monkeypatch, name):
    """Real KnowIt and ffprobe: the stored tracks must give the provider's own result."""
    path = tmp_path / name
    shutil.copy(os.path.join(DATA, name), path)
    monkeypatch.setattr(analyzer, 'database', memory_session)
    monkeypatch.setattr(ffprobe, 'database', memory_session)
    monkeypatch.setattr(analyzer.settings.general, 'embedded_subtitles_parser', 'ffprobe')
    monkeypatch.setattr(utils.settings.general, 'skip_hashing', True)
    monkeypatch.setattr(utils, 'registered_refiners', {'ffprobe': ffprobe.refine_from_ffprobe})
    monkeypatch.setattr('utilities.binaries.get_binary', lambda _: shutil.which('ffprobe'))
    size = path.stat().st_size
    memory_session.add(TableMovies(path=str(path), title='Demo', radarrId=1, tmdbId='1',
                                   movie_file_id=11, file_size=size))
    memory_session.commit()
    languages = {Language.fromalpha2(code) for code in ('en', 'es', 'pt', 'de')} | {Language('por', 'BR')}

    def found(video):
        embedded._get_memoized_video_container.cache_clear()
        return [(s.id, repr(s.language), s.hearing_impaired, s.forced, s.release_info, s.extra_release_info)
                for s in embedded.EmbeddedSubtitlesProvider().list_subtitles(video, languages)]

    video = embedded.Movie(str(path), 'Demo')
    video.original_path = str(path)
    direct = found(video)
    assert direct

    analyzer.parse_video_metadata(str(path), size, movie_file_id=11)
    memory_session.commit()
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: pytest.fail('unexpected probe'))
    assert found(search(path)) == direct


def test_other_providers_refine_the_requested_row(media, memory_session, monkeypatch):
    path, _, _ = media
    memory_session.add(TableMovies(path='/srv/video/' + path.name, title='Demo', radarrId=1, tmdbId='1',
                                   movie_file_id=11, file_size=3))
    memory_session.commit()
    monkeypatch.setattr(ffprobe.path_mappings, 'path_mapping_movies', [
        ('/mnt/media', str(path.parent.parent)), ('/srv/video', str(path.parent)),
    ])
    calls = []
    monkeypatch.setattr(ffprobe, 'parse_video_metadata', lambda **kwargs: calls.append(kwargs))
    search(path, providers=['opensubtitlescom'])
    assert calls == [dict(file=str(path), file_size=3, movie_file_id=11)]
