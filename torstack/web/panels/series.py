"""As séries: escolher uma, ver as temporadas e descarregar episódios.

Com o TMDB sabem-se as temporadas e os episódios; sem ele, saem dos próprios torrents.
"""

from __future__ import annotations

from http import HTTPStatus

from torstack.health import IndexerHealth
from torstack.library.media import MediaInfo, Pick, TmdbEpisode
from torstack.names import MediaKind, title_key
from torstack.net import AppError
from torstack.search.filters import Filters
from torstack.search.season_session import SeasonHit, SeasonSession
from torstack.search.seasons import ReleaseScope
from torstack.web.live import Region
from torstack.web.panels.context import Context
from torstack.web.panels.info import media_name
from torstack.web.panels.search import add_found, source_history
from torstack.web.panels.season_view import SCOPE, Chip, SeasonView, Show, chips, is_future, season_view

MATCHES_MAX = 8
OPTIONS_MAX = 15


class SeriesPanel:
    scopes = SCOPE
    options_max = OPTIONS_MAX

    def __init__(self, context: Context) -> None:
        self._context = context
        self.note = ""
        self.bad = False
        self.matches: list[Pick] = []
        self.show: Show | None = None
        self.season_number = 0
        self.episodes: list[TmdbEpisode] = []
        self.session: SeasonSession | None = None
        self.expanded: set[int] = set()
        self._run = 0  # o que ainda vier da série ou temporada anterior fica de fora

    # ---------- o que o template lê ----------

    @property
    def tmdb(self) -> bool:
        return self._context.tmdb

    @property
    def filters(self) -> Filters:
        return self._context.prefs.filters

    @staticmethod
    def media_name(info: MediaInfo) -> str:
        return media_name(info)

    @staticmethod
    def history(health: IndexerHealth) -> str:
        return source_history(health)

    @staticmethod
    def span(hit: SeasonHit) -> str:
        if hit.scope is not ReleaseScope.EPISODE:
            return SCOPE[hit.scope]
        return f"E{hit.first:02d}" if hit.first == hit.last else f"E{hit.first:02d}–E{hit.last:02d}"  # noqa: RUF001

    def chips(self) -> list[Chip]:
        return chips(self.show, self.season_number) if self.show else []

    def season(self) -> SeasonView:
        return season_view(self.show, self.season_number, self.episodes, self.session, self.filters)

    # ---------- escolher a série ----------

    def find(self, name: str, season: int | None = None, *, from_library: bool = False) -> None:
        name = name.strip()
        if not name:
            return
        if not self.tmdb:
            self.open_by_hand(name, season or 1)
            return
        self._run += 1
        run = self._run
        self.matches = []
        self._say("A procurar no TMDB…")
        library = self._context.app.library
        try:
            picks = library.picks(MediaKind.SERIES, library.tmdb.find(MediaKind.SERIES, name))
        except AppError as error:
            self._say(error.message, bad=True)
            return
        if run != self._run:
            return
        if not picks:
            self._say("O TMDB não conhece nenhuma série com esse nome.")
            return
        # só uma, ou vinda da biblioteca e a primeira é a mesma série: abre logo
        first = picks[0].info
        same = title_key(name) in {title_key(first.title), title_key(first.english)}
        if len(picks) == 1 or (from_library and same):
            self.open(first.tmdb_id, season)
            return
        self.matches, self.show = picks[:MATCHES_MAX], None
        self._say("Qual delas?")

    def open(self, tmdb_id: int, season: int | None = None) -> None:
        self._run += 1
        run = self._run
        self.matches = []
        self._say("A abrir…")
        try:
            view = self._context.app.library.series_view(tmdb_id)
        except AppError as error:
            self._say(error.message, bad=True)
            return
        if run != self._run:
            return
        have = {item.season: item.episodes for item in view.have}
        self.show = Show(view.info.english or view.info.title, view.info, view.seasons, have)
        self._context.signals(seriesQ=self.show.name)
        self.note = ""
        aired = [each for each in view.seasons if not is_future(each)]
        latest = (aired or view.seasons)[-1].number if view.seasons else 1
        self.open_season(season if season and self.show.season(season) else latest)

    def open_by_hand(self, name: str, season: int) -> None:
        self._run += 1
        self.matches, self.show, self.bad = [], Show(name), False
        self._context.signals(seriesQ=name)
        self.note = (
            "Sem o TMDB não sei os episódios nem as temporadas que existem: mostro o que os torrents trazem. "
            "(Chave em [tmdb] no app.toml.)"
        )
        self.open_season(season)

    def open_season(self, number: int) -> None:
        show = self.show
        if show is None:
            return
        if show.info is None:
            number = max(1, number)
            self._context.signals(seriesSeason=number)
        self._run += 1
        run = self._run
        self.season_number, self.episodes, self.session, self.expanded = number, [], None, set()
        self._changed()
        if show.info is not None:
            try:
                episodes = self._context.app.library.tmdb.season(show.info.tmdb_id, number)
            except AppError as error:
                self._context.toast(error.message, bad=True)
                episodes = []
            if run != self._run:
                return
            self.episodes = episodes
        meta = show.season(number)
        if meta is None or not is_future(meta):
            self.session = SeasonSession(self._context.app.search, show.name, number, self._changed)
            self.session.start()
        self._changed()

    # ---------- episódios ----------

    def _open_session(self, session_id: int) -> SeasonSession:
        # um clique num botão de uma temporada que entretanto mudou
        if self.session is None or self.session.id != session_id:
            raise AppError(HTTPStatus.GONE, "essa temporada já não está aberta")
        return self.session

    def search_episode(self, session_id: int, episode: int) -> None:
        self._open_session(session_id).start(episode)

    def try_paused(self, session_id: int, name: str) -> None:
        self._open_session(session_id).try_paused(name)

    def toggle_options(self, episode: int) -> None:
        self.expanded ^= {episode}
        self._changed()

    def add(self, session_id: int, number: int) -> None:
        found = self._open_session(session_id).pool.get(number)
        if found is None:
            raise AppError(HTTPStatus.NOT_FOUND, "esse resultado já não existe")
        add_found(self._context, found, Region.SERIES)

    def add_missing(self, session_id: int) -> None:
        """A versão com mais seeders de cada episódio em falta, com os filtros de cima."""
        self._open_session(session_id)
        for hit in self.season().missing:
            add_found(self._context, hit.found, Region.SERIES)

    def _say(self, note: str, *, bad: bool = False) -> None:
        self.note, self.bad = note, bad
        self._changed()

    def _changed(self) -> None:
        self._context.changed(Region.SERIES)
