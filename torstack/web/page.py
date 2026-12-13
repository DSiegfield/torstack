"""Uma página aberta no browser: o estado dela vive todo aqui, no servidor."""

from __future__ import annotations

import threading
from collections import OrderedDict

from torstack.app import App
from torstack.web.live import Live, Region
from torstack.web.panels.context import Context
from torstack.web.panels.discover import DiscoverPanel
from torstack.web.panels.downloads import DownloadsPanel
from torstack.web.panels.info import InfoPanel
from torstack.web.panels.library import LibraryPanel
from torstack.web.panels.play import PlayPanel
from torstack.web.panels.search import SearchPanel
from torstack.web.panels.series import SeriesPanel
from torstack.web.panels.status import StatusPanel
from torstack.web.panels.subtitles import SubtitlesPanel
from torstack.web.render import render

PAGES_MAX = 20


class Page:
    def __init__(self, app: App) -> None:
        self.live = Live()
        context = Context(app, self.live)
        self.status = StatusPanel(context)
        self.downloads = DownloadsPanel(context)
        self.search = SearchPanel(context)
        self.series = SeriesPanel(context)
        self.library = LibraryPanel(context)
        self.discover = DiscoverPanel(context)
        self.play = PlayPanel(context)
        self.subtitles = SubtitlesPanel(context)
        self.info = InfoPanel(context, self.library)
        self._panels: dict[Region, object] = {
            Region.PILLS: self.status,
            Region.DOWNLOADS: self.downloads,
            Region.SEARCH: self.search,
            Region.SERIES: self.series,
            Region.LIBRARY: self.library,
            Region.DISCOVER: self.discover,
            Region.PLAY: self.play,
            Region.SUBTITLES: self.subtitles,
            Region.INFO: self.info,
        }
        context.draw = self.draw

    def draw(self, region: Region) -> str:
        return render(region.value, panel=self._panels[region])


class Pages:
    """As páginas abertas, pelo id que cada uma traz. Um id desconhecido (a app reiniciou) começa de novo."""

    def __init__(self, app: App) -> None:
        self._app = app
        self._pages: OrderedDict[str, Page] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, page_id: str) -> Page:
        with self._lock:
            page = self._pages.pop(page_id, None) or Page(self._app)
            self._pages[page_id] = page
            while len(self._pages) > PAGES_MAX:
                self._pages.popitem(last=False)
            return page
