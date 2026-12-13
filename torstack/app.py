"""Cria e liga os serviços."""

from __future__ import annotations

from torstack.config import HEALTH_LOG, PREFS, WATCH_LOG, Config
from torstack.downloads.inspector import Inspector
from torstack.downloads.organiser import Organiser
from torstack.downloads.qbittorrent import Qbit
from torstack.downloads.service import DownloadService
from torstack.downloads.workers import Guard, Watcher
from torstack.health import HealthLog
from torstack.library.infos import InfoLoader
from torstack.library.service import LibraryService
from torstack.library.tmdb import Tmdb
from torstack.library.watch import WatchLog
from torstack.player.mpv import Player
from torstack.prefs import PrefsStore
from torstack.search.service import SearchService
from torstack.status import StatusService
from torstack.subtitles.auto import AutoSubtitles
from torstack.subtitles.service import SubtitleService
from torstack.subtitles.sync import Syncer


class App:
    def __init__(self, config: Config) -> None:
        self.config = config
        watch = WatchLog(WATCH_LOG)
        qbit = Qbit(config.qbit)
        syncer = Syncer()
        self.status = StatusService(config, qbit)
        self.search = SearchService(config, HealthLog(HEALTH_LOG))
        self.subtitles = SubtitleService(config.subtitles, syncer)
        self.library = LibraryService(config.library, watch, Tmdb(config.tmdb))
        self.infos = InfoLoader(self.library)
        self.prefs = PrefsStore(PREFS)
        self.player = Player(config.subtitles.languages, watch)
        self.downloads = DownloadService(
            qbit,
            config.library,
            Inspector(qbit, antivirus=config.safety.antivirus, notify=config.library.notify),
            Organiser(qbit, config.library, watch),
            AutoSubtitles(self.subtitles, syncer),
        )

    def start_workers(self) -> None:
        Watcher(self.downloads).start()
        Guard(self.downloads).start()
