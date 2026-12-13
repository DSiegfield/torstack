"""O que se tira do nome de um release ou ficheiro: título, ano, episódio, resolução."""

from __future__ import annotations

import enum
import re
import unicodedata
from dataclasses import dataclass
from pathlib import PurePosixPath

GB = 1024**3
VIDEO_EXTENSIONS = frozenset({".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv", ".ts", ".webm"})
SUBTITLE_EXTENSIONS = frozenset({".srt", ".ass", ".ssa", ".vtt", ".sub"})


class MediaKind(enum.Enum):
    MOVIE = "movie"
    SERIES = "series"


class Resolution(enum.Enum):
    UHD = "2160p"
    FULL_HD = "1080p"
    HD = "720p"
    SD = "SD"
    UNKNOWN = ""


class ReleaseTag(enum.Enum):
    X265 = "x265"
    AV1 = "AV1"
    HDR = "HDR"
    DOLBY_VISION = "DV"
    REMUX = "REMUX"
    CAM = "CAM"


def word_pattern(pattern: str) -> re.Pattern[str]:
    """Palavra inteira num nome de release (separada por ponto, espaço, traço, parêntesis...)."""
    return re.compile(rf"(?<![a-z0-9])(?:{pattern})(?![a-z0-9])", re.IGNORECASE)


_RESOLUTIONS = (
    (Resolution.UHD, word_pattern(r"2160p|4k|uhd")),
    (Resolution.FULL_HD, word_pattern(r"1080[pi]")),
    (Resolution.HD, word_pattern(r"720p")),
    (Resolution.SD, word_pattern(r"480p|576p|dvdrip|xvid|divx")),
)
_RELEASE_TAGS = (
    (ReleaseTag.X265, word_pattern(r"x\.?265|h\.?265|hevc")),
    (ReleaseTag.AV1, word_pattern(r"av1")),
    (ReleaseTag.HDR, word_pattern(r"hdr(?:10)?\+?")),
    (ReleaseTag.DOLBY_VISION, word_pattern(r"dv|dovi|dolby[ .]?vision")),
    (ReleaseTag.REMUX, word_pattern(r"remux")),
    (ReleaseTag.CAM, word_pattern(r"cam|hdcam|camrip|hdts|telesync|telecine")),
)
# do pior para o melhor; UNKNOWN fica de fora (não se sabe)
RESOLUTION_ORDER = (Resolution.SD, Resolution.HD, Resolution.FULL_HD, Resolution.UHD)
# abaixo disto, o maior vídeo não é o que o nome diz (folgado: há episódios curtos em x265)
MIN_VIDEO = {Resolution.UHD: 300 * 1024**2, Resolution.FULL_HD: 60 * 1024**2, Resolution.HD: 30 * 1024**2}


def resolution_of(title: str) -> Resolution:
    return next((value for value, pattern in _RESOLUTIONS if pattern.search(title)), Resolution.UNKNOWN)


def release_tags(title: str) -> tuple[ReleaseTag, ...]:
    return tuple(tag for tag, pattern in _RELEASE_TAGS if pattern.search(title))


_EPISODE = re.compile(r"[Ss](\d{1,2})[ ._-]?[Ee](\d{1,3})|(?<!\d)(\d{1,2})x(\d{2,3})(?!\d)")
# pack de uma temporada: "S01", "Season 1", "Temporada 1"
SEASON = word_pattern(r"s(\d{1,2})|(?:season|temporada)[ ._-]?(\d{1,2})")
# anime com episódio absoluto: "[Grupo] Série - 05 (1080p)"
_ABSOLUTE = re.compile(r"\s-\s(?!(?:19|20)\d\d\b)(\d{1,4})(?:v\d)?(?=\s|$)")
# onde o título acaba quando não há ano nem episódio
JUNK = word_pattern(
    r"2160p|1080[pi]|720p|480p|4k|uhd|web[ .-]?(?:dl|rip)|blu-?ray|brrip|bdrip|hdtv|dvdrip"
    r"|x\.?26[45]|h\.?26[45]|hevc|remux|complete|multi"
)
_YEAR = re.compile(r"(?<![\d])(19\d{2}|20\d{2})(?![\d])")
_TAG = re.compile(r"^\s*[\[(][^\])]*[\])]\s*")
SAMPLE = word_pattern(r"sample")


@dataclass(frozen=True)
class VideoGuess:
    title: str
    year: int | None
    season: int | None
    episode: int | None

    @property
    def is_series(self) -> bool:
        return self.season is not None or self.episode is not None


def guess_video(file_name: str) -> VideoGuess:
    """Adivinha título/ano/temporada/episódio pelo nome de um ficheiro ou de um torrent."""
    name = PurePosixPath(file_name).name
    suffix = PurePosixPath(name).suffix.lower()
    if suffix in VIDEO_EXTENSIONS or suffix in SUBTITLE_EXTENSIONS:
        name = name[: -len(suffix)]
    stem = _TAG.sub("", name)
    season: int | None = None
    episode: int | None = None
    cuts = [len(stem)]
    if match := _EPISODE.search(stem):
        season = int(match.group(1) or match.group(3))
        episode = int(match.group(2) or match.group(4))
        cuts.append(match.start())
    elif match := SEASON.search(stem):
        season = int(match.group(1) or match.group(2))
        cuts.append(match.start())
    elif match := _ABSOLUTE.search(stem):
        episode = int(match.group(1))
        cuts.append(match.start())
    if match := JUNK.search(stem):
        cuts.append(match.start())
    # o último ano antes do episódio, nunca no início (ex.: "Blade Runner 2049 2017" fica com 2017)
    years = [match for match in _YEAR.finditer(stem) if 0 < match.start() < min(cuts)]
    year = int(years[-1].group(1)) if years else None
    if years:
        cuts.append(years[-1].start())
    title = re.sub(r"[._]+", " ", stem[: min(cuts)])
    title = re.sub(r"\s+", " ", title).strip(" -([")
    return VideoGuess(title=title or stem, year=year, season=season, episode=episode)


def is_video(name: str) -> bool:
    return PurePosixPath(name).suffix.lower() in VIDEO_EXTENSIONS


def title_key(title: str) -> str:
    """Um título comparável: sem acentos, pontuação, maiúsculas nem "The" no início."""
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    words = re.sub(r"[^a-z0-9]+", " ", plain.replace("'", "").replace("&", " and ")).split()
    if words and words[0] in ("the", "a", "an"):
        words = words[1:]
    return " ".join(words)


def same_work(work: str, title: str) -> bool:
    return bool(work) and title_key(work) == title_key(title)


# "The Office US" é "The Office"
_COUNTRY = frozenset({"us", "uk", "au", "nz", "ca"})


def same_show(series: str, title: str) -> bool:
    if same_work(series, title):
        return True
    wanted, found = title_key(series), title_key(title)
    return bool(wanted) and found.startswith(wanted + " ") and found[len(wanted) + 1 :] in _COUNTRY
