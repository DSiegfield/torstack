"""Os downloads: adicionar, mandar neles e tratar dos que acabam."""

from __future__ import annotations

import enum
import threading
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path, PurePosixPath

from torstack.config import LibraryConfig
from torstack.downloads.inspector import Inspector
from torstack.downloads.organiser import Organiser
from torstack.downloads.placement import NotPlaced
from torstack.downloads.qbittorrent import (
    JACKETT_LOCAL_PREFIXES,
    TAG_ALLOWED,
    TAG_BLOCKED,
    TAG_CHECKING,
    Qbit,
    Torrent,
    TorrentAction,
)
from torstack.downloads.safety import SafetyLevel, Verdict
from torstack.names import SAMPLE, VIDEO_EXTENSIONS, MediaKind, guess_video, is_video
from torstack.net import AppError
from torstack.platform import notify
from torstack.subtitles.auto import AutoResult, AutoSubtitles, has_subtitle_in
from torstack.videos import Video, VideoTarget, subtitles_beside


class SafetyChoice(enum.Enum):
    """O que fazer a um torrent bloqueado."""

    SKIP = "skip"  # descarregar sem os ficheiros suspeitos
    ALLOW = "allow"  # confiar em tudo
    DISCARD = "discard"  # tirar da lista e apagar os ficheiros


@dataclass(frozen=True)
class TorrentView:
    """Um torrent como a página o mostra."""

    torrent: Torrent
    checking: bool
    safety: Verdict
    note: str  # o que as legendas automáticas estão a fazer


class DownloadService:
    def __init__(
        self,
        qbit: Qbit,
        library: LibraryConfig,
        inspector: Inspector,
        organiser: Organiser,
        auto: AutoSubtitles,
    ) -> None:
        self.qbit = qbit
        self.library = library
        self.inspector = inspector
        self.organiser = organiser
        self.auto = auto
        # acorda o Guard: entrou um torrent por verificar
        self.added = threading.Event()

    def add(self, link: str) -> None:
        if not link.startswith(("magnet:", *JACKETT_LOCAL_PREFIXES)):
            raise AppError(HTTPStatus.BAD_REQUEST, "link inválido")
        self.qbit.add(link)
        self.added.set()

    def views(self) -> list[TorrentView]:
        notes = dict(self.auto.notes)
        return [
            TorrentView(
                torrent=torrent,
                checking=TAG_CHECKING in torrent.tags,
                safety=self.inspector.verdict_of(torrent),
                note=notes.get(torrent.hash, ""),
            )
            for torrent in self.qbit.torrents()
        ]

    def act(self, torrent_hash: str, action: TorrentAction) -> None:
        if action is TorrentAction.START and (
            {TAG_BLOCKED, TAG_CHECKING} & set(self.qbit.torrent(torrent_hash).tags)
        ):
            raise AppError(HTTPStatus.CONFLICT, "este torrent ainda não passou na verificação")
        self.qbit.act(torrent_hash, action)

    def resolve_block(self, torrent_hash: str, choice: SafetyChoice) -> None:
        torrent = self.qbit.torrent(torrent_hash)
        if TAG_BLOCKED not in torrent.tags:
            raise AppError(HTTPStatus.CONFLICT, "este torrent não está bloqueado")
        done = torrent.progress >= 1.0
        match choice:
            case SafetyChoice.DISCARD:
                self.qbit.act(torrent_hash, TorrentAction.DELETE, delete_files=True)
                self.inspector.verdicts.pop(torrent_hash, None)
                return
            case SafetyChoice.SKIP:
                verdict = self.inspector.verdict_of(torrent)
                if done or not verdict.can_skip:
                    raise AppError(HTTPStatus.CONFLICT, "sem esses ficheiros não sobra nenhum vídeo")
                self.qbit.want_files(torrent_hash, verdict.bad, wanted=False)
            case SafetyChoice.ALLOW:
                # também os que a lista de extensões do qBittorrent saltou
                every = tuple(item.index for item in self.qbit.files(torrent_hash))
                if not done:
                    self.qbit.want_files(torrent_hash, every, wanted=True)
                    self.qbit.add_tag(torrent_hash, TAG_ALLOWED)
        self.qbit.remove_tag(torrent_hash, TAG_BLOCKED)
        self.inspector.verdicts.pop(torrent_hash, None)
        self.qbit.act(torrent_hash, TorrentAction.START)
        if done:
            threading.Thread(
                target=self.finished, args=(torrent,), kwargs={"trusted": True}, name="finish", daemon=True
            ).start()

    def finished(self, torrent: Torrent, *, trusted: bool = False) -> None:
        library = self.library
        if not trusted:
            verdict = self.inspector.check_content(torrent)
            if verdict.level is SafetyLevel.RED:
                self.inspector.block(torrent, verdict)
                return
        where = ""
        if library.enabled:
            try:
                placement = self.organiser.organise(torrent)
                folder = placement.location
                if placement.kind is MediaKind.MOVIE:
                    folder = folder / placement.title
                where = f"Arrumado em {folder}"
            except NotPlaced as reason:
                where = f"Ficou em Downloads: {reason}"
            except AppError as error:
                where = f"Ficou em Downloads: {error.message}"
        print(f"acabou: {torrent.name} ({where or 'sem arrumação'})", flush=True)
        if library.auto_subtitles and (videos := self.finished_videos(torrent.hash)):
            # pode levar minutos (acertos ao áudio): não prende o vigia
            threading.Thread(
                target=self._auto_and_notify, args=(torrent, videos, where), name="auto-subs", daemon=True
            ).start()
        elif library.notify:
            notify("Download acabado", f"{torrent.name}\n{where}".strip())

    def finished_videos(self, torrent_hash: str) -> list[Path]:
        """Os vídeos inteiros de um torrent, já no sítio onde ficaram (sem samples)."""
        try:
            torrent = self.qbit.torrent(torrent_hash)
            files = self.qbit.files(torrent_hash)
        except (AppError, OSError) as error:
            print(f"legendas automáticas: {error}", flush=True)
            return []
        root = Path(torrent.save_path)
        return [
            root / item.name
            for item in sorted(files, key=lambda f: f.name)
            if is_video(item.name)
            and item.progress >= 1.0
            and not SAMPLE.search(PurePosixPath(item.name).stem)
            and (root / item.name).is_file()
        ]

    def _auto_and_notify(self, torrent: Torrent, videos: list[Path], where: str) -> None:
        results: list[AutoResult] = []
        try:
            results = self.auto.run(torrent.hash, videos)
        except Exception as error:
            print(f"legendas automáticas falharam: {error}", flush=True)
        finally:
            self.auto.notes.pop(torrent.hash, None)
        with_subs = [
            r for r in results if has_subtitle_in(Path(r.video), self.auto.first_language) or r.source
        ]
        if results and len(with_subs) == len(results):
            title = "Pronto a ver, com legendas"
        elif with_subs:
            title = f"Pronto a ver, legendas em {len(with_subs)} de {len(results)}"
        else:
            title = "Pronto a ver, sem legendas"
        lines = [torrent.name, where]
        if len(results) == 1:
            lines.append(results[0].message)
        print(f"{title}: {torrent.name} · " + " · ".join(r.message for r in results), flush=True)
        if self.library.notify:
            notify(title, "\n".join(line for line in lines if line))

    def videos(self, torrent_hash: str) -> list[Video]:
        torrent = self.qbit.torrent(torrent_hash)
        videos = []
        for item in self.qbit.files(torrent_hash):
            if Path(item.name).suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            subtitles, synced = subtitles_beside(Path(torrent.save_path) / item.name)
            videos.append(
                Video(
                    index=item.index,
                    name=item.name,
                    size=item.size,
                    complete=item.progress >= 1.0,
                    guess=guess_video(Path(item.name).name),
                    subtitles=subtitles,
                    synced=synced,
                )
            )
        videos.sort(key=lambda video: video.name)
        return videos

    def target(self, torrent_hash: str, index: int) -> VideoTarget:
        torrent = self.qbit.torrent(torrent_hash)
        for item in self.qbit.files(torrent_hash):
            if item.index == index:
                path = (Path(torrent.save_path) / item.name).resolve()
                if not path.is_relative_to(Path(torrent.save_path).resolve()):
                    raise AppError(HTTPStatus.BAD_REQUEST, "caminho fora da pasta do torrent")
                return VideoTarget(path=path, complete=item.progress >= 1.0 and path.exists())
        raise AppError(HTTPStatus.NOT_FOUND, "ficheiro não encontrado no torrent")

    def playable(self, torrent_hash: str, index: int | None) -> VideoTarget:
        """O vídeo a abrir: o pedido ou, sem índice, o maior do torrent."""
        videos = self.videos(torrent_hash)
        if not videos:
            raise AppError(HTTPStatus.NOT_FOUND, "o torrent não tem vídeos")
        if index is None:
            index = max(videos, key=lambda v: v.size).index
        if all(video.index != index for video in videos):
            raise AppError(HTTPStatus.NOT_FOUND, "vídeo não encontrado")
        return self.target(torrent_hash, index)

    def folder(self, torrent_hash: str) -> Path:
        content = Path(self.qbit.torrent(torrent_hash).content_path)
        return content if content.is_dir() else content.parent
