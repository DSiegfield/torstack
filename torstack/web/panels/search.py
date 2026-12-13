"""A pesquisa: fontes, filtros, melhor escolha e tabela."""

from __future__ import annotations

from dataclasses import replace
from http import HTTPStatus

from torstack.health import IndexerHealth
from torstack.net import AppError
from torstack.prefs import Recent
from torstack.search.filters import FILTER_TAGS, Filters
from torstack.search.models import Category, SearchResult
from torstack.search.pool import AddState, Found, SourceState
from torstack.search.session import Results, SearchSession, SortKey
from torstack.web import text
from torstack.web.live import Region
from torstack.web.panels.context import Context

HIDDEN_MAX = 50
CATEGORIES = {
    Category.ALL: "Tudo",
    Category.MOVIES: "Filmes",
    Category.TV: "Séries",
    Category.ANIME: "Anime",
    Category.MUSIC: "Música",
    Category.BOOKS: "Livros",
    Category.SOFTWARE: "Software",
}


def source_history(health: IndexerHealth) -> str:
    """O passado de uma fonte, para quando se passa o rato por cima."""
    failing = bool(health.failing_since)
    last_ok = (
        f"última vez que respondeu: há {text.since(health.last_ok)}"
        if health.last_ok
        else "ainda não respondeu nenhuma vez"
    )
    return text.joined(
        f"a falhar há {text.since(health.failing_since)}: {health.error}" if failing else "",
        last_ok if failing else "",
        f"últimas 24 h: {health.successes} de {health.tries} pesquisas correram bem" if health.tries else "",
        f"costuma demorar {max(1, round(health.typical_seconds))} s" if health.typical_seconds else "",
    )


def add_found(context: Context, found: Found, region: Region) -> None:
    """Manda um resultado para o qBittorrent; o botão muda logo, e volta atrás se falhar."""
    if found.state is not AddState.NEW:
        return
    found.state = AddState.ADDING
    context.changed(region)
    try:
        context.app.downloads.add(found.result.link)
    except AppError:
        found.state = AddState.NEW
        raise
    else:
        found.state = AddState.ADDED
        context.toast(f"Adicionado, a verificar os ficheiros: {found.result.title}")
    finally:
        context.changed(region, Region.DOWNLOADS)


class SearchPanel:
    hidden_max = HIDDEN_MAX
    states = SourceState
    sort_keys = SortKey
    tags = FILTER_TAGS
    categories = CATEGORIES

    def __init__(self, context: Context) -> None:
        self._context = context
        self.session: SearchSession | None = None

    # ---------- o que o template lê ----------

    @property
    def tmdb(self) -> bool:
        return self._context.tmdb

    @property
    def recent(self) -> tuple[Recent, ...]:
        return self._context.prefs.recent

    @property
    def filters(self) -> Filters:
        return self._context.prefs.filters

    def results(self) -> Results:
        return self.session.results(self.filters) if self.session else Results([], [], None)

    def why_hidden(self, found: Found) -> str:
        return text.joined(*self.filters.reasons(found.result))

    @staticmethod
    def history(health: IndexerHealth) -> str:
        return source_history(health)

    def note(self, shown: int) -> str:
        session = self.session
        if session is None:
            return ""
        if session.error or not session.ready:
            return session.error or "A pesquisar…"
        waiting, paused = session.count(SourceState.WAITING), session.count(SourceState.PAUSED)
        paused_text = (
            "1 fonte em pausa por falhar" if paused == 1 else f"{paused} fontes em pausa por falharem"
        )
        return text.joined(
            f"{shown} resultados",
            f"faltam {waiting} de {len(session.sources)} fontes" if waiting else "",
            f"{paused_text} muito" if paused else "",
        )

    @staticmethod
    def rating_text(result: SearchResult) -> str:
        """De onde vem a nota, uma linha por razão."""
        lines = [f"{factor.label} {text.points(factor.points)}" for factor in result.rating.factors]
        if result.rating.rejections:
            lines.append(f"Não recomendado: {'; '.join(result.rating.rejections)}")
        return "\n".join(lines)

    # ---------- ações ----------

    def start(self, query: str, category: Category) -> None:
        query = query.strip()
        if not query:
            return
        prefs = self._context.prefs
        self._context.save(replace(prefs, recent=prefs.remember(query, category), category=category))
        self.session = SearchSession(self._context.app.search, query, category, self._changed)
        self._changed()
        self.session.start()

    def start_recent(self, number: int) -> None:
        if 0 <= number < len(self.recent):
            recent = self.recent[number]
            self.start_from(recent.query, recent.category)

    def start_from(self, query: str, category: Category) -> None:
        """Uma pesquisa que não veio do formulário: ele fica a mostrá-la."""
        self._context.signals(q=query, cat=category.name)
        self.start(query, category)

    def clear_recent(self) -> None:
        self._context.save(replace(self._context.prefs, recent=()))
        self._changed()

    def retry(self, name: str) -> None:
        if self.session:
            self.session.retry(name)

    def sort_by(self, key: SortKey) -> None:
        if self.session:
            self.session.sort_by(key)
            self._changed()

    def choose_category(self, category: Category) -> None:
        self._context.save(replace(self._context.prefs, category=category))

    def filter(self, filters: Filters) -> None:
        """Os filtros são os mesmos da pesquisa e das séries."""
        self._context.save(replace(self._context.prefs, filters=filters))
        self._context.changed(Region.SEARCH, Region.SERIES)

    def found(self, session_id: int, number: int) -> Found:
        # um clique num botão de uma pesquisa que entretanto mudou
        if self.session is None or self.session.id != session_id:
            raise AppError(HTTPStatus.GONE, "essa pesquisa já não está aberta: pesquisa outra vez")
        found = self.session.pool.get(number)
        if found is None:
            raise AppError(HTTPStatus.NOT_FOUND, "esse resultado já não existe")
        return found

    def add(self, session_id: int, number: int) -> None:
        add_found(self._context, self.found(session_id, number), Region.SEARCH)

    def _changed(self) -> None:
        self._context.changed(Region.SEARCH)
