"""Testes: a pesquisa aberta (juntar, filtrar, ordenar, repetir) e o que a página se lembra."""

from __future__ import annotations

import tempfile
import threading
import unittest
from collections.abc import Callable
from dataclasses import replace
from http import HTTPStatus
from pathlib import Path

from torstack.config import Config, LibraryConfig, QbitConfig, SubtitlesConfig
from torstack.health import HealthLog, IndexerHealth
from torstack.library.shelf import LibrarySort
from torstack.names import ReleaseTag, Resolution, release_tags, resolution_of
from torstack.net import AppError
from torstack.prefs import Prefs, PrefsStore, Recent
from torstack.search.filters import Filters
from torstack.search.models import Category, Rating, SearchReply, SearchResult
from torstack.search.pool import AddState, Pool, SourceState
from torstack.search.service import SearchService
from torstack.search.session import SearchSession, SortKey


def result(
    title: str, *, seeders: int = 10, size: int = 1, score: float = 0.0, tracker: str = "A", key: str = ""
) -> SearchResult:
    return SearchResult(
        title=title,
        tracker=tracker,
        category="",
        size=size,
        seeders=seeders,
        peers=0,
        published="",
        link=f"magnet:{key or title}",
        details="",
        infohash=key,
        resolution=resolution_of(title),
        tags=tuple(release_tags(title)),
        rating=Rating(score),
    )


class FakeSearch(SearchService):
    """Cada fonte responde com o que lhe deram, ou falha."""

    def __init__(self, folder: Path, answers: dict[str, list[SearchResult] | AppError]) -> None:
        super().__init__(
            Config(QbitConfig(), SubtitlesConfig(), LibraryConfig()), HealthLog(folder / "health.db")
        )
        self.answers = answers
        self.paused: set[str] = set()

    def indexers(self) -> list[IndexerHealth]:
        if not self.answers:
            raise AppError(HTTPStatus.BAD_GATEWAY, "o Jackett não responde")
        return [IndexerHealth(name, paused_until=9e9 if name in self.paused else 0) for name in self.answers]

    def search(self, query: str, category: Category, indexer: str) -> SearchReply:
        answer = self.answers[indexer]
        if isinstance(answer, AppError):
            raise answer
        return SearchReply(results=answer, failures=[])


class Sessions(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.changed = threading.Condition()

    def on_change(self) -> None:
        with self.changed:
            self.changed.notify_all()

    def wait(self, done: Callable[[], bool]) -> None:
        with self.changed:
            self.assertTrue(self.changed.wait_for(done, timeout=5))

    def open(self, service: SearchService) -> SearchSession:
        session = SearchSession(service, "sintel", Category.ALL, self.on_change)
        session.start()
        self.wait(lambda: bool(session.error) or session.count(SourceState.WAITING) == 0)
        return session

    def test_same_torrent_from_two_sources_is_one(self) -> None:
        service = FakeSearch(
            self.folder,
            {"a": [result("X", seeders=3, key="1")], "b": [result("X", seeders=9, tracker="B", key="1")]},
        )
        session = self.open(service)
        (found,) = session.pool.items
        self.assertEqual(found.result.seeders, 9)
        self.assertEqual(set(found.trackers), {"A", "B"})

    def test_a_failure_can_be_retried(self) -> None:
        service = FakeSearch(self.folder, {"a": AppError(HTTPStatus.BAD_GATEWAY, "caiu")})
        session = self.open(service)
        self.assertEqual(
            (session.sources["a"].state, session.sources["a"].error), (SourceState.FAILED, "caiu")
        )
        service.answers["a"] = [result("X")]
        session.retry("a")
        self.wait(lambda: session.count(SourceState.ANSWERED) == 1)
        self.assertEqual(len(session.pool.items), 1)

    def test_paused_source_waits_for_the_user(self) -> None:
        service = FakeSearch(self.folder, {"a": [result("X")]})
        service.paused = {"a"}
        session = self.open(service)
        self.assertEqual(session.count(SourceState.PAUSED), 1)
        self.assertEqual(session.pool.items, [])

    def test_no_jackett_is_an_error_not_a_crash(self) -> None:
        self.assertEqual(self.open(FakeSearch(self.folder, {})).error, "o Jackett não responde")

    def test_order_filters_and_best(self) -> None:
        rejected = replace(result("B 2160p", seeders=90), rating=Rating(99, rejections=("enorme",)))
        items = [
            result("c 1080p x265", seeders=5, size=3, score=80),
            rejected,
            result("a 720p", seeders=5, size=9, score=40),
            result("D HDCAM", seeders=50),
            result("E 1080p", seeders=0),
        ]
        session = self.open(FakeSearch(self.folder, {"a": items}))

        def titles() -> list[str]:
            return [found.result.title for found in session.results(Filters()).visible]

        # em empate de seeders, o maior primeiro
        self.assertEqual(titles(), ["B 2160p", "a 720p", "c 1080p x265"])
        session.sort_by(SortKey.SEEDERS)
        self.assertEqual(titles()[-1], "B 2160p")
        session.sort_by(SortKey.TITLE)
        self.assertEqual(titles(), ["a 720p", "B 2160p", "c 1080p x265"])
        session.sort_by(SortKey.SCORE)
        self.assertEqual(titles(), ["c 1080p x265", "a 720p", "B 2160p"])

        everything = session.results(Filters())
        self.assertEqual({found.result.title for found in everything.hidden}, {"D HDCAM", "E 1080p"})
        assert everything.best is not None
        self.assertEqual(everything.best.result.title, "c 1080p x265")  # a nota 99 foi rejeitada

        only = Filters(resolution=Resolution.FULL_HD, tags=frozenset({ReleaseTag.X265}), show_dead=True)
        self.assertEqual([f.result.title for f in session.results(only).visible], ["c 1080p x265"])
        self.assertEqual(only.reasons(items[4]), ["sem x265"])

    def test_added_mark_survives_a_better_copy(self) -> None:
        pool = Pool()
        pool.merge(result("X", seeders=1, key="1")).state = AddState.ADDED
        self.assertIs(pool.merge(result("X", seeders=8, key="1")).state, AddState.ADDED)
        self.assertIsNone(pool.get(1))
        self.assertIsNone(pool.get(-1))


class Preferences(unittest.TestCase):
    def test_kept_on_disk(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sub" / "prefs.json"
            prefs = Prefs(
                recent=(Recent("sintel", Category.MOVIES),),
                filters=Filters(Resolution.FULL_HD, frozenset({ReleaseTag.HDR}), hide_cam=False),
                library_sort=LibrarySort.NAME,
                done_open=False,
            )
            PrefsStore(path).save(prefs)
            self.assertEqual(PrefsStore(path).value, prefs)

    def test_strange_file_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "prefs.json"
            for text in ("", "[]", '{"recent": 3, "filters": [], "category": "X", "done_open": "sim"}'):
                path.write_text(text, encoding="utf-8")
                with self.subTest(text=text):
                    self.assertEqual(PrefsStore(path).value, Prefs())

    def test_recent_has_no_repeats(self) -> None:
        prefs = Prefs()
        for query in ("a", "b", "A", *map(str, range(20))):
            prefs = replace(prefs, recent=prefs.remember(query, Category.ALL))
        self.assertEqual(len(prefs.recent), 10)
        again = replace(prefs, recent=prefs.remember("15", Category.ALL))
        self.assertEqual(again.recent[0].query, "15")
        self.assertEqual(len({recent.query for recent in again.recent}), 10)


if __name__ == "__main__":
    unittest.main()
