"""O estado dos serviços, para o topo da página."""

from __future__ import annotations

import contextlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from torstack import config
from torstack.config import Config
from torstack.downloads.qbittorrent import STOPPED_STATES, Qbit
from torstack.health import Download, Light, Pill, answers, measure_disk, qbit_pill, service_pill
from torstack.net import AppError


class StatusService:
    def __init__(self, config: Config, qbit: Qbit) -> None:
        self.config = config
        self.qbit = qbit

    def pills(self) -> list[Pill]:
        helpers = (("Jackett", self.config.jackett_url), ("Byparr", config.BYPARR_URL))
        with ThreadPoolExecutor(max_workers=len(helpers) + 1) as pool:
            qbit = pool.submit(self.qbit_pills)
            others = list(pool.map(lambda item: service_pill(item[0], answers(item[1])), helpers))
            return [*qbit.result(), *others, self.subtitles_pill()]

    def subtitles_pill(self) -> Pill:
        if self.config.subtitles.any_provider:
            return Pill("Legendas", Light.UP)
        detail = "Falta a chave do OpenSubtitles ou do SubDL no app.toml"
        return Pill("Legendas", Light.WARN, "sem chave", detail)

    def qbit_pills(self) -> list[Pill]:
        """O qBittorrent e o disco (só ele sabe o que falta descarregar)."""
        name = "qBittorrent"
        if not answers(self.config.qbit.url):
            return [service_pill(name, False)]
        try:
            pills = [qbit_pill(name, self.qbit.transfer())]
        except (AppError, ValueError) as error:
            detail = error.message if isinstance(error, AppError) else str(error)
            return [Pill(name, Light.DOWN, "com erro", detail)]
        # uma pasta que não se consegue ler (disco desligado) não estraga o resto do estado
        with contextlib.suppress(AppError, OSError):
            downloads = [
                Download(Path(torrent.save_path), torrent.amount_left)
                for torrent in self.qbit.torrents()
                if torrent.amount_left > 0 and torrent.state not in STOPPED_STATES
            ]
            pills.append(measure_disk(self.qbit.default_save_path(), downloads))
        return pills
