"""Os tipos das legendas: resultados, acertos e faixas."""

from __future__ import annotations

import enum
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from torstack.names import SUBTITLE_EXTENSIONS, VideoGuess
from torstack.net import as_int, as_str


class SubtitleProvider(enum.Enum):
    OPENSUBTITLES = "opensubtitles"
    SUBDL = "subdl"


SUBDL_NAMES = {"PT": "pt-PT", "BR_PT": "pt-BR"}
SUBDL_LINK = re.compile(r"/subtitle/[\w.-]+\.zip")


@dataclass(frozen=True)
class Subtitle:
    provider: SubtitleProvider
    # OpenSubtitles: o file_id numérico; SubDL: o caminho do zip (/subtitle/<id>.zip)
    file_id: str
    language: str
    release: str
    downloads: int
    hash_match: bool
    hearing_impaired: bool
    title: str
    # a obra a que pertence (filme ou série), para não aceitar legendas de outra; "" = não se sabe
    work: str = ""

    @classmethod
    def from_json(cls, item: dict[str, Any]) -> Subtitle | None:
        """Um resultado do OpenSubtitles."""
        attributes = item.get("attributes")
        if not isinstance(attributes, dict):
            return None
        files = attributes.get("files")
        if not isinstance(files, list) or not files or not isinstance(files[0], dict):
            return None
        details = attributes.get("feature_details")
        title = work = ""
        if isinstance(details, dict):
            title = as_str(details.get("movie_name")) or as_str(details.get("title"))
            work = as_str(details.get("parent_title")) or as_str(details.get("title"))
        file_id = as_int(files[0].get("file_id"))
        if not file_id:
            return None
        return cls(
            provider=SubtitleProvider.OPENSUBTITLES,
            file_id=str(file_id),
            language=as_str(attributes.get("language")),
            release=as_str(attributes.get("release")),
            downloads=as_int(attributes.get("download_count")),
            hash_match=attributes.get("moviehash_match") is True,
            hearing_impaired=attributes.get("hearing_impaired") is True,
            title=title,
            work=work,
        )

    @classmethod
    def from_subdl(cls, item: dict[str, Any]) -> Subtitle | None:
        link = as_str(item.get("url"))
        if not SUBDL_LINK.fullmatch(link):
            return None
        code = as_str(item.get("language")).upper()
        return cls(
            provider=SubtitleProvider.SUBDL,
            file_id=link,
            language=SUBDL_NAMES.get(code, code.lower()),
            release=as_str(item.get("release_name")) or as_str(item.get("name")),
            downloads=0,
            hash_match=False,
            hearing_impaired=item.get("hi") is True,
            title=as_str(item.get("name")),
        )


def rank_subtitles(subtitles: list[Subtitle], languages: tuple[str, ...]) -> list[Subtitle]:
    """Primeiro as que batem com o hash, depois pela ordem das línguas; o OpenSubtitles à frente do SubDL."""
    order = {language: rank for rank, language in enumerate(languages)}
    providers = list(SubtitleProvider)
    return sorted(
        subtitles,
        key=lambda s: (
            not s.hash_match,
            order.get(s.language.lower(), len(order)),
            providers.index(s.provider),
            s.hearing_impaired,
            -s.downloads,
        ),
    )


@dataclass(frozen=True)
class SubtitleSearch:
    guess: VideoGuess
    hashed: bool  # deu para calcular o hash (o vídeo está inteiro)
    subtitles: list[Subtitle]
    errors: list[str]


@dataclass(frozen=True)
class SavedSubtitle:
    path: str
    remaining: int


class SyncState(enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


@dataclass(frozen=True)
class SyncJob:
    subtitle: str
    state: SyncState
    message: str


@dataclass(frozen=True)
class EmbeddedTrack:
    stream: int
    codec: str
    language: str
    title: str
    text: bool
    forced: bool
    hearing_impaired: bool


def subtitle_path(video: Path, language: str, file_name: str) -> Path:
    extension = Path(file_name).suffix.lower() or ".srt"
    if extension not in SUBTITLE_EXTENSIONS:
        extension = ".srt"
    return video.with_name(f"{video.stem}.{language}{extension}")
