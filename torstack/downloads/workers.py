"""Os fios que vigiam o qBittorrent: triagem dos novos e fecho dos acabados."""

from __future__ import annotations

import threading
import time

from torstack.downloads.qbittorrent import SETTLED_STATES, TAG_CHECKING
from torstack.downloads.safety import EXECUTABLES
from torstack.downloads.service import DownloadService
from torstack.net import AppError

WATCH_EVERY = 10
GUARD_EVERY = 5
GUARD_BUSY_EVERY = 1
# extensões a saltar sempre no qBittorrent, mesmo em torrents que não passam pela app
EXCLUDED_NAMES = tuple(f"*{suffix}" for suffix in sorted(EXECUTABLES))


class Watcher(threading.Thread):
    """Vê de 10 em 10 s quais torrents acabaram (só os que viu a meio) e trata deles."""

    def __init__(self, downloads: DownloadService) -> None:
        super().__init__(name="watcher", daemon=True)
        self.downloads = downloads
        self.pending: set[str] = set()
        self.limits_applied = False

    def apply_limits(self) -> None:
        library = self.downloads.library
        if library.max_ratio <= 0:
            return
        self.downloads.qbit.set_preferences(
            {
                "max_ratio_enabled": True,
                "max_ratio": library.max_ratio,
                "max_seeding_time_enabled": library.max_seeding_minutes > 0,
                "max_seeding_time": library.max_seeding_minutes,
                "max_ratio_act": 0,  # parar o torrent (os ficheiros ficam)
            }
        )

    def tick(self) -> None:
        if not self.limits_applied:
            self.downloads.qbit.exclude_names(EXCLUDED_NAMES)
            self.apply_limits()
            self.limits_applied = True
        for torrent in self.downloads.qbit.torrents():
            if torrent.progress < 1.0:
                self.pending.add(torrent.hash)
            elif torrent.hash in self.pending and torrent.state in SETTLED_STATES:
                self.downloads.finished(torrent)
                # só depois: se o qBittorrent falhar a meio da verificação, repete-se na próxima volta
                self.pending.discard(torrent.hash)

    def run(self) -> None:
        while True:
            try:
                self.tick()
            except (AppError, OSError, ValueError) as error:
                message = error.message if isinstance(error, AppError) else str(error)
                print(f"vigia: {message}", flush=True)
            time.sleep(WATCH_EVERY)


class Guard(threading.Thread):
    """Faz a triagem dos torrents acabados de adicionar; à parte do Watcher, que pode demorar a arrumar."""

    def __init__(self, downloads: DownloadService) -> None:
        super().__init__(name="guard", daemon=True)
        self.downloads = downloads

    def tick(self) -> bool:
        """Verdadeiro se ainda há torrents por ver (espera pelos metadados)."""
        waiting = [t for t in self.downloads.qbit.torrents() if TAG_CHECKING in t.tags]
        for torrent in waiting:
            self.downloads.inspector.review(torrent)
        return bool(waiting)

    def run(self) -> None:
        while True:
            busy = False
            try:
                busy = self.tick()
            except (AppError, OSError, ValueError) as error:
                # o Watcher já escreve no log que o qBittorrent não responde
                if not isinstance(error, AppError):
                    print(f"triagem: {error}", flush=True)
            self.downloads.added.wait(GUARD_BUSY_EVERY if busy else GUARD_EVERY)
            self.downloads.added.clear()
