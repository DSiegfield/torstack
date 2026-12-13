"""A app inteira num browser sem janela, com serviços simulados: carrega em cada botão e confirma o que faz.

Não toca na stack verdadeira nem abre programas. Não corre com o unittest (precisa do Playwright e do Edge):

    uv run --with playwright python -m tests.browser [pasta das capturas]
"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

import uvicorn
from playwright.sync_api import Dialog, Locator, Page, expect, sync_playwright

from tests.fakes import BYPARR, MEDIA, FakeStack

PORT = 18099


def serve(root: Path) -> FakeStack:
    """Arranca os serviços simulados e a app, a apontar para eles."""
    stack = FakeStack(root)
    stack.start()
    assert not any(name.startswith("torstack.") for name in sys.modules), "a app já foi importada"
    os.environ["TORSTACK_HOME"] = str(stack.write_home())
    # a ordem importa: os caminhos do config leem-se quando ele se importa, e os outros módulos
    # ficam com as funções do platform que encontrarem; trocadas depois, corriam-se programas a sério
    from torstack import platform

    stack.quiet(platform)
    from torstack import config
    from torstack.app import App
    from torstack.library import tmdb
    from torstack.search import service
    from torstack.subtitles import opensubtitles, subdl
    from torstack.web.server import create_app

    media = f"http://127.0.0.1:{MEDIA}"
    byparr = f"http://127.0.0.1:{BYPARR}"
    config.BYPARR_URL = byparr
    service.BYPARR_URL = byparr  # type: ignore[attr-defined]
    tmdb.TMDB_API, tmdb.TMDB_IMAGES = f"{media}/3", f"{media}/img"
    opensubtitles.OPENSUBTITLES_API, subdl.SUBDL_API = f"{media}/os", f"{media}/subdl"
    app = App(config.Config.load())
    app.start_workers()
    server = uvicorn.Server(uvicorn.Config(create_app(app, PORT), port=PORT, log_config=None))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    return stack


class Tour:
    """Uma volta pela página; cada passo confirma o que aparece."""

    def __init__(self, page: Page, stack: FakeStack, shots: Path | None) -> None:
        self.page = page
        self.stack = stack
        self.shots = shots
        self.number = 0
        self.errors: list[str] = []
        self.asked: list[str] = []
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.on("console", lambda m: self.errors.append(m.text) if m.type in ("error", "warning") else None)
        page.on("dialog", self._accept)

    def _accept(self, dialog: Dialog) -> None:
        self.asked.append(dialog.message)
        dialog.accept()

    def shot(self, name: str, wait: int = 700) -> None:
        if self.shots is None:
            return
        self.page.wait_for_timeout(wait)
        self.number += 1
        self.page.screenshot(path=self.shots / f"{self.number:02d}-{name}.png", full_page=True)

    def button(self, inside: str, name: str) -> Locator:
        return self.page.locator(inside).get_by_role("button", name=name, exact=True)

    def toast(self, text: str) -> None:
        expect(self.page.locator("#toast")).to_contain_text(text)

    def close(self) -> None:
        self.page.locator("dialog[open]").last.get_by_role("button", name="Fechar").click()

    def run(self, *steps: Callable[[], None]) -> None:
        self.page.goto(f"http://127.0.0.1:{PORT}/")
        for step in steps:
            step()
            print(f"ok  {step.__name__}: {(step.__doc__ or '').strip()}", flush=True)
        assert not self.errors, self.errors
        assert self.page.title() == "Torstack", "um nome de torrent mexeu na página"

    # ---------- pesquisa e downloads ----------

    def search(self) -> None:
        """as fontes chegam uma a uma; filtros, ordem, info e adicionar"""
        page = self.page
        expect(page.locator("#downloads-panel .card")).to_have_count(5)
        expect(page.locator("#pills .pill")).to_have_count(5)
        self.shot("downloads", 1500)
        page.locator("[data-bind=q]").fill("sintel")
        page.keyboard.press("Enter")
        self.shot("search-partial", 1200)
        rows = page.locator("#results tbody tr")
        expect(rows).to_have_count(5, timeout=10_000)
        expect(page.locator(".card.best")).to_contain_text("1080p BluRay x265 YTS")
        self.shot("search-done", 2500)
        page.locator("#hidden-results summary").click()
        self.button("#search-panel", "HDR").click()
        expect(rows).to_have_count(1)
        expect(self.button("#search-panel", "HDR")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#hidden-results")).to_have_attribute("open", "")
        self.shot("search-filtered")
        self.button("#search-panel", "HDR").click()
        page.get_by_label("mostrar 0 seeders").first.check()
        expect(rows).to_have_count(6)
        page.get_by_label("mostrar 0 seeders").first.uncheck()
        page.get_by_label("Resolução").first.select_option("720p")
        expect(rows).to_have_count(1)
        page.get_by_label("Resolução").first.select_option("Todas as resoluções")
        expect(rows).to_have_count(5)

    def info(self) -> None:
        """o Info de um resultado"""
        self.button("#results", "Info").first.click()
        expect(self.page.locator("#info-panel .poster img")).to_be_visible()
        self.shot("info")
        self.close()

    def sort_and_add(self) -> None:
        """ordenar por nome (e ao contrário), descarregar, e repetir uma pesquisa recente"""
        page = self.page
        page.locator("[data-bind=cat]").select_option("Tudo")
        page.locator(".recent").get_by_role("button", name="sintel", exact=True).click()
        expect(page.locator("#results tbody tr")).to_have_count(5, timeout=10_000)
        first = page.locator("#results tbody tr .title").first
        page.locator("#results th", has_text="Tamanho").click()
        expect(first).to_contain_text("COMPLETE.UHD")
        page.locator("#results th", has_text="Tamanho").click()
        expect(first).to_contain_text("720p")
        self.button("#results", "Download").first.click()
        self.toast("Adicionado, a verificar os ficheiros: Sintel (2010) 720p")
        expect(self.button("#results", "Adicionado")).to_be_disabled()
        page.locator(".recent").get_by_role("button", name="sintel", exact=True).click()
        expect(self.button("#results", "Adicionado")).to_have_count(0)
        expect(page.locator("#results tbody tr")).to_have_count(5, timeout=10_000)

    def torrent_buttons(self) -> None:
        """parar, retomar, abrir pasta, e confirmar antes de confiar num bloqueado"""
        page = self.page
        card = page.locator("#downloads-panel .card", has_text="Cosmos")
        card.get_by_role("button", name="Parar").click()
        expect(card).to_contain_text("parado")
        card.get_by_role("button", name="Retomar").click()
        expect(card).not_to_contain_text("parado")
        card.get_by_role("button", name="Abrir pasta").click()
        self.toast("A abrir ")
        page.locator(".card.blocked").get_by_role("button", name="Descarregar sem eles").click()
        expect(page.locator(".card.blocked")).to_have_count(0)
        page.locator("#done summary").click()
        page.wait_for_timeout(2500)  # a lista volta a desenhar-se e não a reabre
        expect(page.locator("#done")).not_to_have_attribute("open", "")
        page.locator("#done summary").click()

    def torrent_dialogs(self) -> None:
        """as legendas e o "Ver" de um torrent com vários vídeos"""
        self.button("#done", "Legendas").first.click()
        expect(self.page.locator("#subs-online tbody tr").first).to_be_visible()
        self.shot("subs-torrent", 1500)
        self.close()
        self.button("#done", "Ver").nth(1).click()
        expect(self.page.locator("#play-panel .videos button").first).to_be_visible()
        self.shot("play-choose")
        self.page.locator("#play-panel .videos button:enabled").first.click()
        self.toast("A abrir no mpv")
        expect(self.page.locator("dialog[open]")).to_have_count(0)

    # ---------- biblioteca ----------

    def library(self) -> None:
        """os atalhos, o filtro, a ordem e os chips"""
        page = self.page
        page.keyboard.press("2")
        tiles = page.locator("#library-panel .tile")
        expect(tiles.first).to_be_visible()
        expect(page.locator("#library-panel .tile img").first).to_be_visible()
        assert page.url.endswith("#biblioteca")
        self.shot("library", 1500)
        count = tiles.count()
        page.keyboard.press("/")
        page.keyboard.type("severance")
        expect(tiles).to_have_count(1)
        page.keyboard.press("Escape")
        expect(tiles).to_have_count(count)
        self.button(".lib-tools", "Sem legendas").click()
        expect(page.locator("#library-panel .note").first).to_contain_text("a mostrar")
        self.button(".lib-tools", "Sem legendas").click()
        expect(tiles).to_have_count(count)

    def series_dialog(self) -> None:
        """os episódios: marcar visto, ver, e as temporadas ficam abertas"""
        page = self.page
        page.locator("#library-panel .tile", has_text="Severance").click()
        expect(page.locator("#info-panel .poster img")).to_be_visible()
        self.shot("lib-series-dialog", 900)
        episode = page.locator("#info-panel .episode:visible", has_text="por ver").first
        name = episode.locator(".name").inner_text().splitlines()[0]
        same = page.locator("#info-panel .episode", has_text=name)
        same.get_by_role("button", name="Visto").click()
        expect(same.get_by_role("button", name="✓ visto")).to_be_visible()
        same.get_by_role("button", name="✓ visto").click()
        expect(same.get_by_role("button", name="Visto", exact=True)).to_be_visible()
        self.close()

    def movie_dialog(self) -> None:
        """um filme: as legendas dele, acertar ao áudio e usar uma da net"""
        page = self.page
        page.locator("#library-panel .tile", has_text="Sintel").click()
        expect(page.locator("#info-panel .poster img")).to_be_visible()
        self.shot("lib-movie-dialog", 900)
        self.button("#info-panel .pick-line", "Legendas").click()
        page.locator("#subs-have button").first.click()
        self.toast("Legenda acertada")
        expect(page.locator("#subs-online tbody tr").first).to_be_visible()
        self.shot("subs-library", 1500)
        self.button("#subs-online", "Usar").first.click()
        self.toast("Legenda guardada ao lado do vídeo")
        expect(self.button("#subs-online", "Guardada")).to_be_disabled()
        self.close()
        self.close()

    # ---------- séries e descobrir ----------

    def series(self) -> None:
        """escolher a série, as versões de um episódio, e descarregar os que faltam"""
        page = self.page
        page.keyboard.press("3")
        field = page.locator("[data-bind=seriesQ]")
        expect(field).to_be_focused()
        field.fill("severance")
        page.keyboard.press("Enter")
        expect(page.locator("#series-matches .card")).to_have_count(2)
        self.shot("series-matches", 900)
        self.button("#series-matches", "Escolher").first.click()
        expect(page.locator("#season-episodes .ep").first).to_be_visible()
        missing = page.get_by_role("button", name="Descarregar os que faltam")
        expect(missing).to_be_visible(timeout=10_000)
        self.shot("series-season", 3500)
        page.locator("#season-episodes button[aria-expanded]").first.click()
        expect(page.locator("#season-episodes .more tr").first).to_be_visible()
        self.shot("series-more")
        self.button("#season-episodes", "Procurar").first.click()
        missing.click()
        assert self.asked[-1].startswith("Descarregar "), self.asked
        expect(missing).to_have_count(0)
        page.locator(".seasons button", has_text="T3").click()
        expect(page.locator("#series-panel")).to_contain_text("Esta temporada")
        self.shot("series-future")

    def discover(self) -> None:
        """as listas, o diálogo de um título, parecidos e voltar"""
        page = self.page
        page.keyboard.press("Escape")
        page.locator("[data-tab='4']").click()
        tiles = page.locator("#discover-panel .tile")
        expect(tiles.first).to_be_visible()
        page.evaluate("document.activeElement.blur()")
        self.shot("discover", 1500)
        tiles.first.click()
        expect(page.locator("#info-panel .poster img")).to_be_visible()
        self.shot("pick")
        self.button("#info-panel", "Parecidos").click()
        expect(page.locator("#discover-panel .note")).to_contain_text("Parecidos com")
        self.shot("similar", 900)
        page.locator("#discover-panel .note button").click()
        expect(page.locator("#discover-panel .note")).to_have_text("")
        self.button("#discover-panel", "Séries").click()
        expect(self.button("#discover-panel", "Com episódios a sair")).to_be_visible()
        self.button("#discover-panel", "Filmes").click()
        expect(tiles.first).to_be_visible()
        tiles.first.click()
        self.button("#info-panel", "Procurar torrents").click()
        expect(page.locator("[data-bind=q]")).not_to_have_value("sintel")
        expect(page.locator("[data-bind=cat]")).to_have_value("MOVIES")

    def prefs(self) -> None:
        """recarregar a página: lembra-se das pesquisas, e a vista vem do endereço"""
        page = self.page
        page.goto(f"http://127.0.0.1:{PORT}/#biblioteca")
        page.reload()
        expect(page.locator("#library-panel .tile").first).to_be_visible()
        page.keyboard.press("1")
        expect(page.locator(".recent .chip")).to_have_count(2)
        self.button(".recent", "limpar").click()
        expect(page.locator(".recent")).to_have_count(0)


def main() -> None:
    shots = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as root, sync_playwright() as playwright:
        stack = serve(Path(root))
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        tour = Tour(browser.new_page(viewport={"width": 1100, "height": 900}), stack, shots)
        tour.run(
            tour.search,
            tour.info,
            tour.torrent_dialogs,
            tour.library,
            tour.series_dialog,
            tour.movie_dialog,
            tour.series,
            tour.discover,
            tour.sort_and_add,
            tour.torrent_buttons,
            tour.prefs,
        )
        browser.close()
    print("tudo certo", flush=True)
    os._exit(0)  # os serviços simulados são threads que não acabam


if __name__ == "__main__":
    main()
