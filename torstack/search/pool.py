"""Os resultados de várias fontes juntos, sem repetidos."""

from __future__ import annotations

import enum
import threading
from dataclasses import dataclass

from torstack.health import IndexerHealth
from torstack.search.models import SearchResult


class AddState(enum.Enum):
    """O que se fez a um resultado."""

    NEW = "new"
    ADDING = "adding"
    ADDED = "added"


@dataclass
class Found:
    """Um torrent encontrado; `id` é o lugar dele na lista e não muda enquanto a pesquisa durar."""

    id: int
    result: SearchResult
    trackers: list[str]
    state: AddState = AddState.NEW


class SourceState(enum.Enum):
    WAITING = "waiting"
    PAUSED = "paused"  # falhou muitas vezes: só responde a "testar já"
    ANSWERED = "answered"
    FAILED = "failed"


@dataclass(frozen=True)
class Source:
    """Uma fonte (indexer) dentro de uma pesquisa."""

    health: IndexerHealth
    state: SourceState
    count: int = 0
    seconds: int = 0
    error: str = ""


class Pool:
    """O mesmo torrent vem de várias fontes: junta pelo infohash e fica o que tem mais seeders."""

    def __init__(self) -> None:
        self.items: list[Found] = []
        self._by_key: dict[str, Found] = {}
        self._lock = threading.Lock()

    def merge(self, result: SearchResult) -> Found:
        key = result.infohash or result.link
        with self._lock:
            same = self._by_key.get(key)
            if same is None:
                same = Found(len(self.items), result, [result.tracker])
                self.items.append(same)
                self._by_key[key] = same
                return same
            if result.tracker not in same.trackers:
                same.trackers.append(result.tracker)
            if result.seeders > same.result.seeders:
                same.result = result
            return same

    def get(self, number: int) -> Found | None:
        return self.items[number] if 0 <= number < len(self.items) else None


def tie_break(found: Found) -> tuple[int, int, str]:
    """A ordem é sempre a mesma: em caso de empate, seeders, tamanho e nome."""
    result = found.result
    return (-result.seeders, -result.size, result.title.casefold())
