"""Testes: a saúde dos serviços."""

from __future__ import annotations

import socket
import sqlite3
import tempfile
import threading
import unittest
from dataclasses import replace
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from torstack import status
from torstack.config import Config, QbitConfig
from torstack.downloads.qbittorrent import Qbit, Torrent
from torstack.health import (
    DAY,
    HOUR,
    KEEP,
    MINUTE,
    Check,
    Connection,
    Download,
    HealthLog,
    Light,
    Pill,
    Transfer,
    answers,
    disk_pill,
    indexer_health,
    measure_disk,
    qbit_pill,
)
from torstack.names import GB
from torstack.net import AppError
from torstack.search import service as search_service
from torstack.search.models import Category, IndexerFailure, SearchReply
from torstack.search.seasons import SeriesReply
from torstack.search.service import SearchService
from torstack.status import StatusService

NOW = 1_800_000_000.0


def bad(at: float) -> Check:
    return Check(at=at, seconds=60, error="timeout")


def good(at: float, seconds: float = 4) -> Check:
    return Check(at=at, seconds=seconds)


class Pauses(unittest.TestCase):
    def test_new_indexer_is_free(self) -> None:
        health = indexer_health("yts", [], NOW)
        self.assertEqual((health.paused_until, health.tries, health.last_ok), (0, 0, 0))

    def test_first_failure_does_not_pause(self) -> None:
        health = indexer_health("eztv", [bad(NOW - 1)], NOW)
        self.assertEqual(health.paused_until, 0)
        self.assertEqual(health.failing_since, NOW - 1)

    def test_pauses_grow_up_to_a_day(self) -> None:
        checks = [bad(NOW)]
        pauses = []
        for _ in range(9):
            at = max(indexer_health("eztv", checks, checks[-1].at).paused_until, checks[-1].at) + 1
            checks.append(bad(at))
            pauses.append(indexer_health("eztv", checks, at).paused_until - at)
        expected = [5 * MINUTE, 15 * MINUTE, HOUR, 3 * HOUR, 6 * HOUR, 12 * HOUR, DAY, DAY, DAY]
        self.assertEqual(pauses, expected)

    def test_failing_while_paused_does_not_extend(self) -> None:
        checks = [bad(NOW), bad(NOW + 1)]
        until = indexer_health("eztv", checks, NOW + 2).paused_until
        again = indexer_health("eztv", [*checks, bad(NOW + 3), bad(NOW + 4)], NOW + 5)
        self.assertEqual(again.paused_until, until)

    def test_success_ends_the_pause_and_goes_down_one_step(self) -> None:
        checks = [bad(NOW), bad(NOW + 1), bad(NOW + HOUR), good(NOW + HOUR + 5)]
        health = indexer_health("eztv", checks, NOW + HOUR + 6)
        self.assertEqual((health.paused_until, health.failing_since, health.error), (0, 0, ""))
        self.assertEqual(health.last_ok, NOW + HOUR + 5)
        later = NOW + 2 * HOUR
        self.assertEqual(
            indexer_health("eztv", [*checks, bad(later)], later).paused_until, later + 15 * MINUTE
        )

    def test_last_day_only(self) -> None:
        checks = [bad(NOW - 2 * DAY), good(NOW - 30, 4), good(NOW - 20, 8), good(NOW - 10, 60)]
        health = indexer_health("yts", checks, NOW)
        self.assertEqual((health.tries, health.successes, health.typical_seconds), (3, 3, 8))


class Log(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "app" / "health.db"

    def test_survives_a_restart(self) -> None:
        log = HealthLog(self.path)
        log.add("eztv", bad(NOW))
        log.add("eztv", bad(NOW + 1))
        log.add("yts", good(NOW))
        eztv, yts, new = HealthLog(self.path).health(["eztv", "yts", "novo"], NOW + 2)
        self.assertGreater(eztv.paused_until, NOW)
        self.assertEqual((yts.successes, new.tries), (1, 0))

    def test_old_checks_are_dropped(self) -> None:
        log = HealthLog(self.path)
        log.add("yts", good(NOW - KEEP - 1))
        log.add("yts", good(NOW))
        base = sqlite3.connect(self.path)
        self.addCleanup(base.close)
        self.assertEqual(base.execute("SELECT count(*) FROM checks").fetchone(), (1,))


class Pills(unittest.TestCase):
    def test_connection(self) -> None:
        lights = [qbit_pill("qBittorrent", Transfer(state, 10)).light for state in Connection]
        self.assertEqual(lights, [Light.UP, Light.WARN, Light.DOWN])

    def test_disk(self) -> None:
        self.assertEqual(disk_pill(100 * GB, 20 * GB).light, Light.UP)
        self.assertEqual(disk_pill(22 * GB, 20 * GB).light, Light.WARN)
        full = disk_pill(20 * GB, 32 * GB)
        self.assertEqual((full.light, full.note), (Light.DOWN, "não cabe: faltam 12 GB"))

    def test_folder_that_does_not_exist_yet(self) -> None:
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch("torstack.health.shutil.disk_usage", return_value=mock.Mock(free=10 * GB)),
        ):
            target = Path(folder) / "por" / "criar"
            pill = measure_disk(target, [Download(target, 11 * GB)])
        self.assertEqual(pill.light, Light.DOWN)


class Answers(unittest.TestCase):
    def test_http_server(self) -> None:
        server = HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        self.addCleanup(server.server_close)
        with mock.patch.object(BaseHTTPRequestHandler, "log_message"):
            threading.Thread(target=server.handle_request, daemon=True).start()
            self.assertTrue(answers(f"http://127.0.0.1:{server.server_port}"))

    def test_open_port_that_hangs_up(self) -> None:
        # o Docker aceita a ligação e fecha-a enquanto o programa do container não arranca
        with socket.create_server(("127.0.0.1", 0)) as listener:

            def hang_up() -> None:
                listener.accept()[0].close()

            threading.Thread(target=hang_up, daemon=True).start()
            self.assertFalse(answers(f"http://127.0.0.1:{listener.getsockname()[1]}"))

    def test_closed_port(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as listener:
            port = listener.getsockname()[1]
        self.assertFalse(answers(f"http://127.0.0.1:{port}"))


class Blame(unittest.TestCase):
    """Só as falhas da própria fonte contam para a pausa."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root / "Indexers").mkdir()
        (root / "Indexers" / "eztv.json").write_text("[]", encoding="utf-8")
        self.history = root / "health.db"
        self.service = SearchService(replace(Config.load(), jackett_dir=root), HealthLog(self.history))

    def tries(self, failure: IndexerFailure | None, *, up: bool = True) -> int:
        reply = SearchReply(results=[], failures=[failure] if failure else [])
        with (
            mock.patch.object(search_service, "search_indexer", return_value=reply),
            mock.patch.object(search_service, "answers", return_value=up),
        ):
            self.service.search("sintel", Category.ALL, "eztv")
        return self.service.indexers()[0].tries

    def test_indexer_failure_counts(self) -> None:
        self.assertEqual(self.tries(IndexerFailure("EZTV", "timeout")), 1)

    def test_jackett_or_byparr_down_does_not_count(self) -> None:
        self.assertEqual(self.tries(IndexerFailure("EZTV", "timeout"), up=False), 0)

    def test_refused_api_key_does_not_count(self) -> None:
        self.assertEqual(self.tries(IndexerFailure("EZTV", "401", indexer_fault=False)), 0)

    def test_success_counts(self) -> None:
        self.assertEqual(self.tries(None), 1)

    def test_series_with_one_good_query_is_a_success(self) -> None:
        reply = SeriesReply(hits=[], failures=[IndexerFailure("EZTV", "timeout")], answered=True)
        with mock.patch.object(search_service, "search_season", return_value=reply):
            self.service.search_season("Severance", 1, None, "eztv")
        self.assertEqual(self.service.indexers()[0].successes, 1)

    def test_broken_history_does_not_stop_the_search(self) -> None:
        self.history.write_text("isto não é uma base de dados, " * 50, encoding="utf-8")
        with mock.patch("builtins.print"):
            self.assertEqual(self.tries(None), 0)


class Status(unittest.TestCase):
    def pills(self, transfer: Transfer | AppError) -> list[Pill]:
        service = StatusService(Config.load(), Qbit(QbitConfig()))
        torrents = [
            Torrent.from_json({"state": "downloading", "amount_left": 30 * GB, "save_path": "."}),
            Torrent.from_json({"state": "stoppedDL", "amount_left": 500 * GB, "save_path": "."}),
        ]
        with (
            mock.patch.object(status, "answers", return_value=True),
            mock.patch.object(service.qbit, "transfer", side_effect=[transfer]),
            mock.patch.object(service.qbit, "torrents", return_value=torrents),
            mock.patch.object(service.qbit, "default_save_path", return_value=Path(".")),
            mock.patch("torstack.health.shutil.disk_usage", return_value=mock.Mock(free=100 * GB)),
        ):
            return service.qbit_pills()

    def test_stopped_torrents_take_no_space(self) -> None:
        qbit, disk = self.pills(Transfer(Connection.CONNECTED, 300))
        self.assertEqual((qbit.light, disk.light), (Light.UP, Light.UP))
        self.assertIn("30 GB", disk.detail)

    def test_wrong_password_is_explained(self) -> None:
        (pill,) = self.pills(AppError(HTTPStatus.BAD_GATEWAY, "password errada"))
        self.assertEqual((pill.light, pill.detail), (Light.DOWN, "password errada"))
