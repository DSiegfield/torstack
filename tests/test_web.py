"""Testes: quem pode falar com a app, as rotas, o stream e os templates com nomes maliciosos."""

from __future__ import annotations

import asyncio
import json
import re
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from tests.test_search_session import result
from torstack import app as app_module
from torstack.app import App
from torstack.config import Config, LibraryConfig, QbitConfig, SubtitlesConfig
from torstack.library.scan import LibraryVideo
from torstack.library.shelf import next_episode
from torstack.search.models import Category
from torstack.search.session import SearchSession
from torstack.web.live import Region
from torstack.web.page import Page, Pages
from torstack.web.render import render
from torstack.web.server import create_app
from torstack.web.text import short_id

EVIL = "Sintel.2010.1080p.<img src=x onerror=\"document.title='PWNED'\">'); @get('/x') ${1} {{ 7*7 }}"
PAGE = "0" * 32
DATASTAR = {"Datastar-Request": "true"}


class Tags(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__()
        self.found: list[tuple[str, dict[str, str]]] = []
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.found.append((tag, {name: value or "" for name, value in attrs}))


class WebCase(unittest.TestCase):
    """A app sem serviços nenhuns à volta: nada responde nas portas."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        episodes = root / "Séries" / "Dark" / "Temporada 1"
        episodes.mkdir(parents=True)
        for number in (1, 2, 3):
            (episodes / f"Dark - S01E0{number}.mkv").write_bytes(b"x")
        paths = {"WATCH_LOG": "watch.jsonl", "HEALTH_LOG": "health.db", "PREFS": "prefs.json"}
        for name, file in paths.items():
            patcher = patch.object(app_module, name, root / file)
            patcher.start()
            self.addCleanup(patcher.stop)
        nowhere = "http://127.0.0.1:9"
        config = Config(
            QbitConfig(url=nowhere),
            SubtitlesConfig(),
            LibraryConfig(movies=root / "Filmes", series=root / "Séries"),
            jackett_url=nowhere,
            jackett_dir=root / "Jackett",
        )
        self.app = App(config)
        web = create_app(self.app)
        self.pages: Pages = web.state.pages
        self.client = TestClient(web, base_url="http://127.0.0.1:8099")

    @property
    def page(self) -> Page:
        return self.pages.get(PAGE)

    def post(self, path: str, **signals: object) -> tuple[int, str]:
        response = self.client.post(path, json={"page": PAGE, **signals}, headers=DATASTAR)
        return response.status_code, response.text


class Access(WebCase):
    def test_only_this_page_gets_in(self) -> None:
        body = {"page": PAGE}
        cases: list[tuple[str, dict[str, str], int]] = [
            ("a página", DATASTAR, 204),
            ("a própria origem", DATASTAR | {"Origin": "http://localhost:8099"}, 204),
            ("outro site", DATASTAR | {"Origin": "http://mau.example"}, 403),
            ("origem opaca", DATASTAR | {"Origin": "null"}, 403),
            ("DNS rebinding", DATASTAR | {"Host": "mau.example:8099"}, 403),
            ("formulário de outro site", {}, 403),
        ]
        for name, headers, status in cases:
            with self.subTest(name):
                reply = self.client.post("/search/category", json=body, headers=headers)
                self.assertEqual(reply.status_code, status)
        self.assertEqual(self.client.get("/", headers={"Host": "mau.example"}).status_code, 403)

    def test_big_body_is_refused(self) -> None:
        self.assertEqual(self.post("/search/category", q="x" * 20000)[0], 413)

    def test_page_policy(self) -> None:
        first, second = self.client.get("/"), self.client.get("/")
        policy = first.headers["content-security-policy"]
        self.assertNotEqual(policy, second.headers["content-security-policy"])
        self.assertNotIn("unsafe-eval", policy)
        match = re.search(r"script-src ([^;]*)", policy)
        assert match
        self.assertNotIn("unsafe-inline", match[1])
        self.assertNotRegex(first.text, r"(src|href)=\"https?://")  # nada de CDN
        self.assertEqual(first.headers["x-content-type-options"], "nosniff")
        for path in ("/docs", "/redoc", "/openapi.json"):
            self.assertEqual(self.client.get(path).status_code, 404)


class Routes(WebCase):
    def test_button_errors_become_a_toast(self) -> None:
        cases = {
            "/library/title/naoexiste": "toast",
            "/search/1/0/add": "toast",
            "/library/video/x/watched/talvez": "pedido inválido",
            "/torrents/abc/act/explodir": "pedido inválido",
        }
        for path, text in cases.items():
            with self.subTest(path):
                status, body = self.post(path)
                self.assertEqual(status, 200)
                self.assertIn("datastar-patch-elements", body)
                self.assertIn(text, body)

    def test_page_id_must_look_like_one(self) -> None:
        reply = self.client.post("/search", json={"page": "../x"}, headers=DATASTAR)
        self.assertIn("pedido inválido", reply.text)
        self.assertEqual(self.client.get("/events").status_code, 400)
        self.assertEqual(self.client.get("/events", params={"datastar": '{"page": "x"}'}).status_code, 400)

    def test_filters_are_remembered(self) -> None:
        status, _ = self.post("/filters", res="FULL_HD", tags={"HDR": True}, hideCam=False, showDead=True)
        self.assertEqual(status, 204)
        html = self.client.get("/").text
        (signals,) = [a["data-signals"] for _t, a in Tags(html).found if "data-signals" in a]
        sent = json.loads(signals)
        self.assertEqual((sent["res"], sent["tags"]["HDR"], sent["hideCam"]), ("FULL_HD", True, False))

    def test_marking_watched_moves_the_next_episode(self) -> None:
        self.assertEqual(self.post("/view/library")[0], 204)
        (series,) = self.app.library.contents().series
        first: LibraryVideo = series.seasons[0].episodes[0]
        self.assertEqual(self.post(f"/library/video/{short_id(first.path)}/watched/true")[0], 204)
        (series,) = self.app.library.contents().series
        following = next_episode(series)
        assert following is not None
        self.assertEqual(following.label, "S01E02")
        self.assertIn("Dark", self.page.draw(Region.LIBRARY))


class Stream(WebCase):
    def test_sends_everything_then_only_changes(self) -> None:
        async def listen() -> tuple[set[str], str]:
            page = self.page
            events = page.live.stream(page.draw)
            first = ""
            for _ in Region:
                first += str(await asyncio.wait_for(anext(events), 20))
            page.downloads.keep_done_open(False)  # não muda o que se vê: não se envia
            page.search._context.toast("olá")
            following = str(await asyncio.wait_for(anext(events), 5))
            await events.aclose()  # type: ignore[attr-defined]
            return set(re.findall(r'id="([a-z]+-panel|pills)"', first)), following

        ids, following = asyncio.run(listen())
        self.assertEqual(len(ids), len(Region))
        self.assertIn("olá", following)
        self.assertEqual(self.page.live._connections, set())


class Templates(WebCase):
    def assert_harmless(self, html: str) -> None:
        self.assertIn("PWNED", html, "o nome tem de aparecer")
        for tag, attributes in Tags(html).found:
            self.assertFalse(any(name.startswith("on") for name in attributes), (tag, attributes))
            for name, value in attributes.items():
                if name.startswith("data-"):
                    self.assertNotIn("PWNED", value, "um nome de fora entrou numa expressão")

    def test_evil_name_in_search(self) -> None:
        search = self.page.search
        session = SearchSession(self.app.search, EVIL, Category.ALL, lambda: None)
        session.ready = True
        session.pool.merge(result(EVIL, score=50))
        session.pool.merge(result(EVIL + " HDCAM", seeders=0))
        search.session = session
        self.assert_harmless(self.page.draw(Region.SEARCH))

    def test_evil_name_in_toast_and_recent(self) -> None:
        self.assert_harmless(render("status/toast.html", number=1, message=EVIL, bad=False))
        self.page.search.start(EVIL, Category.ALL)
        self.assert_harmless(self.page.draw(Region.SEARCH))

    def test_oldest_page_is_forgotten(self) -> None:
        first = self.page
        for number in range(1, 21):
            self.pages.get(f"{number:032x}")
        self.assertIsNot(self.page, first)


if __name__ == "__main__":
    unittest.main()
