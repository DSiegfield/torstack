"""Uma temporada aberta: os torrents dela em todas as fontes, e os pedidos extra por episódio."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from itertools import count

from torstack.health import IndexerHealth
from torstack.net import AppError
from torstack.search.filters import Filters
from torstack.search.pool import Found, Pool
from torstack.search.seasons import ReleaseScope
from torstack.search.service import SearchService

PACKS_SHOWN = 12
_numbers = count(1)


@dataclass(frozen=True)
class SeasonHit:
    found: Found
    scope: ReleaseScope
    first: int
    last: int

    def brings(self, episode: int) -> bool:
        return self.scope is ReleaseScope.EPISODE and self.first <= episode <= self.last


class SeasonSession:
    def __init__(
        self, service: SearchService, series: str, season: int, on_change: Callable[[], None]
    ) -> None:
        self.id = next(_numbers)
        self.series = series
        self.season = season
        self.pool = Pool()
        self.hits: dict[int, SeasonHit] = {}  # pelo id do torrent
        self.waiting: set[str] = set()
        self.failed: list[str] = []
        self.paused: list[IndexerHealth] = []
        self.error = ""
        self._service = service
        self._on_change = on_change
        self._lock = threading.Lock()

    def start(self, episode: int | None = None) -> None:
        """A temporada toda, ou só um episódio (que se junta aos mesmos resultados)."""
        try:
            indexers = self._service.indexers()
        except AppError as error:
            self.error = error.message
            self._on_change()
            return
        self.paused = [ix for ix in indexers if ix.paused_until]
        self._ask_all([ix.name for ix in indexers if not ix.paused_until], episode)

    def try_paused(self, name: str) -> None:
        if any(ix.name == name for ix in self.paused):
            self.paused = [ix for ix in self.paused if ix.name != name]
            self._ask_all([name], None)

    def _ask_all(self, names: list[str], episode: int | None) -> None:
        labels = {name: self._label(name, episode) for name in names}
        with self._lock:
            self.waiting |= set(labels.values())
        self._on_change()
        for name, label in labels.items():
            threading.Thread(
                target=self._ask, args=(name, label, episode), name=f"season-{name}", daemon=True
            ).start()

    @staticmethod
    def _label(name: str, episode: int | None) -> str:
        return name if episode is None else f"{name} (E{episode:02d})"

    def is_searching(self, episode: int) -> bool:
        return any(label.endswith(self._label("", episode)) for label in list(self.waiting))

    def _ask(self, name: str, label: str, episode: int | None) -> None:
        try:
            reply = self._service.search_season(self.series, self.season, episode, name)
        except (AppError, OSError, ValueError):
            failed = [name]
        else:
            failed = [failure.name for failure in reply.failures]
            for hit in reply.hits:
                found = self.pool.merge(hit.result)
                self.hits.setdefault(
                    found.id, SeasonHit(found, hit.scope, hit.first_episode, hit.last_episode)
                )
        with self._lock:
            self.failed += [each for each in failed if each not in self.failed]
            self.waiting.discard(label)
        self._on_change()

    def visible(self, filters: Filters) -> list[SeasonHit]:
        hits = [hit for hit in list(self.hits.values()) if filters.shows(hit.found.result)]
        return sorted(hits, key=lambda hit: -hit.found.result.seeders)

    @staticmethod
    def packs(hits: list[SeasonHit]) -> list[SeasonHit]:
        """Os torrents com a temporada inteira, e depois os de várias temporadas."""
        packs = [hit for hit in hits if hit.scope is not ReleaseScope.EPISODE]
        return sorted(packs, key=lambda hit: hit.scope is not ReleaseScope.SEASON)[:PACKS_SHOWN]

    def episode_numbers(self) -> list[int]:
        """Os episódios que aparecem nos torrents (para quando não há TMDB)."""
        single = [hit for hit in list(self.hits.values()) if hit.scope is ReleaseScope.EPISODE]
        return sorted({number for hit in single for number in range(hit.first, hit.last + 1)})
