"""Uma pesquisa aberta: pergunta a cada fonte em paralelo e junta o que vai chegando."""

from __future__ import annotations

import enum
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import count

from torstack.net import AppError
from torstack.search.filters import Filters
from torstack.search.models import Category
from torstack.search.pool import Found, Pool, Source, SourceState, tie_break
from torstack.search.service import SearchService

_numbers = count(1)


class SortKey(enum.Enum):
    TITLE = "title"
    SIZE = "size"
    SEEDERS = "seeders"
    PUBLISHED = "published"
    SCORE = "score"


def sort_value(found: Found, key: SortKey) -> str | float:
    result = found.result
    match key:
        case SortKey.TITLE:
            return result.title.casefold()
        case SortKey.SIZE:
            return result.size
        case SortKey.SEEDERS:
            return result.seeders
        case SortKey.PUBLISHED:
            return result.published
        case SortKey.SCORE:
            # os não recomendados ficam no fim
            return result.rating.score - (1000 if result.rating.rejections else 0)


@dataclass(frozen=True)
class Results:
    """O que se vê de uma pesquisa, com os filtros aplicados."""

    visible: list[Found]
    hidden: list[Found]
    best: Found | None


class SearchSession:
    def __init__(
        self, service: SearchService, query: str, category: Category, on_change: Callable[[], None]
    ) -> None:
        self.id = next(_numbers)
        self.query = query
        self.category = category
        self.pool = Pool()
        self.sort = SortKey.SEEDERS
        self.descending = True
        self.error = ""
        self.ready = False  # já se sabe a que fontes perguntar
        self.sources: dict[str, Source] = {}
        self._service = service
        self._on_change = on_change
        self._lock = threading.Lock()

    def start(self) -> None:
        """Um pedido por fonte: as rápidas aparecem logo, as que passam pela Cloudflare chegam depois."""
        try:
            indexers = self._service.indexers()
        except AppError as error:
            self.error = error.message
            self._on_change()
            return
        self.sources = {
            ix.name: Source(ix, SourceState.PAUSED if ix.paused_until else SourceState.WAITING)
            for ix in indexers
        }
        self.ready = True
        self._on_change()
        for name, source in self.sources.items():
            if source.state is SourceState.WAITING:
                self._spawn(name)

    def retry(self, name: str) -> None:
        """Repete uma fonte que falhou, ou experimenta uma em pausa."""
        with self._lock:
            source = self.sources.get(name)
            if source is None or source.state is SourceState.WAITING:
                return
            self.sources[name] = replace(source, state=SourceState.WAITING)
        self._on_change()
        self._spawn(name)

    def _spawn(self, name: str) -> None:
        threading.Thread(target=self._ask, args=(name,), name=f"search-{name}", daemon=True).start()

    def _ask(self, name: str) -> None:
        start = time.monotonic()
        before = self.sources[name]
        try:
            reply = self._service.search(self.query, self.category, name)
        except (AppError, OSError, ValueError) as error:
            message = error.message if isinstance(error, AppError) else str(error)
            outcome = replace(before, state=SourceState.FAILED, error=message)
        else:
            for result in reply.results:
                self.pool.merge(result)
            if reply.failures:
                error_text = "; ".join(failure.error for failure in reply.failures)
                outcome = replace(before, state=SourceState.FAILED, error=error_text)
            else:
                seconds = round(time.monotonic() - start)
                outcome = replace(
                    before, state=SourceState.ANSWERED, count=len(reply.results), seconds=seconds
                )
        with self._lock:
            self.sources[name] = outcome
        self._on_change()

    def sort_by(self, key: SortKey) -> None:
        """A mesma coluna outra vez inverte a ordem."""
        self.descending = not self.descending if key is self.sort else key is not SortKey.TITLE
        self.sort = key

    def count(self, state: SourceState) -> int:
        return sum(source.state is state for source in list(self.sources.values()))

    def results(self, filters: Filters) -> Results:
        found = sorted(self.pool.items, key=tie_break)
        visible = [item for item in found if filters.shows(item.result)]
        hidden = [item for item in found if not filters.shows(item.result)]
        good = [item for item in visible if not item.result.rating.rejections]
        # max() e sort() guardam a ordem do desempate
        best = max(good, key=lambda item: item.result.rating.score, default=None)
        visible.sort(key=lambda item: sort_value(item, self.sort), reverse=self.descending)
        return Results(visible, hidden, best)
