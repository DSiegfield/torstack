"""Testes: a pesquisa por temporada."""

from __future__ import annotations

import unittest
from unittest import mock

from torstack.config import Config, LibraryConfig, QbitConfig, SubtitlesConfig
from torstack.names import GB, Resolution, same_show
from torstack.search import seasons
from torstack.search.models import IndexerFailure, SearchReply, SearchResult
from torstack.search.seasons import ReleaseScope, SeriesRelease, search_season, series_queries, series_release


def _hit(title: str, seeders: int, infohash: str) -> SearchResult:
    return SearchResult(
        title=title,
        tracker="tpb",
        category="TV",
        size=GB,
        seeders=seeders,
        peers=0,
        published="",
        link=f"magnet:?xt=urn:btih:{infohash}",
        details="",
        infohash=infohash,
        resolution=Resolution.UNKNOWN,
        tags=(),
    )


class SeasonSearch(unittest.TestCase):
    def test_release_scope(self) -> None:
        cases = [
            ("Severance.S02E05.1080p.WEB.h264", ReleaseScope.EPISODE, 5, 5),
            ("Severance S02E01-E03 720p", ReleaseScope.EPISODE, 1, 3),
            ("Severance S02E01-03 720p", ReleaseScope.EPISODE, 1, 3),
            ("Severance S02E05 - 720p", ReleaseScope.EPISODE, 5, 5),
            ("Severance.S02.COMPLETE.1080p", ReleaseScope.SEASON, 0, 0),
            ("Severance Season 2 Complete 2160p", ReleaseScope.SEASON, 0, 0),
            ("Severance S01-S02 1080p", ReleaseScope.SEASONS, 0, 0),
            ("Severance Seasons 1-3 WEB", ReleaseScope.SEASONS, 0, 0),
            ("Severance The Complete Series 1080p", ReleaseScope.SEASONS, 0, 0),
        ]
        for title, scope, first, last in cases:
            with self.subTest(title=title):
                self.assertEqual(series_release(title, "Severance", 2), SeriesRelease(scope, first, last))

    def test_other_seasons_and_shows_are_out(self) -> None:
        for title in [
            "Severance.S01E05.1080p",
            "Severance.S01.1080p",
            "Severance S03-S04 1080p",
            "Seven Seas S02E05 1080p",
            "Severance Behind the Scenes S02E05",
        ]:
            with self.subTest(title=title):
                self.assertIsNone(series_release(title, "Severance", 2))

    def test_same_show(self) -> None:
        self.assertTrue(same_show("The Office", "The Office US"))
        self.assertTrue(same_show("Grey's Anatomy", "Greys Anatomy"))
        self.assertFalse(same_show("The Office", "The Office Party"))
        self.assertFalse(same_show("", "US"))

    def test_queries(self) -> None:
        self.assertEqual(series_queries("Grey's Anatomy", 2, None), ["Greys Anatomy S02", "Greys Anatomy"])
        self.assertEqual(
            series_queries("Agents of S.H.I.E.L.D.", 1, 5),
            ["Agents of SHIELD S01E05", "Agents of SHIELD S01"],
        )

    def test_search_keeps_the_season_and_dedupes(self) -> None:
        replies = {
            "Severance S02E05": SearchReply(
                [_hit("Severance.S02E05.1080p", 50, "a"), _hit("Severance.S02E06.1080p", 90, "b")],
                [IndexerFailure("eztv", "timeout")],
            ),
            "Severance S02": SearchReply(
                [
                    _hit("Severance.S02E05.1080p", 70, "a"),
                    _hit("Severance.S02.1080p", 30, "c"),
                    _hit("Severance.S01.1080p", 99, "d"),
                ],
                [IndexerFailure("eztv", "timeout")],
            ),
        }
        config = Config(qbit=QbitConfig(), subtitles=SubtitlesConfig(), library=LibraryConfig())
        with mock.patch.object(seasons, "search_indexer", side_effect=lambda _c, q, _cat, _i: replies[q]):
            reply = search_season(config, "Severance", 2, 5, "all")
        self.assertEqual(
            [(hit.result.infohash, hit.result.seeders) for hit in reply.hits], [("a", 70), ("c", 30)]
        )
        self.assertEqual([hit.scope for hit in reply.hits], [ReleaseScope.EPISODE, ReleaseScope.SEASON])
        self.assertEqual([failure.name for failure in reply.failures], ["eztv"])
