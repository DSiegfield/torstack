"""Um vídeo no disco e as legendas que tem ao lado."""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from pathlib import Path

from torstack.names import SUBTITLE_EXTENSIONS, VideoGuess

HASH_CHUNK = 65536
# a legenda original fica ao lado com este sufixo (não é extensão de legenda, não aparece)
ORIGINAL_SUFFIX = ".orig"


@dataclass(frozen=True)
class Video:
    index: int
    name: str
    size: int
    complete: bool
    guess: VideoGuess
    subtitles: list[str]
    synced: list[str]


@dataclass(frozen=True)
class VideoTarget:
    """Um vídeo de um torrent (pode estar a meio) ou da biblioteca (sempre inteiro)."""

    path: Path
    complete: bool


def glob_escape(text: str) -> str:
    return re.sub(r"([*?\[])", r"[\1]", text)


def subtitles_beside(video: Path) -> tuple[list[str], list[str]]:
    """As legendas com o nome do vídeo e as que o acerto mudou (têm a original em .orig)."""
    existing = (
        sorted(p.name for p in video.parent.glob(f"{glob_escape(video.stem)}.*"))
        if video.parent.exists()
        else []
    )
    subtitles = [name for name in existing if Path(name).suffix in SUBTITLE_EXTENSIONS]
    synced = [
        name[: -len(ORIGINAL_SUFFIX)]
        for name in existing
        if name.endswith(ORIGINAL_SUFFIX) and (video.parent / name[: -len(ORIGINAL_SUFFIX)]).exists()
    ]
    return subtitles, synced


def travels_with_video(name: str) -> bool:
    """Legendas e as originais guardadas pelo acerto (Filme.pt-PT.srt.orig) mudam-se com o vídeo."""
    base = name.removesuffix(ORIGINAL_SUFFIX)
    return Path(base).suffix.lower() in SUBTITLE_EXTENSIONS


def movie_hash(path: Path) -> str:
    """Hash do OpenSubtitles: tamanho + soma dos 64 KB do início e do fim em palavras de 64 bits."""
    size = path.stat().st_size
    if size < HASH_CHUNK * 2:
        raise ValueError("ficheiro pequeno demais para o hash")
    total = size
    with path.open("rb") as handle:
        for offset in (0, size - HASH_CHUNK):
            handle.seek(offset)
            for (word,) in struct.iter_unpack("<Q", handle.read(HASH_CHUNK)):
                total = (total + word) & 0xFFFFFFFFFFFFFFFF
    return f"{total:016x}"
