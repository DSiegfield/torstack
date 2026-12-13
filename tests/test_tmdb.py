"""Testes: o cliente do TMDB."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from torstack.config import LibraryConfig, TmdbConfig
from torstack.library.media import Chart, MediaInfo
from torstack.library.service import LibraryService
from torstack.library.tmdb import TMDB_FRESH, TMDB_IMAGES, TMDB_LIST_FRESH, TMDB_MISS, Tmdb
from torstack.library.watch import WatchLog
from torstack.names import MediaKind
from torstack.net import AppError

MOVIE_DETAILS = {
    "id": 693134,
    "title": "Duna: Parte Dois",
    "release_date": "2024-02-27",
    "overview": "",
    "vote_average": 8.234,
    "vote_count": 6000,
    "runtime": 167,
    "genres": [{"id": 878, "name": "Ficção científica"}, {"id": 12, "name": "Aventura"}],
    "poster_path": "/czembW0Rk1Ke7lCJGahbOhdCuhV.jpg",
}


JPEG = b"\xff\xd8\xff\xe0fake"


class FakeTmdb:
    """Responde aos URLs do TMDB e conta os pedidos."""

    def __init__(self, search: list[dict[str, object]], poster: bytes = JPEG) -> None:
        self.search = search
        self.poster = poster
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        if url.startswith(TMDB_IMAGES):
            return self.poster
        if "/search/" in url:
            # com o ano não encontra (o ano do release às vezes está errado), sem o ano encontra
            return json.dumps({"results": [] if "year=" in url else self.search}).encode()
        if "language=en-US" in url:
            return json.dumps({**MOVIE_DETAILS, "overview": "Paul joins the Fremen."}).encode()
        return json.dumps(MOVIE_DETAILS).encode()


class TmdbLookup(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.cache = Path(self.dir.name)
        self.now = 1_000_000.0

    def tearDown(self) -> None:
        self.dir.cleanup()

    def tmdb(self, fake: FakeTmdb, key: str = "abc") -> Tmdb:
        return Tmdb(TmdbConfig(api_key=key), self.cache, fake, lambda: self.now)

    def test_from_tmdb_series(self) -> None:
        info = MediaInfo.from_tmdb(
            MediaKind.SERIES,
            {
                "id": 95396,
                "name": "Severance",
                "first_air_date": "2022-02-17",
                "episode_run_time": [50],
                "poster_path": "../../etc/passwd",
            },
        )
        self.assertEqual((info.title, info.year, info.runtime), ("Severance", 2022, 50))
        self.assertEqual(info.poster, "")  # caminho que não é do TMDB não passa
        self.assertEqual(info.url, "https://www.themoviedb.org/tv/95396")
        with self.assertRaises(AppError):
            MediaInfo.from_tmdb(MediaKind.MOVIE, {"title": "sem id"})

    def test_lookup_caches_info_and_poster(self) -> None:
        fake = FakeTmdb([{"id": 693134}])
        tmdb = self.tmdb(fake)
        info = tmdb.lookup(MediaKind.MOVIE, "Dune Part Two", 2023)
        assert info is not None
        self.assertEqual(info.title, "Duna: Parte Dois")
        self.assertEqual(info.overview, "Paul joins the Fremen.")  # sinopse em inglês quando falta a pt-PT
        self.assertEqual(info.rating, 8.2)
        self.assertEqual(info.genres, ["Ficção científica", "Aventura"])
        self.assertEqual(tmdb.poster_file(MediaKind.MOVIE, 693134).read_bytes(), JPEG)
        asked = len(fake.urls)
        self.assertEqual(tmdb.lookup(MediaKind.MOVIE, "dune  part two", 2023), info)
        self.assertEqual(len(fake.urls), asked)  # da cache
        self.now += TMDB_FRESH + 1
        tmdb.lookup(MediaKind.MOVIE, "Dune Part Two", 2023)
        self.assertGreater(len(fake.urls), asked)  # passou da validade

    def test_misses_are_cached_for_less_time(self) -> None:
        fake = FakeTmdb([])
        tmdb = self.tmdb(fake)
        self.assertIsNone(tmdb.lookup(MediaKind.SERIES, "Nada Disto", None))
        asked = len(fake.urls)
        self.assertIsNone(tmdb.lookup(MediaKind.SERIES, "Nada Disto", None))
        self.assertEqual(len(fake.urls), asked)
        self.now += TMDB_MISS + 1
        tmdb.lookup(MediaKind.SERIES, "Nada Disto", None)
        self.assertGreater(len(fake.urls), asked)

    def test_bad_poster_is_dropped(self) -> None:
        tmdb = self.tmdb(FakeTmdb([{"id": 693134}], poster=b"<html>"))
        info = tmdb.lookup(MediaKind.MOVIE, "Dune Part Two", None)
        assert info is not None
        self.assertEqual(info.poster, "")
        self.assertFalse(tmdb.poster_file(MediaKind.MOVIE, 693134).exists())

    def test_without_key_asks_nothing(self) -> None:
        fake = FakeTmdb([{"id": 1}])
        self.assertIsNone(self.tmdb(fake, key="").lookup(MediaKind.MOVIE, "Dune", None))
        self.assertEqual(fake.urls, [])
        self.assertEqual(list(self.cache.iterdir()), [])


SEVERANCE = {
    "id": 95396,
    "name": "Ruptura",
    "first_air_date": "2022-02-17",
    "seasons": [
        {"season_number": 0, "name": "Especiais", "episode_count": 3, "air_date": ""},
        {"season_number": 2, "name": "Temporada 2", "episode_count": 10, "air_date": "2025-01-17"},
        {"season_number": 1, "name": "Temporada 1", "episode_count": 9, "air_date": "2022-02-17"},
    ],
}


class FakeLists:
    """O TMDB das listas: títulos em pt-PT ou em inglês conforme a língua pedida."""

    def __init__(self) -> None:
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        english = "language=en-US" in url
        if "/season/2" in url:
            episodes = [
                {"episode_number": 2, "name": "Dois", "air_date": "2025-01-24", "runtime": 50},
                {"episode_number": 1, "name": "Um", "air_date": "2025-01-17", "runtime": 55},
                {"episode_number": 0, "name": "lixo"},
            ]
            return json.dumps({"episodes": episodes}).encode()
        if "/tv/95396" in url and "/recommendations" not in url:
            return json.dumps({**SEVERANCE, "name": "Severance" if english else "Ruptura"}).encode()
        results = [
            {"id": 95396, "name": "Severance" if english else "Ruptura", "first_air_date": "2022-02-17"},
            {"id": 1, "name": "Only Here"},
            {"id": 2, "name": "Godzilla Minus Zero" if english else "ゴジラ-0.0"},
            {"name": "sem id"},
        ]
        return json.dumps({"results": results}).encode()


class TmdbLists(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.now = 1_000_000.0
        self.fake = FakeLists()
        self.tmdb = Tmdb(TmdbConfig(api_key="abc"), self.root / "cache", self.fake, lambda: self.now)

    def tearDown(self) -> None:
        self.dir.cleanup()

    def test_chart_routes(self) -> None:
        self.assertEqual(Chart.TRENDING.route(MediaKind.SERIES), "trending/tv/week")
        self.assertEqual(Chart.CURRENT.route(MediaKind.MOVIE), "movie/now_playing")
        self.assertEqual(Chart.CURRENT.route(MediaKind.SERIES), "tv/on_the_air")
        self.assertEqual(Chart.TOP_RATED.route(MediaKind.MOVIE), "movie/top_rated")

    def test_discover_fills_english_and_caches(self) -> None:
        items = self.tmdb.discover(Chart.POPULAR, MediaKind.SERIES, 99)
        self.assertEqual(
            [(i.title, i.english) for i in items],
            [
                ("Ruptura", "Severance"),
                ("Only Here", "Only Here"),
                ("Godzilla Minus Zero", "Godzilla Minus Zero"),
            ],
        )
        self.assertTrue(all("page=50" in url for url in self.fake.urls))
        asked = len(self.fake.urls)
        self.tmdb.discover(Chart.POPULAR, MediaKind.SERIES, 50)
        self.assertEqual(len(self.fake.urls), asked)  # da cache
        self.now += TMDB_LIST_FRESH + 1
        self.tmdb.discover(Chart.POPULAR, MediaKind.SERIES, 50)
        self.assertGreater(len(self.fake.urls), asked)

    def test_find_and_similar(self) -> None:
        self.assertEqual(self.tmdb.find(MediaKind.SERIES, "  "), [])
        self.assertEqual(self.fake.urls, [])
        self.assertEqual(len(self.tmdb.find(MediaKind.SERIES, "ruptura")), 3)
        self.assertIn("/search/tv?", self.fake.urls[0])
        self.tmdb.similar(MediaKind.MOVIE, 7)
        self.assertIn("/movie/7/recommendations?", self.fake.urls[-1])

    def test_series_and_season(self) -> None:
        series = self.tmdb.series(95396)
        self.assertEqual((series.info.title, series.info.english), ("Ruptura", "Severance"))
        self.assertEqual([season.number for season in series.seasons], [1, 2])  # sem os especiais
        episodes = self.tmdb.season(95396, 2)
        self.assertEqual([(e.number, e.name, e.runtime) for e in episodes], [(1, "Um", 55), (2, "Dois", 50)])

    def test_without_key_lists_nothing(self) -> None:
        tmdb = Tmdb(TmdbConfig(), self.root / "cache", self.fake, lambda: self.now)
        self.assertEqual(tmdb.discover(Chart.TRENDING, MediaKind.MOVIE, 1), [])
        self.assertEqual(self.fake.urls, [])

    def test_owned_and_have(self) -> None:
        movies, series = self.root / "Filmes", self.root / "Séries"
        for path in [
            movies / "Only Here (2020)" / "Only Here (2020).mkv",
            series / "Severance" / "Temporada 2" / "Severance - S02E01.mkv",
            series / "Severance" / "Temporada 2" / "Severance - S02E03.mkv",
            series / "Severance US" / "Temporada 1" / "Severance US - S01E09.mkv",
            series / "Other" / "Temporada 1" / "Other - S01E01.mkv",
        ]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")
        folders = LibraryConfig(movies=movies, series=series)
        library = LibraryService(folders, WatchLog(self.root / "watch.jsonl"), self.tmdb)
        items = self.tmdb.discover(Chart.POPULAR, MediaKind.SERIES, 1)
        # a série conta pelo título em inglês; "Only Here" é filme, não série
        self.assertEqual(
            [pick.owned for pick in library.picks(MediaKind.SERIES, items)], [True, False, False]
        )
        self.assertEqual([pick.owned for pick in library.picks(MediaKind.MOVIE, items)], [False, True, False])
        view = library.series_view(95396)
        have = sorted((h.season, h.episodes) for h in view.have)
        self.assertEqual(have, [(1, [9]), (2, [1, 3])])
