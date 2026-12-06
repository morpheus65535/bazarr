from urllib.parse import parse_qs, urlparse

from subliminal_patch.core import Episode, Movie, SZProviderPool
from subliminal_patch.core_persistent import download_best_subtitles
from subliminal_patch.providers.assrt import AssrtProvider
from subliminal_patch.score import MAX_SCORES
from subzero.language import Language


ASSRT_BASE_URL = "https://api.assrt.net/v1"
AUTO_FILE_URL = "https://files.assrt.net/download/602333"
AUTO_VALID_SRT = b"1\r\n00:00:01,000 --> 00:00:02,000\r\nHello subtitle\r\n\r\n"
# Bazarr's default general.minimum_score_movie is 70% of MAX_SCORES['movie'].
DEFAULT_MOVIE_MIN_SCORE = int(MAX_SCORES["movie"] * 70 / 100)


def _automatic_pool(provider):
    pool = SZProviderPool(providers={"assrt"})
    pool.initialized_providers["assrt"] = provider
    return pool


def _automatic_video():
    # Keep title/year/source derived from a natural release; no title aliases.
    return Movie(
        "Backrooms.2026.1080p.WEB-DL.mkv",
        "Backrooms",
        year=2026,
        source="Web",
        resolution="1080p",
    )


def test_list_subtitles_with_current_search_schema(mocker, requests_mock):
    """Current Assrt results use m_langn, sub_name, and fileid."""
    mocker.patch("subliminal_patch.providers.assrt.sleep")
    requests_mock.get(
        f"{ASSRT_BASE_URL}/sub/search",
        json={
            "status": 0,
            "sub": {
                "subs": [
                    {
                        "fileid": 602333,
                        "sub_name": "[收藏级] 后室【中英双语注释+特效 蒙太奇字幕组】Backrooms.2026.匹配1小时50分WEB版.V2.zip",
                        "m_lang": "简体中文",
                        "m_langn": ["langchs"],
                    }
                ]
            },
        },
    )
    requests_mock.get(
        f"{ASSRT_BASE_URL}/sub/detail",
        json={
            "status": 0,
            "sub": {
                "subs": [
                    {
                        "filelist": [],
                        "url": "https://files.assrt.net/download/602333",
                    }
                ]
            },
        },
    )

    provider = AssrtProvider(token="fixture-token-not-real")
    provider.max_request_per_minute = 60
    try:
        video = Movie("Backrooms.2026.mkv", "后室", year=2026)
        subtitles = provider.list_subtitles(video, {Language("zho", "CN")})

        assert len(subtitles) == 1
        subtitle = subtitles[0]
        assert subtitle.language == Language("zho", "CN")
        assert subtitle.id == 602333
        assert subtitle.video_name == (
            "[收藏级] 后室【中英双语注释+特效 蒙太奇字幕组】"
            "Backrooms.2026.匹配1小时50分WEB版.V2.zip"
        )
        assert subtitle.download_link == "https://files.assrt.net/download/602333"
        assert requests_mock.request_history[1].qs["id"] == ["602333"]
    finally:
        provider.terminate()


def test_list_subtitles_with_legacy_search_schema(mocker, requests_mock):
    mocker.patch("subliminal_patch.providers.assrt.sleep")
    requests_mock.get(
        f"{ASSRT_BASE_URL}/sub/search",
        json={
            "status": 0,
            "sub": {
                "subs": [
                    {
                        "id": 123456,
                        "videoname": "Backrooms.2026.WEB-DL",
                        "lang": {"langlist": {"langchs": True, "langeng": False}},
                    }
                ]
            },
        },
    )

    provider = AssrtProvider(token="fixture-token-not-real")
    provider.max_request_per_minute = 60
    try:
        subtitles = provider.list_subtitles(
            Movie("Backrooms.2026.mkv", "后室", year=2026),
            {Language("zho", "CN")},
        )

        assert len(subtitles) == 1
        assert subtitles[0].id == 123456
        assert subtitles[0].language == Language("zho", "CN")
        assert subtitles[0].video_name == "Backrooms.2026.WEB-DL"
    finally:
        provider.terminate()


def test_current_schema_through_automatic_consumer_downloads_valid_subtitle(mocker, requests_mock):
    """Exercise provider, pool, score/selection and the actual download validator."""
    mocker.patch("subliminal_patch.providers.assrt.sleep")
    requests_mock.get(
        f"{ASSRT_BASE_URL}/sub/search",
        json={
            "status": 0,
            "sub": {
                "subs": [
                    {
                        "fileid": 602333,
                        "sub_name": "Backrooms.2026.WEB-DL",
                        "m_langn": ["langchs"],
                    }
                ]
            },
        },
    )
    requests_mock.get(
        f"{ASSRT_BASE_URL}/sub/detail",
        json={
            "status": 0,
            "sub": {"subs": [{"filelist": [], "url": AUTO_FILE_URL}]},
        },
    )
    requests_mock.get(AUTO_FILE_URL, content=AUTO_VALID_SRT)

    provider = AssrtProvider(token="fixture-token-not-real")
    provider.max_request_per_minute = 60
    video = _automatic_video()
    language = Language("zho", "CN")
    try:
        selected_by_video = download_best_subtitles(
            videos={video},
            languages={language},
            pool_instance=_automatic_pool(provider),
            min_score=DEFAULT_MOVIE_MIN_SCORE,
        )
        selected = selected_by_video[video]
        assert len(selected) == 1
        subtitle = selected[0]
        assert subtitle.id == 602333
        assert subtitle.language == language
        assert subtitle.score >= DEFAULT_MOVIE_MIN_SCORE
        assert subtitle.is_valid()
        assert subtitle.content == AUTO_VALID_SRT.replace(b"\r\n", b"\n")
        assert requests_mock.request_history[1].qs["id"] == ["602333"]
        assert requests_mock.request_history[2].url == AUTO_FILE_URL
    finally:
        provider.terminate()


def test_legacy_schema_through_automatic_consumer_still_downloads(mocker, requests_mock):
    mocker.patch("subliminal_patch.providers.assrt.sleep")
    file_url = "https://files.assrt.net/download/123456"
    requests_mock.get(
        f"{ASSRT_BASE_URL}/sub/search",
        json={
            "status": 0,
            "sub": {
                "subs": [
                    {
                        "id": 123456,
                        "videoname": "Backrooms.2026.WEB-DL",
                        "lang": {"langlist": {"langchs": True}},
                    }
                ]
            },
        },
    )
    requests_mock.get(
        f"{ASSRT_BASE_URL}/sub/detail",
        json={
            "status": 0,
            "sub": {
                "subs": [
                    {
                        "filelist": [],
                        "url": file_url,
                    }
                ]
            },
        },
    )
    requests_mock.get(file_url, content=AUTO_VALID_SRT)

    provider = AssrtProvider(token="fixture-token-not-real")
    provider.max_request_per_minute = 60
    video = _automatic_video()
    language = Language("zho", "CN")
    try:
        selected_by_video = download_best_subtitles(
            videos={video},
            languages={language},
            pool_instance=_automatic_pool(provider),
            min_score=DEFAULT_MOVIE_MIN_SCORE,
        )
        selected = selected_by_video[video]
        assert len(selected) == 1
        assert selected[0].id == 123456
        assert selected[0].is_valid()
        assert requests_mock.request_history[1].qs["id"] == ["123456"]
    finally:
        provider.terminate()


def test_current_schema_wrong_title_is_rejected_by_automatic_score_gate(mocker, requests_mock):
    mocker.patch("subliminal_patch.providers.assrt.sleep")
    requests_mock.get(
        f"{ASSRT_BASE_URL}/sub/search",
        json={
            "status": 0,
            "sub": {
                "subs": [
                    {
                        "fileid": 999001,
                        "sub_name": "Different.Movie.2026.WEB-DL",
                        "m_langn": ["langchs"],
                    }
                ]
            },
        },
    )

    provider = AssrtProvider(token="fixture-token-not-real")
    provider.max_request_per_minute = 60
    video = _automatic_video()
    try:
        selected_by_video = download_best_subtitles(
            videos={video},
            languages={Language("zho", "CN")},
            pool_instance=_automatic_pool(provider),
            min_score=DEFAULT_MOVIE_MIN_SCORE,
        )
        assert selected_by_video[video] == []
        assert len(requests_mock.request_history) == 1
        assert requests_mock.request_history[0].path_url.startswith("/v1/sub/search")
    finally:
        provider.terminate()


def test_current_schema_unresolvable_fileid_is_not_downloaded(mocker, requests_mock):
    mocker.patch("subliminal_patch.providers.assrt.sleep")
    requests_mock.get(
        f"{ASSRT_BASE_URL}/sub/search",
        json={
            "status": 0,
            "sub": {
                "subs": [
                    {
                        "fileid": 999001,
                        "sub_name": "Backrooms.2026.WEB-DL",
                        "m_langn": ["langchs"],
                    }
                ]
            },
        },
    )
    requests_mock.get(
        f"{ASSRT_BASE_URL}/sub/detail",
        json={"status": 0, "sub": {"subs": []}},
    )

    provider = AssrtProvider(token="fixture-token-not-real")
    provider.max_request_per_minute = 60
    video = _automatic_video()
    try:
        selected_by_video = download_best_subtitles(
            videos={video},
            languages={Language("zho", "CN")},
            pool_instance=_automatic_pool(provider),
            min_score=DEFAULT_MOVIE_MIN_SCORE,
        )
        assert selected_by_video[video] == []
        assert len(requests_mock.request_history) == 2
        assert requests_mock.request_history[1].qs["id"] == ["999001"]
    finally:
        provider.terminate()


def _search_queries(requests_mock) -> list[str]:
    """Return the ``q`` parameter of every /sub/search request, in order."""
    return [
        parse_qs(urlparse(req.url).query)["q"][0]
        for req in requests_mock.request_history
        if req.path_url.startswith("/v1/sub/search")
    ]


def test_episode_falls_back_to_alternative_series(mocker, requests_mock):
    mocker.patch("subliminal_patch.providers.assrt.sleep")
    requests_mock.get(
        f"{ASSRT_BASE_URL}/sub/search",
        [
            {"json": {"status": 0, "sub": {"subs": {}}}},
            {"json": {"status": 0, "sub": {"subs": {}}}},
            {"json": {"status": 0, "sub": {"subs": [
                {"fileid": 1, "sub_name": "x", "m_langn": ["langchs"]}]}}},
        ],
    )
    provider = AssrtProvider(token="fixture-token-not-real")
    provider.max_request_per_minute = 60
    video = Episode(
        "The.Eminence.in.Shadow.S02E09.mkv",
        "The Eminence in Shadow",
        2,
        9,
        alternative_series=["Kage no Jitsuryokusha ni Naritakute!", "Other Alt Title"],
    )
    try:
        subtitles = provider.query({Language("zho", "CN")}, video)
        assert _search_queries(requests_mock) == [
            "The Eminence in Shadow S02E09",
            "Kage no Jitsuryokusha ni Naritakute! S02E09",
            "Other Alt Title S02E09",
        ]
        assert len(subtitles) == 1
    finally:
        provider.terminate()


def test_episode_stops_at_first_alternative_with_results(mocker, requests_mock):
    mocker.patch("subliminal_patch.providers.assrt.sleep")
    requests_mock.get(
        f"{ASSRT_BASE_URL}/sub/search",
        [
            {"json": {"status": 0, "sub": {"subs": {}}}},
            {"json": {"status": 0, "sub": {"subs": [
                {"fileid": 1, "sub_name": "x", "m_langn": ["langchs"]}]}}},
            {"json": {"status": 0, "sub": {"subs": {}}}},
        ],
    )
    provider = AssrtProvider(token="fixture-token-not-real")
    provider.max_request_per_minute = 60
    video = Episode(
        "The.Eminence.in.Shadow.S02E09.mkv",
        "The Eminence in Shadow",
        2,
        9,
        alternative_series=["Kage no Jitsuryokusha ni Naritakute!", "Other Alt Title"],
    )
    try:
        provider.query({Language("zho", "CN")}, video)
        assert _search_queries(requests_mock) == [
            "The Eminence in Shadow S02E09",
            "Kage no Jitsuryokusha ni Naritakute! S02E09",
        ]
    finally:
        provider.terminate()


def test_movie_falls_back_to_alternative_titles(mocker, requests_mock):
    mocker.patch("subliminal_patch.providers.assrt.sleep")
    requests_mock.get(
        f"{ASSRT_BASE_URL}/sub/search",
        [
            {"json": {"status": 0, "sub": {"subs": {}}}},
            {"json": {"status": 0, "sub": {"subs": [
                {"fileid": 1, "sub_name": "x", "m_langn": ["langchs"]}]}}},
        ],
    )
    provider = AssrtProvider(token="fixture-token-not-real")
    provider.max_request_per_minute = 60
    video = Movie(
        "Backrooms.2026.1080p.WEB-DL.mkv",
        "Backrooms",
        year=2026,
        alternative_titles=["Hou Shi", "Backrooms"],
    )
    try:
        provider.query({Language("zho", "CN")}, video)
        assert _search_queries(requests_mock) == [
            "Backrooms 2026",
            "Hou Shi 2026",
        ]
    finally:
        provider.terminate()


def _search_result(*langs):
    return {"status": 0, "sub": {"subs": [
        {"id": 7, "videoname": "Some.Movie.2024.1080p.WEB-DL",
         "lang": {"langlist": {lang: True for lang in langs}}}]}}


def test_traditional_does_not_satisfy_plain_chinese(mocker, requests_mock):
    """Bazarr's Simplified Chinese is plain zho; Assrt's cht (zho-TW) must not match it."""
    mocker.patch("subliminal_patch.providers.assrt.sleep")
    requests_mock.get(f"{ASSRT_BASE_URL}/sub/search", json=_search_result("langcht"))
    provider = AssrtProvider(token="fixture-token-not-real")
    provider.max_request_per_minute = 60
    video = Movie("Some.Movie.2024.mkv", "Some Movie", year=2024)
    try:
        assert provider.list_subtitles(video, {Language("zho")}) == []
        subtitles = provider.list_subtitles(video, {Language("zho"), Language("zho", "TW")})
        assert [s.language for s in subtitles] == [Language("zho", "TW")]
    finally:
        provider.terminate()


def _detail_with_files(*names, archive_url="https://file0.assrt.net/download/7/pack.zip"):
    return {"status": 0, "sub": {"subs": [{
        "url": archive_url,
        "filelist": [{"f": name, "url": f"https://file0.assrt.net/onthefly/7/-/{i}/{name}"}
                     for i, name in enumerate(names)],
    }]}}


def test_detail_picks_file_by_script_keyword_and_prefers_single_language(mocker, requests_mock):
    mocker.patch("subliminal_patch.providers.assrt.sleep")
    names = ("CHS-ENG.Some.Movie.2024.srt", "CHT.Some.Movie.2024.srt",
             "CHT-ENG.Some.Movie.2024.srt", "CHS.Some.Movie.2024.srt")
    requests_mock.get(f"{ASSRT_BASE_URL}/sub/detail", json=_detail_with_files(*names))
    provider = AssrtProvider(token="fixture-token-not-real")
    provider.max_request_per_minute = 60
    video = Movie("Some.Movie.2024.mkv", "Some Movie", year=2024)
    requests_mock.get(f"{ASSRT_BASE_URL}/sub/search",
                      json=_search_result("langchs", "langcht", "langeng"))
    try:
        picked = {s.language: s._get_detail()["f"]
                  for s in provider.list_subtitles(video, {Language("zho"), Language("zho", "TW")})}
        assert picked == {Language("zho"): "CHS.Some.Movie.2024.srt",
                          Language("zho", "TW"): "CHT.Some.Movie.2024.srt"}
    finally:
        provider.terminate()


def test_per_file_download_error_falls_back_to_archive(mocker, requests_mock):
    """/onthefly/ answers 493 for some archives; the whole archive still downloads."""
    import io
    import zipfile

    mocker.patch("subliminal_patch.providers.assrt.sleep")
    member = "简体.Some.Movie.2024.srt"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        # no UTF-8 flag: the name is stored as GBK bytes and read back as cp437
        archive.writestr(zipfile.ZipInfo(member.encode("gbk").decode("cp437")), AUTO_VALID_SRT)
    requests_mock.get(f"{ASSRT_BASE_URL}/sub/search", json=_search_result("langchs"))
    requests_mock.get(f"{ASSRT_BASE_URL}/sub/detail", json=_detail_with_files(member))
    requests_mock.get(f"https://file0.assrt.net/onthefly/7/-/0/{member}", status_code=493)
    requests_mock.get("https://file0.assrt.net/download/7/pack.zip", content=buf.getvalue())
    provider = AssrtProvider(token="fixture-token-not-real")
    provider.max_request_per_minute = 60
    try:
        subtitle = provider.list_subtitles(Movie("Some.Movie.2024.mkv", "Some Movie", year=2024),
                                           {Language("zho")})[0]
        provider.download_subtitle(subtitle)
        assert b"Hello subtitle" in subtitle.content
    finally:
        provider.terminate()


def test_request_pacing_is_shared_between_provider_instances(mocker):
    """Series and movie searches run in parallel with separate provider instances."""
    from subliminal_patch.providers import assrt

    sleep = mocker.patch("subliminal_patch.providers.assrt.sleep")
    mocker.patch("subliminal_patch.providers.assrt.monotonic", return_value=1000.0)
    mocker.patch.object(assrt, "_last_request", [995.0])  # another instance asked 5 s ago
    assrt.throttle(5)  # quota 5/min -> 12 s between requests
    sleep.assert_called_once_with(7.0)
