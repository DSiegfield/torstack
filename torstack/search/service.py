"""Pesquisa nas fontes, com a saúde de cada uma anotada."""

from __future__ import annotations

import sqlite3
import time

from torstack.config import BYPARR_URL, Config
from torstack.health import Check, HealthLog, IndexerHealth, answers
from torstack.search.jackett import indexer_names, search_indexer
from torstack.search.models import Category, IndexerFailure, SearchReply
from torstack.search.seasons import SeriesReply, search_season


class SearchService:
    def __init__(self, config: Config, health: HealthLog) -> None:
        self.config = config
        self.health = health

    def indexers(self) -> list[IndexerHealth]:
        names = indexer_names(self.config.jackett_dir)
        try:
            return self.health.health(names, time.time())
        except (OSError, sqlite3.Error) as problem:
            print(f"saúde: {problem}", flush=True)  # sem histórico ninguém está em pausa
            return [IndexerHealth(name) for name in names]

    def search(self, query: str, category: Category, indexer: str) -> SearchReply:
        start = time.monotonic()
        reply = search_indexer(self.config, query, category, indexer)
        self._note_search(indexer, time.monotonic() - start, reply.failures)
        return reply

    def search_season(self, series: str, season: int, episode: int | None, indexer: str) -> SeriesReply:
        start = time.monotonic()
        reply = search_season(self.config, series, season, episode, indexer)
        self._note_search(indexer, time.monotonic() - start, [] if reply.answered else reply.failures)
        return reply

    def _note_search(self, indexer: str, seconds: float, failures: list[IndexerFailure]) -> None:
        """Guarda como correu; uma falha só conta se a culpa for mesmo da fonte."""
        if failures and not (
            all(failure.indexer_fault for failure in failures)
            and answers(self.config.jackett_url)
            and answers(BYPARR_URL)
        ):
            return
        error = "; ".join(failure.error or "sem explicação" for failure in failures)
        try:
            self.health.add(indexer, Check(at=time.time(), seconds=seconds, error=error))
        except (OSError, sqlite3.Error) as problem:
            print(f"saúde: {problem}", flush=True)  # sem histórico, a pesquisa serve na mesma
