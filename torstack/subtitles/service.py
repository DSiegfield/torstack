"""Procurar, guardar e extrair legendas para um vídeo."""

from __future__ import annotations

import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
from pathlib import Path

from torstack.config import CONFIG_PATH, SubtitlesConfig
from torstack.names import guess_video
from torstack.net import AppError
from torstack.subtitles.embedded import embedded_tracks, extract_track, extracted_name
from torstack.subtitles.models import (
    EmbeddedTrack,
    SavedSubtitle,
    Subtitle,
    SubtitleProvider,
    SubtitleSearch,
    rank_subtitles,
    subtitle_path,
)
from torstack.subtitles.opensubtitles import OpenSubtitles
from torstack.subtitles.subdl import SubDL
from torstack.subtitles.sync import Syncer
from torstack.videos import VideoTarget, movie_hash


class SubtitleService:
    def __init__(self, config: SubtitlesConfig, syncer: Syncer) -> None:
        self.config = config
        self.opensubtitles = OpenSubtitles(config)
        self.subdl = SubDL(config)
        self.syncer = syncer

    def find(self, target: VideoTarget) -> SubtitleSearch:
        path = target.path
        file_hash: str | None = None
        if target.complete:
            try:
                file_hash = movie_hash(path)
            except (OSError, ValueError):
                file_hash = None
        guess = guess_video(path.name)
        searches: list[tuple[str, Callable[[], list[Subtitle]]]] = []
        if self.config.configured:
            searches.append(("OpenSubtitles", lambda: self.opensubtitles.search(guess, file_hash)))
        if self.subdl.configured:
            searches.append(("SubDL", lambda: self.subdl.search(guess)))
        if not searches:
            raise AppError(HTTPStatus.PRECONDITION_FAILED, f"falta uma chave de legendas em {CONFIG_PATH}")
        found: list[Subtitle] = []
        errors: list[str] = []
        # as duas fontes em paralelo; se uma falha, fica a outra
        with ThreadPoolExecutor(max_workers=len(searches)) as pool:
            futures = [(name, pool.submit(search)) for name, search in searches]
            for name, future in futures:
                try:
                    found.extend(future.result())
                except AppError as error:
                    errors.append(
                        error.message if error.message.startswith(name) else f"{name}: {error.message}"
                    )
                except (OSError, ValueError) as error:
                    errors.append(f"{name}: {error}")
        if errors and len(errors) == len(searches):
            raise AppError(HTTPStatus.BAD_GATEWAY, " · ".join(errors))
        return SubtitleSearch(
            guess=guess,
            hashed=file_hash is not None,
            subtitles=rank_subtitles(found, self.config.languages),
            errors=errors,
        )

    def save(
        self, target: VideoTarget, provider: SubtitleProvider, file_id: str, language: str
    ) -> SavedSubtitle:
        path = target.path
        if not re.fullmatch(r"[a-z]{2}(-[a-z]{2})?", language.lower()):
            raise AppError(HTTPStatus.BAD_REQUEST, "língua inválida")
        match provider:
            case SubtitleProvider.OPENSUBTITLES:
                if not file_id.isdigit():
                    raise AppError(HTTPStatus.BAD_REQUEST, "file_id inválido")
                body, file_name, remaining = self.opensubtitles.download(int(file_id))
            case SubtitleProvider.SUBDL:
                body, file_name = self.subdl.download(file_id, guess_video(path.name))
                remaining = -1
        destination = subtitle_path(path, language, file_name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(body)
        return SavedSubtitle(path=str(destination), remaining=remaining)

    def embedded(self, target: VideoTarget) -> list[EmbeddedTrack]:
        if not target.complete:
            raise AppError(HTTPStatus.CONFLICT, "o vídeo ainda não acabou de descarregar")
        return embedded_tracks(target.path)

    def extract(self, target: VideoTarget, stream: int) -> Path:
        """Grava uma faixa de legendas do vídeo ao lado dele. Não gasta chamadas à API."""
        tracks = {track.stream: track for track in self.embedded(target)}
        track = tracks.get(stream)
        if track is None:
            raise AppError(HTTPStatus.NOT_FOUND, "essa faixa não existe no vídeo")
        video = target.path
        destination = extracted_name(video, track)
        # o portátil é fraco: não extrai enquanto acerta uma legenda
        if not self.syncer.slot.acquire(blocking=False):
            raise AppError(HTTPStatus.CONFLICT, "está a acertar uma legenda; tenta quando acabar")
        try:
            extract_track(video, track, destination)
        finally:
            self.syncer.slot.release()
        return destination
