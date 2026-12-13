"""O diálogo das legendas, para os vídeos de um torrent ou da biblioteca."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path

from torstack.config import CONFIG_PATH
from torstack.library.scan import LibraryVideo
from torstack.names import VideoGuess
from torstack.net import AppError
from torstack.subtitles.models import EmbeddedTrack, Subtitle, SubtitleProvider, SyncJob, SyncState
from torstack.subtitles.sync import SYNCABLE_EXTENSIONS
from torstack.videos import VideoTarget, subtitles_beside
from torstack.web.live import Region
from torstack.web.panels.context import Context

PROVIDERS = {SubtitleProvider.OPENSUBTITLES: "OpenSubtitles", SubtitleProvider.SUBDL: "SubDL"}
SYNC_LABEL = {
    SyncState.QUEUED: "à espera",
    SyncState.RUNNING: "a acertar…",
    SyncState.DONE: "acertada",
    SyncState.FAILED: "falhou",
}
BUSY = (SyncState.QUEUED, SyncState.RUNNING)
FOLLOW_EVERY = 0.5


@dataclass(frozen=True)
class DialogVideo:
    """Um vídeo do diálogo (os dos torrents ainda podem estar a meio)."""

    path: Path
    complete: bool

    def target(self) -> VideoTarget:
        return VideoTarget(self.path, self.complete)


@dataclass(frozen=True)
class Beside:
    """Uma legenda que já está ao lado do vídeo."""

    name: str
    label: str  # o nome sem a parte que é igual à do vídeo
    synced: bool
    syncable: bool
    job: SyncJob | None

    @property
    def busy(self) -> bool:
        return self.job is not None and self.job.state in BUSY

    @property
    def again(self) -> bool:
        return self.synced or (self.job is not None and self.job.state is SyncState.DONE)


@dataclass
class Online:
    """O que a procura na net trouxe."""

    note: str = ""
    tone: str = ""  # classe da nota: "", "warn" ou "bad"
    found: list[Subtitle] = field(default_factory=list)
    used: set[int] = field(default_factory=set)
    busy: set[int] = field(default_factory=set)


def describe(guess: VideoGuess) -> str:
    if guess.season is not None:
        return f"{guess.title} · T{guess.season} E{guess.episode}"
    return f"{guess.title} ({guess.year})" if guess.year else guess.title


class SubtitlesPanel:
    states = SyncState
    sync_label = SYNC_LABEL
    providers = PROVIDERS

    def __init__(self, context: Context) -> None:
        self._context = context
        self.name = ""
        self.problem = ""
        self.from_library = False
        self.videos: list[DialogVideo] = []
        self.selected = 0
        self.tracks: list[EmbeddedTrack] = []
        self.extracting: set[int] = set()
        self.extracted: set[int] = set()
        self.online = Online()
        self._following: set[Path] = set()
        self._run = 0  # o que ainda vier do vídeo anterior fica de fora

    # ---------- o que o template lê ----------

    @property
    def can_search(self) -> bool:
        return self._context.app.config.subtitles.any_provider

    @property
    def current(self) -> DialogVideo | None:
        return self.videos[self.selected] if self.selected < len(self.videos) else None

    @staticmethod
    def option(video: DialogVideo) -> str:
        names, _synced = subtitles_beside(video.path)
        have = ", ".join(".".join(name.split(".")[-2:]) for name in names)
        label = video.path.name + ("" if video.complete else " (incompleto)")
        return f"{label} · já tem: {have}" if have else label

    def beside(self) -> list[Beside]:
        video = self.current
        if video is None:
            return []
        names, synced = subtitles_beside(video.path)
        jobs = {job.subtitle: job for job in self._context.app.subtitles.syncer.jobs_for(video.target())}
        return [
            Beside(
                name=name,
                label=name[len(video.path.stem) + 1 :],
                synced=name in synced,
                syncable=Path(name).suffix.lower() in SYNCABLE_EXTENSIONS,
                job=jobs.get(name),
            )
            for name in names
        ]

    # ---------- abrir ----------

    def open_torrent(self, torrent_hash: str) -> None:
        app = self._context.app
        targets = [app.downloads.target(torrent_hash, v.index) for v in app.downloads.videos(torrent_hash)]
        videos = [DialogVideo(target.path, target.complete) for target in targets]
        self.from_library = False
        problem = "Este torrent não tem vídeos (ou ainda não tem a lista de ficheiros)."
        name = app.downloads.qbit.torrent(torrent_hash).name
        self._open(name, videos, 0, "" if videos else problem)

    def open_library(self, videos: list[LibraryVideo], name: str, selected: str = "") -> None:
        self.from_library = True
        wanted = next((i for i, video in enumerate(videos) if video.path == selected), 0)
        library = self._context.app.library
        items = [DialogVideo(library.target(video.path).path, complete=True) for video in videos]
        self._open(name, items, wanted, "" if items else "Este vídeo já não está na biblioteca.")

    def _open(self, name: str, videos: list[DialogVideo], selected: int, problem: str) -> None:
        self.name, self.videos, self.selected, self.problem = name, videos, selected, problem
        self.online = Online()
        if not self.can_search:
            self.online.note = (
                f"Para procurar legendas na net falta uma chave (OpenSubtitles ou SubDL) em {CONFIG_PATH}."
            )
        self._forget_tracks()
        self._context.signals(subsVideo=str(selected))
        self._context.open_dialog(Region.SUBTITLES, "dlgSubs")
        self._follow_jobs()
        # com um só vídeo não há nada a escolher: procura logo
        if self.can_search and len(videos) == 1:
            threading.Thread(target=self.search, name="subtitles", daemon=True).start()
        self._load_tracks()

    def select(self, number: int) -> None:
        if 0 <= number < len(self.videos):
            self.selected = number
            self._forget_tracks()
            self._changed()
            self._follow_jobs()
            self._load_tracks()

    def _forget_tracks(self) -> None:
        self.tracks, self.extracting, self.extracted = [], set(), set()
        self._run += 1

    def _load_tracks(self) -> None:
        video, run = self.current, self._run
        if video is None or not video.complete:
            return
        try:
            tracks = self._context.app.subtitles.embedded(video.target())
        except (AppError, OSError, ValueError):
            return  # sem ffprobe, ou um ficheiro estranho: a secção só não aparece
        if run == self._run:
            self.tracks = tracks
            self._changed()

    # ---------- na net ----------

    def search(self) -> None:
        video = self.current
        if video is None:
            return
        online = Online(note="A procurar…")
        self.online = online
        self._changed()
        try:
            reply = self._context.app.subtitles.find(video.target())
        except AppError as error:
            online.note, online.tone = error.message, "bad"
            self._changed()
            return
        online.found = reply.subtitles
        exact = sum(subtitle.hash_match for subtitle in reply.subtitles)
        note = f"{len(reply.subtitles)} legendas para “{describe(reply.guess)}”"
        if not reply.hashed:
            online.tone = "warn"
            note += (
                " · vídeo incompleto: não dá para saber quais estão sincronizadas,"
                " confirma a versão pelo nome"
            )
        elif reply.subtitles and not exact:
            online.tone = "warn"
            note += (
                " · nenhuma está sincronizada com este ficheiro: escolhe a de nome mais parecido"
                " (no mpv, z / x acertam o atraso)"
            )
        elif exact:
            note += f" · {exact} sincronizada{'s' if exact > 1 else ''} com este ficheiro (aparecem primeiro)"
        if reply.errors:
            online.tone = "warn"
            note += "".join(f" · {error}" for error in reply.errors)
        online.note = note
        self._changed()

    def use(self, number: int) -> None:
        video, online = self.current, self.online
        if video is None or not 0 <= number < len(online.found):
            raise AppError(HTTPStatus.GONE, "essa lista já não está aberta: procura outra vez")
        subtitle = online.found[number]
        online.busy.add(number)
        self._changed()
        try:
            saved = self._context.app.subtitles.save(
                video.target(), subtitle.provider, subtitle.file_id, subtitle.language
            )
        except AppError as error:
            if error.status != HTTPStatus.TOO_MANY_REQUESTS:
                raise
            inside = any(track.text for track in self.tracks)
            other = "as legendas dentro do vídeo ou outra fonte" if inside else "outra fonte da lista"
            raise AppError(error.status, f"{error.message} · tenta {other}") from error
        else:
            online.used.add(number)
            left = f" · restam {saved.remaining} downloads hoje" if saved.remaining >= 0 else ""
            hint = "" if subtitle.hash_match else " · se vier fora de tempo, usa “Acertar ao áudio” em cima"
            self._context.toast(f"Legenda guardada ao lado do vídeo{left}{hint}")
        finally:
            online.busy.discard(number)
            self._changed()

    # ---------- dentro do vídeo ----------

    def extract(self, stream: int) -> None:
        video = self.current
        if video is None:
            return
        self.extracting.add(stream)
        self._changed()
        try:
            saved = self._context.app.subtitles.extract(video.target(), stream)
            self.extracted.add(stream)
            self._context.toast(f"Legenda extraída: {saved.name}")
        finally:
            self.extracting.discard(stream)
            self._changed()

    # ---------- acertar ----------

    def sync(self, number: int) -> None:
        video, beside = self.current, self.beside()
        if video is None or not 0 <= number < len(beside):
            raise AppError(HTTPStatus.GONE, "essa legenda já não está ao lado do vídeo")
        self._context.app.subtitles.syncer.start(video.target(), beside[number].name)
        self._changed()
        self._follow_jobs()

    def _follow_jobs(self) -> None:
        """Acompanha os acertos deste vídeo (também os automáticos), para avisar quando acabam."""
        video = self.current
        if video is None:
            return
        for job in self._context.app.subtitles.syncer.jobs_for(video.target()):
            path = video.path.with_name(job.subtitle)
            if job.state in BUSY and path not in self._following:
                self._following.add(path)
                threading.Thread(target=self._follow, args=(path,), name="sync-follow", daemon=True).start()

    def _follow(self, subtitle: Path) -> None:
        syncer = self._context.app.subtitles.syncer
        last: SyncState | None = None
        while (job := syncer.job(subtitle)) is not None and job.state in BUSY:
            if job.state is not last:
                last = job.state
                self._changed()
            time.sleep(FOLLOW_EVERY)
        self._following.discard(subtitle)
        self._changed()
        if job is not None and job.state is SyncState.DONE:
            self._context.toast(f"Legenda acertada · {job.message}")
        elif job is not None:
            self._context.toast(job.message, bad=True)

    def _changed(self) -> None:
        self._context.changed(Region.SUBTITLES)
