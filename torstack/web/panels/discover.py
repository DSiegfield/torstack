"""Descobrir: as listas do TMDB e os parecidos com um título."""

from __future__ import annotations

from dataclasses import replace
from http import HTTPStatus

from torstack.config import CONFIG_PATH
from torstack.library.media import Chart, MediaInfo, Pick
from torstack.names import MediaKind
from torstack.net import AppError
from torstack.web.live import Region
from torstack.web.panels.context import Context

KINDS = {MediaKind.MOVIE: "Filmes", MediaKind.SERIES: "Séries"}
CHARTS = {
    Chart.TRENDING: "Em alta",
    Chart.POPULAR: "Populares",
    Chart.TOP_RATED: "Mais bem avaliados",
}
CURRENT = {MediaKind.MOVIE: "Nos cinemas", MediaKind.SERIES: "Com episódios a sair"}


class DiscoverPanel:
    kinds = KINDS
    charts = Chart
    config_path = CONFIG_PATH

    def __init__(self, context: Context) -> None:
        self._context = context
        self.items: list[Pick] = []
        self.page = 0  # 0 = ainda não se abriu
        self.more = False
        self.loading = False
        self.error = ""
        self.similar_to: MediaInfo | None = None
        self._run = 0

    @property
    def tmdb(self) -> bool:
        return self._context.tmdb

    @property
    def kind(self) -> MediaKind:
        return self._context.prefs.discover_kind

    @property
    def chart(self) -> Chart:
        return self._context.prefs.discover_chart

    def chart_name(self, chart: Chart) -> str:
        return CHARTS.get(chart) or CURRENT[self.kind]

    # ---------- ações ----------

    def open(self) -> None:
        if self.tmdb and self.page == 0:
            self.load(1)

    def choose(self, *, kind: MediaKind | None = None, chart: Chart | None = None) -> None:
        if not self.tmdb:
            return
        prefs = self._context.prefs
        self._context.save(
            replace(
                prefs,
                discover_kind=kind or prefs.discover_kind,
                discover_chart=chart or prefs.discover_chart,
            )
        )
        self.load(1)

    def load_more(self) -> None:
        self.load(self.page + 1)

    def load(self, page: int) -> None:
        run = self._begin(page, None, keep=page > 1)
        library = self._context.app.library
        try:
            picks = library.picks(self.kind, library.tmdb.discover(self.chart, self.kind, page))
        except AppError as error:
            self._fail(run, error)
            return
        if run != self._run:
            return
        known = {pick.info.tmdb_id for pick in self.items}
        self.items = [*self.items, *(pick for pick in picks if pick.info.tmdb_id not in known)]
        self.more = bool(picks)
        self._end()

    def load_similar(self, info: MediaInfo) -> None:
        run = self._begin(self.page, info, keep=False)
        library = self._context.app.library
        try:
            picks = library.picks(info.kind, library.tmdb.similar(info.kind, info.tmdb_id))
        except AppError as error:
            self._fail(run, error)
            return
        if run == self._run:
            self.items = picks
            self._end()

    def pick(self, tmdb_id: int) -> Pick:
        for pick in self.items:
            if pick.info.tmdb_id == tmdb_id:
                return pick
        raise AppError(HTTPStatus.GONE, "essa lista já mudou")

    def _begin(self, page: int, similar_to: MediaInfo | None, *, keep: bool) -> int:
        self._run += 1
        self.page, self.similar_to = page, similar_to
        self.loading, self.error, self.more = True, "", False
        if not keep:
            self.items = []
        self._context.changed(Region.DISCOVER)
        return self._run

    def _fail(self, run: int, error: AppError) -> None:
        if run == self._run:
            self.error = error.message
            self._end()

    def _end(self) -> None:
        self.loading = False
        self._context.changed(Region.DISCOVER)
