"""Legendas sozinhas quando um download acaba."""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

from torstack.names import word_pattern
from torstack.net import AppError
from torstack.subtitles.embedded import (
    TEXT_SUBTITLE_CODECS,
    TRACK_LANGUAGES,
    embedded_tracks,
    extract_track,
    extracted_name,
)
from torstack.subtitles.models import EmbeddedTrack, Subtitle, SyncState, subtitle_path
from torstack.subtitles.service import SubtitleService
from torstack.subtitles.sync import SYNCABLE_EXTENSIONS, Syncer, ffsubsync_path
from torstack.videos import VideoTarget, subtitles_beside


class AutoSource(enum.Enum):
    HASHED = "hashed"  # feita para este ficheiro exato (hash do OpenSubtitles)
    EMBEDDED = "embedded"  # uma faixa que vem dentro do vídeo
    SYNCED = "synced"  # a melhor da net, acertada ao áudio pelo ffsubsync


@dataclass(frozen=True)
class AutoChoice:
    source: AutoSource
    language: str
    subtitle: Subtitle | None = None
    track: EmbeddedTrack | None = None


_BRAZIL = word_pattern(r"bra[sz]il(?:ian|eiro)?|pt[ ._-]?br")


def track_language(track: EmbeddedTrack) -> str:
    """A língua de uma faixa no formato das nossas (pt-pt, pt-br, en…); "" se não se souber."""
    code = track.language.lower()
    short = TRACK_LANGUAGES.get(code, code if re.fullmatch(r"[a-z]{2}", code) else "").lower()
    if short == "pt":
        return "pt-br" if _BRAZIL.search(track.title) else "pt-pt"
    return short


def language_tag(language: str) -> str:
    """pt-pt → pt-PT, como nos nomes das legendas."""
    base, _, region = language.partition("-")
    return f"{base}-{region.upper()}" if region else base


def has_subtitle_in(video: Path, language: str) -> bool:
    """Já há ao lado do vídeo uma legenda nesta língua (Filme.pt-PT.srt, Filme.pt-pt.2.srt…)?"""
    subtitles, _ = subtitles_beside(video)
    for name in subtitles:
        tag = name[len(video.stem) + 1 :].lower()
        if tag.startswith(language + ".") or (language == "pt-pt" and tag.startswith("pt.")):
            return True
    return False


def choose_auto_subtitle(
    subtitles: list[Subtitle], tracks: list[EmbeddedTrack], languages: tuple[str, ...]
) -> AutoChoice | None:
    """Língua a língua (pela ordem da config): com o hash certo, senão a faixa do vídeo, senão a da net.

    `subtitles` vem ordenado por rank_subtitles; faixas forçadas (só os letreiros) e em imagem não servem.
    """
    for language in languages:
        online = [s for s in subtitles if s.language.lower() == language]
        if hashed := [s for s in online if s.hash_match]:
            return AutoChoice(source=AutoSource.HASHED, language=language, subtitle=hashed[0])
        inside = [t for t in tracks if t.text and not t.forced and track_language(t) == language]
        if inside:
            track = min(inside, key=lambda t: t.hearing_impaired)
            return AutoChoice(source=AutoSource.EMBEDDED, language=language, track=track)
        if online:
            return AutoChoice(source=AutoSource.SYNCED, language=language, subtitle=online[0])
    return None


@dataclass(frozen=True)
class AutoResult:
    video: str
    source: AutoSource | None  # None = já tinha, ou não encontrou nada
    language: str
    message: str


class AutoSubtitles:
    def __init__(self, subtitles: SubtitleService, syncer: Syncer) -> None:
        self.subtitles = subtitles
        self.syncer = syncer
        # o que está a fazer, por torrent (aparece na lista de downloads)
        self.notes: dict[str, str] = {}

    @property
    def first_language(self) -> str:
        languages = self.subtitles.config.languages
        return languages[0] if languages else "en"

    def run(self, torrent_hash: str, videos: list[Path]) -> list[AutoResult]:
        """Uma legenda para cada vídeo que ainda não a tem na língua preferida."""
        results: list[AutoResult] = []
        downloads = self.subtitles.config.any_provider
        for number, video in enumerate(videos, start=1):
            if len(videos) > 1:
                self.notes[torrent_hash] = f"a tratar das legendas ({number} de {len(videos)})"
            else:
                self.notes[torrent_hash] = "a tratar das legendas"
            result, quota_left = self.one(video, downloads)
            downloads = downloads and quota_left
            results.append(result)
        return results

    def one(self, video: Path, downloads: bool) -> tuple[AutoResult, bool]:
        """(o que fez, se ainda dá para descarregar legendas hoje)."""
        languages = self.subtitles.config.languages
        if has_subtitle_in(video, self.first_language):
            return AutoResult(
                video=str(video), source=None, language=self.first_language, message="já tinha"
            ), True
        target = VideoTarget(path=video, complete=True)
        online: list[Subtitle] = []
        problems: list[str] = []
        if downloads:
            try:
                online = self.subtitles.find(target).subtitles
            except AppError as error:
                problems.append(error.message)
        try:
            tracks = embedded_tracks(video)
        except AppError as error:
            tracks = []
            problems.append(error.message)
        choice = choose_auto_subtitle(online, tracks, languages)
        quota_left = True
        if choice and choice.subtitle:
            subtitle = choice.subtitle
            try:
                saved = self.subtitles.save(target, subtitle.provider, subtitle.file_id, subtitle.language)
            except AppError as error:
                # sem downloads hoje (ou a fonte falhou): ainda pode haver uma faixa dentro do vídeo
                quota_left = error.status is not HTTPStatus.TOO_MANY_REQUESTS
                problems.append(error.message)
                choice = choose_auto_subtitle([], tracks, languages)
            else:
                if saved.remaining == 0:
                    quota_left = False
                if choice.source is AutoSource.HASHED:
                    return self._done(video, choice, "feita para este ficheiro"), quota_left
                return self._done(video, choice, self._sync(video, Path(saved.path))), quota_left
        if choice and choice.track:
            try:
                self._extract(video, choice)
            except AppError as error:
                problems.append(error.message)
            else:
                return self._done(video, choice, "a que vinha no vídeo"), quota_left
        reason = " · ".join(problems) or "nenhuma nas línguas escolhidas"
        return AutoResult(
            video=str(video), source=None, language="", message=f"sem legenda: {reason}"
        ), quota_left

    def _done(self, video: Path, choice: AutoChoice, how: str) -> AutoResult:
        language = language_tag(choice.language)
        return AutoResult(
            video=str(video), source=choice.source, language=choice.language, message=f"{language}, {how}"
        )

    def _extract(self, video: Path, choice: AutoChoice) -> None:
        track = choice.track
        if track is None:
            return
        destination = subtitle_path(
            video, language_tag(choice.language), "x" + TEXT_SUBTITLE_CODECS[track.codec]
        )
        if destination.exists():
            destination = extracted_name(video, track)
        with self.syncer.slot:
            extract_track(video, track, destination)

    def _sync(self, video: Path, subtitle: Path) -> str:
        """Acerta ao áudio uma legenda que não foi feita para este ficheiro (no mesmo fio, à vez)."""
        try:
            program = ffsubsync_path()
        except AppError:
            return "da net (sem o ffsubsync para a acertar)"
        if subtitle.suffix.lower() not in SYNCABLE_EXTENSIONS:
            return f"da net (o ffsubsync não acerta {subtitle.suffix})"
        self.syncer.set_state(subtitle, SyncState.QUEUED, "à espera")
        self.syncer.run(program, video, subtitle)
        job = self.syncer.job(subtitle)
        if job and job.state is SyncState.DONE:
            return f"da net, acertada ao áudio ({job.message})"
        return f"da net, não deu para acertar ({job.message if job else 'sem resposta'})"
