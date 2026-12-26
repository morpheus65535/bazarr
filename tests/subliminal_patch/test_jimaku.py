from subliminal.video import Episode
from subliminal_patch.providers.jimaku import JimakuSubtitle
from subzero.language import Language


def _subtitle(video: Episode, filename: str) -> JimakuSubtitle:
    """Build a Jimaku subtitle for ``video`` with the given filename."""
    return JimakuSubtitle(Language("jpn"), video, "https://jimaku.cc/download/1", filename)


def _episode(**kwargs) -> Episode:
    """Build an episode for the Usagi Drop fixture with optional attribute overrides."""
    video = Episode("Usagi.Drop.S01E01.mkv", "Usagi Drop", 1, 1, year=2011)
    for key, value in kwargs.items():
        setattr(video, key, value)
    return video


def test_absolute_episode_matches_when_filename_uses_absolute_numbering():
    video = _episode(season=2, episode=1, absolute_episode=13)

    matches = _subtitle(video, "[Group] Usagi Drop - 13 [1080p].srt").get_matches(video)

    assert "episode" in matches
    assert "season" in matches


def test_standard_episode_match_does_not_infer_season():
    video = _episode(season=1, episode=1)

    matches = _subtitle(video, "Usagi Drop - E01 [TV].srt").get_matches(video)

    assert "episode" in matches
    assert "season" not in matches


def test_absolute_episode_ignored_when_guessed_season_conflicts():
    video = _episode(season=2, episode=1, absolute_episode=13)

    matches = _subtitle(video, "Usagi Drop S01E13.srt").get_matches(video)

    assert "episode" not in matches


def test_absolute_episode_ignored_when_video_has_no_absolute_episode():
    video = _episode(season=2, episode=1, absolute_episode=None)

    matches = _subtitle(video, "[Group] Usagi Drop - 13 [1080p].srt").get_matches(video)

    assert "episode" not in matches


def test_standard_episode_still_matches():
    video = _episode(season=1, episode=1)

    matches = _subtitle(video, "Usagi Drop - S01E01.srt").get_matches(video)

    assert "episode" in matches


def test_source_matches_blu_ray_subtitle_but_not_tv_subtitle():
    video = _episode(season=1, episode=1, source="Blu-ray", release_group="Pog42")

    bd = _subtitle(
        video, "[A.I.R.nesSub][Usagi_Drop][01][BDRIP][1920x1080_10bpp][AVC_FLAC].jp.srt").get_matches(video)
    tv = _subtitle(video, "Usagi Drop - E01 [TV].srt").get_matches(video)

    assert "source" in bd
    assert "source" not in tv


def test_srt_files_keep_audio_codec_priority():
    video = _episode(season=1, episode=1)

    matches = _subtitle(video, "Usagi Drop - E01.srt").get_matches(video)

    assert "audio_codec" in matches
