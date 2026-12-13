"""Pede ao TMDB a info de cada título da biblioteca, poucos de cada vez, e lembra-se dela."""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from torstack.library.media import MediaInfo
from torstack.library.service import LibraryService
from torstack.names import MediaKind
from torstack.net import AppError

PARALLEL = 4


@dataclass(frozen=True)
class InfoReply:
    """`info` a None: o TMDB não conhece, ou ainda não respondeu (`ready` diz qual)."""

    ready: bool
    info: MediaInfo | None = None


type InfoKey = tuple[MediaKind | None, str]


class InfoLoader:
    def __init__(self, library: LibraryService) -> None:
        self._library = library
        self._known: dict[InfoKey, MediaInfo | None] = {}
        self._waiting: dict[InfoKey, list[Callable[[], None]]] = {}
        self._failed: set[InfoKey] = set()
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=PARALLEL, thread_name_prefix="tmdb-info")

    def get(self, name: str, kind: MediaKind | None, on_ready: Callable[[], None]) -> InfoReply:
        """O que já se sabe; se faltar, vai buscar em fundo e chama `on_ready` quando chegar."""
        key = (kind, name)
        with self._lock:
            if key in self._known:
                return InfoReply(True, self._known[key])
            # sem isto, um TMDB em baixo levava um pedido por cada vez que a página se desenha
            if key in self._failed:
                return InfoReply(True)
            first = key not in self._waiting
            self._waiting.setdefault(key, [])
            if on_ready not in self._waiting[key]:
                self._waiting[key].append(on_ready)
        if first:
            self._pool.submit(self._load, key)
        return InfoReply(False)

    def forget_failures(self) -> None:
        with self._lock:
            self._failed.clear()

    def _load(self, key: InfoKey) -> None:
        kind, name = key
        info: MediaInfo | None = None
        failed = False
        try:
            info = self._library.info(name, kind)
        except (AppError, OSError, ValueError) as error:
            print(f"TMDB: {name}: {error}", flush=True)
            failed = True
        with self._lock:
            if failed:
                self._failed.add(key)
            else:
                self._known[key] = info
            callbacks = self._waiting.pop(key, [])
        for on_ready in callbacks:
            on_ready()
