"""A lista de downloads: os que estão a correr e os acabados."""

from __future__ import annotations

from dataclasses import dataclass, replace

from torstack.downloads.qbittorrent import TorrentAction
from torstack.downloads.safety import SafetyLevel
from torstack.downloads.service import SafetyChoice, TorrentView
from torstack.net import AppError
from torstack.web import text
from torstack.web.live import Region
from torstack.web.panels.context import Context

# os estados do qBittorrent por extenso
STATES = {
    "downloading": "a descarregar",
    "forcedDL": "a descarregar",
    "metaDL": "a obter metadados",
    "forcedMetaDL": "a obter metadados",
    "stalledDL": "à espera de peers",
    "queuedDL": "em fila",
    "checkingDL": "a verificar",
    "checkingUP": "a verificar",
    "uploading": "a partilhar",
    "forcedUP": "a partilhar",
    "stalledUP": "completo",
    "queuedUP": "completo",
    "stoppedDL": "parado",
    "stoppedUP": "completo (parado)",
    "pausedDL": "parado",
    "pausedUP": "completo (parado)",
    "error": "erro",
    "missingFiles": "ficheiros em falta",
    "moving": "a mover",
    "checkingResumeData": "a verificar",
}


@dataclass(frozen=True)
class Card:
    """Um torrent na página."""

    view: TorrentView

    @property
    def done(self) -> bool:
        torrent = self.view.torrent
        return torrent.progress >= 1 and not torrent.state.startswith(("checking", "moving"))

    @property
    def stopped(self) -> bool:
        return self.view.torrent.state.startswith(("stopped", "paused"))

    @property
    def blocked(self) -> bool:
        return self.view.safety.level is SafetyLevel.RED

    @property
    def meta(self) -> str:
        torrent = self.view.torrent
        up = f"↑ {text.size(torrent.upload_speed)}/s" if torrent.upload_speed else ""
        if self.done:
            return text.joined(
                text.size(torrent.size),
                f"acabou {text.day(torrent.completion_on)}" if torrent.completion_on > 0 else "",
                f"a partilhar {up}" if up else "",
            )
        return text.joined(
            f"{text.percent(torrent.progress):g}% de {text.size(torrent.size)}",
            self._doing(),
            up,
            "" if self.stopped else f"{torrent.seeders} seeders · {torrent.peers} peers",
        )

    def _doing(self) -> str:
        torrent = self.view.torrent
        if self.blocked:
            return "bloqueado"
        if self.view.checking:
            return "a verificar os ficheiros" if torrent.size > 0 else "a obter a lista de ficheiros"
        if self.stopped:
            return "parado"
        if torrent.download_speed:
            left = text.eta(torrent.eta)
            return text.joined(f"↓ {text.size(torrent.download_speed)}/s", f"faltam {left}" if left else "")
        return STATES.get(torrent.state, torrent.state)


@dataclass(frozen=True)
class DownloadsView:
    active: list[Card]
    done: list[Card]
    message: str  # no lugar da lista, quando não há nada a correr


class DownloadsPanel:
    def __init__(self, context: Context) -> None:
        self._context = context

    @property
    def done_open(self) -> bool:
        return self._context.prefs.done_open

    def keep_done_open(self, is_open: bool) -> None:
        self._context.save(replace(self._context.prefs, done_open=is_open))

    def act(self, torrent_hash: str, action: TorrentAction) -> None:
        self._context.app.downloads.act(torrent_hash, action)
        self._context.changed(Region.DOWNLOADS)

    def resolve_block(self, torrent_hash: str, choice: SafetyChoice) -> None:
        self._context.app.downloads.resolve_block(torrent_hash, choice)
        self._context.changed(Region.DOWNLOADS)

    def view(self) -> DownloadsView:
        try:
            cards = [Card(view) for view in self._context.app.downloads.views()]
        except (AppError, OSError, ValueError) as error:
            return DownloadsView([], [], error.message if isinstance(error, AppError) else str(error))
        active = sorted((c for c in cards if not c.done), key=lambda c: -c.view.torrent.added_on)
        done = sorted(
            (c for c in cards if c.done),
            key=lambda c: (-c.view.torrent.completion_on, -c.view.torrent.added_on),
        )
        message = "" if active else "Nada a descarregar." if cards else "Sem downloads."
        return DownloadsView(active, done, message)
