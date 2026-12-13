"""Ver: abre logo um vídeo, ou pergunta qual quando há vários."""

from __future__ import annotations

from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

from torstack.library.scan import LibraryVideo
from torstack.net import AppError
from torstack.videos import VideoTarget
from torstack.web.live import Region
from torstack.web.panels.context import Context
from torstack.web.render import watch_note
from torstack.web.text import joined, size


@dataclass(frozen=True)
class Choice:
    label: str
    ready: bool
    torrent: str = ""  # de um torrent: o hash e o índice do ficheiro
    index: int = 0
    path: str = ""  # da biblioteca


class PlayPanel:
    def __init__(self, context: Context) -> None:
        self._context = context
        self.name = ""
        self.choices: list[Choice] = []

    def torrent(self, torrent_hash: str) -> None:
        downloads = self._context.app.downloads
        videos = downloads.videos(torrent_hash)
        if not any(video.complete for video in videos):
            raise AppError(HTTPStatus.CONFLICT, "Ainda nenhum vídeo deste torrent está completo.")
        if len(videos) == 1:
            self._start(downloads.playable(torrent_hash, None))
            return
        self._ask(
            downloads.qbit.torrent(torrent_hash).name,
            [
                Choice(
                    label=joined(
                        video.name.rsplit("/", 1)[-1] + ("" if video.complete else " (incompleto)"),
                        "com legenda" if video.subtitles else "",
                    ),
                    ready=video.complete,
                    torrent=torrent_hash,
                    index=video.index,
                )
                for video in videos
            ],
        )

    def library(self, videos: list[LibraryVideo], name: str) -> None:
        if len(videos) == 1:
            self._start(self._context.app.library.target(videos[0].path))
            return
        self._ask(
            name,
            [
                Choice(
                    label=joined(
                        video.name,
                        size(video.size),
                        "com legenda" if video.subtitles else "",
                        watch_note(video),
                    ),
                    ready=True,
                    path=video.path,
                )
                for video in videos
            ],
        )

    def choose(self, number: int) -> None:
        if not 0 <= number < len(self.choices):
            raise AppError(HTTPStatus.NOT_FOUND, "esse vídeo já não está na lista")
        choice, app = self.choices[number], self._context.app
        if choice.torrent:
            self._start(app.downloads.playable(choice.torrent, choice.index))
        else:
            self._start(app.library.target(choice.path))

    def open_torrent_folder(self, torrent_hash: str) -> None:
        self._open_folder(self._context.app.downloads.folder(torrent_hash))

    def open_library_folder(self, folder: str) -> None:
        self._open_folder(self._context.app.library.folder(folder))

    def _open_folder(self, folder: Path) -> None:
        self._context.app.player.show_folder(folder)
        self._context.toast(f"A abrir {folder}")

    def _ask(self, name: str, choices: list[Choice]) -> None:
        self.name, self.choices = name, choices
        self._context.open_dialog(Region.PLAY, "dlgPlay")

    def _start(self, target: VideoTarget) -> None:
        name = self._context.app.player.play(target)
        self._context.toast(f"A abrir no mpv: {name}")
        self._context.signals(dlgPlay=False)
