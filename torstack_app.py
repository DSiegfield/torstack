"""Torstack: pesquisa no Jackett, downloads no qBittorrent e legendas numa página local.

Legendas: OpenSubtitles, SubDL e as faixas que vêm dentro do vídeo.

Só biblioteca padrão. Corre em http://127.0.0.1:8099: no Linux como serviço do torstack.target,
no Windows pelo tools/torstack.ps1 (serviços em Docker, ver README-windows.md).
Configuração opcional em ~/.config/torstack/app.toml, ou em $TORSTACK_HOME/app.toml (ver app.example.toml).
Também vigia os downloads: quando um acaba, avisa (notificação do sistema) e arruma os vídeos na biblioteca.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import enum
import hashlib
import http.cookiejar
import json
import math
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import Any

import torstack_platform
from torstack_health import (
    Check,
    Connection,
    Download,
    HealthLog,
    IndexerHealth,
    Light,
    Pill,
    Transfer,
    answers,
    measure_disk,
    qbit_pill,
    service_pill,
)
from torstack_platform import LaunchError, notify, open_folder, program, run, tool_bin
from torstack_safety import EXECUTABLES, SafetyLevel, ScanState, Verdict, disguise, scan, triage

HOST = "127.0.0.1"
PORT = 8099
# TORSTACK_HOME junta tudo numa pasta (no Windows, D:\\Torstack\\app); sem ela, as pastas XDG
_HOME = os.environ.get("TORSTACK_HOME")
CONFIG_PATH = Path(_HOME) / "app.toml" if _HOME else Path.home() / ".config/torstack/app.toml"
JACKETT_DIR = Path.home() / ".config/Jackett"
VIDEOS = Path.home() / "Videos"
PAGE = Path(__file__).with_name("index.html")
# o mpv corre este script: ao fechar um vídeo escreve onde ficou (vistos e "Continuar a ver")
MPV_SCRIPT = Path(__file__).with_name("torstack-watch.lua")
WATCH_LOG = (
    Path(_HOME) / "watch.jsonl"
    if _HOME
    else Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "torstack/watch.jsonl"
)
# as pesquisas que correram bem e mal em cada fonte (pausas e histórico)
HEALTH_LOG = WATCH_LOG.with_name("health.db")
# visto: chegou ao fim, ou passou desta parte (o genérico final não conta)
WATCHED_SHARE = 0.92
GB = 1024**3
USER_AGENT = "torstack v0.1"
TIMEOUT = 60
# o Byparr leva ~1 min por desafio da Cloudflare e trata um de cada vez
SEARCH_TIMEOUT = 200
VIDEO_EXTENSIONS = frozenset({".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv", ".ts", ".webm"})
# só o Jackett o usa (configura-se lá); aqui é para saber se está de pé
BYPARR_URL = "http://127.0.0.1:8191"
OPENSUBTITLES_API = "https://api.opensubtitles.com/api/v1"
SUBDL_API = "https://api.subdl.com/api/v1/subtitles"
SUBDL_DOWNLOADS = "https://dl.subdl.com"
# as nossas línguas → códigos do SubDL (e de volta, para o nome do ficheiro)
SUBDL_LANGUAGES = {
    "pt-pt": "PT",
    "pt-br": "BR_PT",
    "en": "EN",
    "es": "ES",
    "fr": "FR",
    "de": "DE",
    "it": "IT",
}
SUBDL_NAMES = {"PT": "pt-PT", "BR_PT": "pt-BR"}
# o zip vem de fora: nada de legendas com mais do que isto descomprimido
SUBTITLE_MAX_BYTES = 5 * 1024 * 1024
# faixas de legendas de texto (as de imagem, PGS/VobSub, não passam a .srt)
TEXT_SUBTITLE_CODECS = {
    "subrip": ".srt",
    "srt": ".srt",
    "mov_text": ".srt",
    "text": ".srt",
    "ass": ".ass",
    "ssa": ".ass",
    "webvtt": ".vtt",
}
# ISO 639-2 das faixas → o código curto que o mpv e a app usam no nome do ficheiro
TRACK_LANGUAGES = {
    "eng": "en",
    "por": "pt",
    "pob": "pt-BR",
    "spa": "es",
    "fre": "fr",
    "fra": "fr",
    "ger": "de",
    "deu": "de",
    "ita": "it",
}
EXTRACT_TIMEOUT = 10 * 60
HASH_CHUNK = 65536
SUBTITLE_EXTENSIONS = frozenset({".srt", ".ass", ".ssa", ".vtt", ".sub"})
# o ffsubsync não lê .sub (MicroDVD)
SYNCABLE_EXTENSIONS = frozenset({".srt", ".ass", ".ssa", ".vtt"})
# a legenda original fica ao lado com este sufixo (não é extensão de legenda, não aparece)
ORIGINAL_SUFFIX = ".orig"
SYNC_TIMEOUT = 15 * 60
WATCH_EVERY = 10
# parados à mão ou pela triagem: não vão ocupar mais disco enquanto ninguém os arrancar
STOPPED_STATES = frozenset({"stoppedDL", "pausedDL"})
# estados do qBittorrent com o torrent completo e parado no sítio (nem a verificar nem a mover)
SETTLED_STATES = frozenset({"uploading", "stalledUP", "queuedUP", "stoppedUP", "pausedUP", "forcedUP"})
# etiquetas no qBittorrent: a triagem sobrevive a desligar a app a meio
TAG_CHECKING = "torstack-verificar"
TAG_BLOCKED = "torstack-bloqueado"
TAG_WARNED = "torstack-aviso"
TAG_ALLOWED = "torstack-confiado"
GUARD_EVERY = 5
GUARD_BUSY_EVERY = 1
# extensões a saltar sempre no qBittorrent, mesmo em torrents que não passam pela app
EXCLUDED_NAMES = tuple(f"*{suffix}" for suffix in sorted(EXECUTABLES))


class AppError(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class Category(enum.Enum):
    """Categorias do Jackett (códigos Newznab)."""

    ALL = ""
    MOVIES = "2000"
    TV = "5000"
    ANIME = "5070"
    MUSIC = "3000"
    BOOKS = "7000"
    SOFTWARE = "4000"


class TorrentAction(enum.Enum):
    STOP = "stop"
    START = "start"
    DELETE = "delete"


class SafetyChoice(enum.Enum):
    """O que fazer a um torrent bloqueado."""

    SKIP = "skip"  # descarregar sem os ficheiros suspeitos
    ALLOW = "allow"  # confiar em tudo
    DISCARD = "discard"  # tirar da lista e apagar os ficheiros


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


class SyncState(enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class SubtitleProvider(enum.Enum):
    OPENSUBTITLES = "opensubtitles"
    SUBDL = "subdl"


class MediaKind(enum.Enum):
    MOVIE = "movie"
    SERIES = "series"


# ---------- configuração (fronteira tipada do TOML) ----------


def _text(table: dict[str, Any], key: str, default: str) -> str:
    value = table.get(key, default)
    if not isinstance(value, str):
        raise TypeError(f"{key} tem de ser texto em {CONFIG_PATH}")
    return value


def _table(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise TypeError(f"[{key}] tem de ser uma tabela em {CONFIG_PATH}")
    return value


JACKETT_LOCAL_PREFIXES = ("http://127.0.0.1:9117/", "http://localhost:9117/")


@dataclass(frozen=True)
class PathMap:
    """Caminhos do qBittorrent num container (/data/...) ↔ os mesmos ficheiros vistos daqui (D:/Torstack/...).

    Vazio (qBittorrent nativo) não muda nada.
    """

    container: str = ""
    host: str = ""

    @property
    def active(self) -> bool:
        return bool(self.container and self.host)

    def to_host(self, path: str) -> str:
        if not self.active or not path:
            return path
        root = self.container.rstrip("/")
        if path == root:
            return str(Path(self.host))
        if path.startswith(root + "/"):
            return str(Path(self.host) / path[len(root) + 1 :])
        return path

    def to_container(self, path: Path) -> str:
        if not self.active:
            return str(path)
        try:
            relative = path.relative_to(Path(self.host))
        except ValueError:
            return str(path)
        rest = relative.as_posix()
        root = self.container.rstrip("/")
        return root if rest == "." else f"{root}/{rest}"


def jackett_link_for_qbit(link: str, jackett_url: str) -> str:
    """Os links do proxy do Jackett apontam para 127.0.0.1, que no container do qBittorrent é ele próprio."""
    if not jackett_url:
        return link
    for prefix in JACKETT_LOCAL_PREFIXES:
        if link.startswith(prefix):
            return f"{jackett_url.rstrip('/')}/{link[len(prefix) :]}"
    return link


@dataclass(frozen=True)
class QbitConfig:
    url: str = "http://127.0.0.1:8080"
    username: str = "admin"
    password: str = "adminadmin"
    # como o qBittorrent chega ao Jackett (ex.: http://jackett:9117 na rede do Docker); vazio = como nós
    jackett_url: str = ""
    paths: PathMap = PathMap()


@dataclass(frozen=True)
class SubtitlesConfig:
    api_key: str = ""
    username: str = ""
    password: str = ""
    languages: tuple[str, ...] = ("pt-pt", "pt-br", "en")
    # chave grátis do SubDL ([subdl] api_key): segunda fonte quando o OpenSubtitles não chega
    subdl_key: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    @property
    def any_provider(self) -> bool:
        return bool(self.api_key or self.subdl_key)

    @property
    def has_account(self) -> bool:
        """Sem conta, a API deixa descarregar poucas legendas por dia (por IP)."""
        return bool(self.username and self.password)


@dataclass(frozen=True)
class LibraryConfig:
    """Para onde vão os downloads acabados e quando o qBittorrent deixa de partilhar."""

    enabled: bool = True
    movies: Path = VIDEOS / "Filmes"
    series: Path = VIDEOS / "Séries"
    notify: bool = True
    max_ratio: float = 2.0
    max_seeding_minutes: int = 7 * 24 * 60
    # quando um download acaba, procura a legenda sozinho (hash certo → faixa do vídeo → acerto ao áudio)
    auto_subtitles: bool = True


@dataclass(frozen=True)
class SafetyConfig:
    # no fim de cada download: Defender no Windows, ClamAV no Linux (se estiver instalado)
    antivirus: bool = True


@dataclass(frozen=True)
class SearchConfig:
    """O que conta para a "melhor escolha" no topo dos resultados."""

    resolution: Resolution = Resolution.FULL_HD
    prefer: tuple[ReleaseTag, ...] = (ReleaseTag.X265,)
    avoid: tuple[ReleaseTag, ...] = (ReleaseTag.REMUX, ReleaseTag.DOLBY_VISION)
    min_seeders: int = 3
    max_gb: float = 25.0


def _tags(table: dict[str, Any], key: str, default: tuple[ReleaseTag, ...]) -> tuple[ReleaseTag, ...]:
    value = table.get(key, [tag.value for tag in default])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise TypeError(f"{key} tem de ser uma lista de textos em {CONFIG_PATH}")
    known = {tag.value.lower(): tag for tag in ReleaseTag}
    unknown = [item for item in value if item.lower() not in known]
    if unknown:
        raise ValueError(f"{key}: não conheço {', '.join(unknown)} (há {', '.join(known)}) em {CONFIG_PATH}")
    return tuple(known[item.lower()] for item in value)


def _resolution(table: dict[str, Any], key: str, default: Resolution) -> Resolution:
    value = _text(table, key, default.value)
    for resolution in Resolution:
        if resolution.value and resolution.value.lower() == value.lower():
            return resolution
    raise ValueError(f"{key} tem de ser 2160p, 1080p, 720p ou SD em {CONFIG_PATH}")


def _flag(table: dict[str, Any], key: str, default: bool) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise TypeError(f"{key} tem de ser true/false em {CONFIG_PATH}")
    return value


def _number(table: dict[str, Any], key: str, default: float) -> float:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError(f"{key} tem de ser um número em {CONFIG_PATH}")
    return float(value)


def _folder(table: dict[str, Any], key: str, default: Path) -> Path:
    path = Path(_text(table, key, str(default))).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{key} tem de ser um caminho absoluto em {CONFIG_PATH}")
    return path


@dataclass(frozen=True)
class TmdbConfig:
    """Capas e sinopses do TMDB: chave v3 (api_key) ou token de leitura v4 ("eyJ...")."""

    api_key: str = ""
    language: str = "pt-PT"

    @property
    def configured(self) -> bool:
        return bool(self.api_key)


@dataclass(frozen=True)
class Config:
    qbit: QbitConfig
    subtitles: SubtitlesConfig
    library: LibraryConfig
    jackett_url: str = "http://127.0.0.1:9117"
    # pasta com o ServerConfig.json (a API key) e os Indexers/ do Jackett
    jackett_dir: Path = JACKETT_DIR
    tmdb: TmdbConfig = TmdbConfig()
    search: SearchConfig = SearchConfig()
    safety: SafetyConfig = SafetyConfig()

    @classmethod
    def load(cls) -> Config:
        data: dict[str, Any] = {}
        if CONFIG_PATH.exists():
            with CONFIG_PATH.open("rb") as handle:
                data = tomllib.load(handle)
        qbit = _table(data, "qbittorrent")
        subs = _table(data, "opensubtitles")
        library = _table(data, "library")
        tmdb = _table(data, "tmdb")
        search_prefs = _table(data, "search")
        jackett = _table(data, "jackett")
        paths = _table(data, "paths")
        languages = subs.get("languages", list(SubtitlesConfig.languages))
        if not isinstance(languages, list) or not all(isinstance(lang, str) for lang in languages):
            raise ValueError(f"languages tem de ser uma lista de textos em {CONFIG_PATH}")
        return cls(
            qbit=QbitConfig(
                url=_text(qbit, "url", QbitConfig.url),
                username=_text(qbit, "username", QbitConfig.username),
                password=_text(qbit, "password", QbitConfig.password),
                jackett_url=_text(qbit, "jackett_url", ""),
                paths=PathMap(container=_text(paths, "container", ""), host=_text(paths, "host", "")),
            ),
            subtitles=SubtitlesConfig(
                api_key=_text(subs, "api_key", ""),
                username=_text(subs, "username", ""),
                password=_text(subs, "password", ""),
                languages=tuple(lang.lower() for lang in languages),
                subdl_key=_text(_table(data, "subdl"), "api_key", ""),
            ),
            library=LibraryConfig(
                enabled=_flag(library, "enabled", LibraryConfig.enabled),
                movies=_folder(library, "movies", LibraryConfig.movies),
                series=_folder(library, "series", LibraryConfig.series),
                notify=_flag(library, "notify", LibraryConfig.notify),
                max_ratio=_number(library, "max_ratio", LibraryConfig.max_ratio),
                max_seeding_minutes=int(
                    _number(library, "max_seeding_minutes", LibraryConfig.max_seeding_minutes)
                ),
                auto_subtitles=_flag(library, "auto_subtitles", LibraryConfig.auto_subtitles),
            ),
            jackett_url=_text(jackett, "url", "http://127.0.0.1:9117"),
            jackett_dir=_folder(jackett, "config_dir", JACKETT_DIR),
            tmdb=TmdbConfig(
                api_key=_text(tmdb, "api_key", "").strip(),
                language=_text(tmdb, "language", TmdbConfig.language),
            ),
            search=SearchConfig(
                resolution=_resolution(search_prefs, "resolution", SearchConfig.resolution),
                prefer=_tags(search_prefs, "prefer", SearchConfig.prefer),
                avoid=_tags(search_prefs, "avoid", SearchConfig.avoid),
                min_seeders=int(_number(search_prefs, "min_seeders", SearchConfig.min_seeders)),
                max_gb=_number(search_prefs, "max_gb", SearchConfig.max_gb),
            ),
            safety=SafetyConfig(
                antivirus=_flag(_table(data, "safety"), "antivirus", SafetyConfig.antivirus),
            ),
        )


# ---------- HTTP de saída ----------


def _fetch(
    request: urllib.request.Request,
    opener: urllib.request.OpenerDirector | None = None,
    timeout: float = TIMEOUT,
) -> bytes:
    try:
        if opener is None:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body: bytes = response.read()
        else:
            with opener.open(request, timeout=timeout) as response:
                body = response.read()
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
        host = urllib.parse.urlsplit(request.full_url).netloc
        raise AppError(HTTPStatus.BAD_GATEWAY, f"{host} não está a responder ({error})") from error
    return body


def _json_object(raw: bytes) -> dict[str, Any]:
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise AppError(HTTPStatus.BAD_GATEWAY, "resposta inesperada (não é um objeto JSON)")
    return value


def _json_list(raw: bytes) -> list[dict[str, Any]]:
    value = json.loads(raw)
    if not isinstance(value, list):
        raise AppError(HTTPStatus.BAD_GATEWAY, "resposta inesperada (não é uma lista JSON)")
    return [item for item in value if isinstance(item, dict)]


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _digits(value: object) -> int:
    """Um inteiro que a API pode mandar como número ou como texto."""
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return _int(value)


def _float(value: object) -> float:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0.0


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


# ---------- Jackett ----------


def _token(pattern: str) -> re.Pattern[str]:
    """Palavra inteira num nome de release (separada por ponto, espaço, traço, parêntesis...)."""
    return re.compile(rf"(?<![a-z0-9])(?:{pattern})(?![a-z0-9])", re.IGNORECASE)


_RESOLUTIONS = (
    (Resolution.UHD, _token(r"2160p|4k|uhd")),
    (Resolution.FULL_HD, _token(r"1080[pi]")),
    (Resolution.HD, _token(r"720p")),
    (Resolution.SD, _token(r"480p|576p|dvdrip|xvid|divx")),
)
_RELEASE_TAGS = (
    (ReleaseTag.X265, _token(r"x\.?265|h\.?265|hevc")),
    (ReleaseTag.AV1, _token(r"av1")),
    (ReleaseTag.HDR, _token(r"hdr(?:10)?\+?")),
    (ReleaseTag.DOLBY_VISION, _token(r"dv|dovi|dolby[ .]?vision")),
    (ReleaseTag.REMUX, _token(r"remux")),
    (ReleaseTag.CAM, _token(r"cam|hdcam|camrip|hdts|telesync|telecine")),
)
_BTIH = re.compile(r"xt=urn:btih:([0-9a-f]{40}|[a-z2-7]{32})", re.IGNORECASE)


def resolution_of(title: str) -> Resolution:
    return next((value for value, pattern in _RESOLUTIONS if pattern.search(title)), Resolution.UNKNOWN)


def release_tags(title: str) -> tuple[ReleaseTag, ...]:
    return tuple(tag for tag, pattern in _RELEASE_TAGS if pattern.search(title))


def infohash_of(declared: str, link: str) -> str:
    """Infohash em hex minúsculo (o mesmo torrent em vários indexers dá o mesmo); "" se não se souber."""
    if re.fullmatch(r"[0-9a-fA-F]{40}", declared):
        return declared.lower()
    if not (match := _BTIH.search(link)):
        return ""
    value = match.group(1)
    return value.lower() if len(value) == 40 else base64.b32decode(value.upper()).hex()


@dataclass(frozen=True)
class Factor:
    label: str
    points: float


@dataclass(frozen=True)
class Rating:
    """A nota de um torrent e de onde vem; com `rejections` não serve para "melhor escolha"."""

    score: float = 0.0
    factors: tuple[Factor, ...] = ()
    rejections: tuple[str, ...] = ()


@dataclass(frozen=True)
class SearchResult:
    title: str
    tracker: str
    category: str
    size: int
    seeders: int
    peers: int
    published: str
    link: str
    details: str
    infohash: str
    resolution: Resolution
    tags: tuple[ReleaseTag, ...]
    rating: Rating = Rating()

    @classmethod
    def from_json(cls, item: dict[str, Any]) -> SearchResult:
        title = _str(item.get("Title"))
        link = _str(item.get("MagnetUri")) or _str(item.get("Link"))
        return cls(
            title=title,
            tracker=_str(item.get("Tracker")),
            category=_str(item.get("CategoryDesc")),
            size=_int(item.get("Size")),
            seeders=_int(item.get("Seeders")),
            peers=_int(item.get("Peers")),
            published=_str(item.get("PublishDate")),
            link=link,
            details=_str(item.get("Details")) or _str(item.get("Guid")),
            infohash=infohash_of(_str(item.get("InfoHash")), link),
            resolution=resolution_of(title),
            tags=release_tags(title),
        )


# do pior para o melhor; UNKNOWN fica de fora (não se sabe)
RESOLUTION_ORDER = (Resolution.SD, Resolution.HD, Resolution.FULL_HD, Resolution.UHD)
MIN_RELEASE_BYTES = 150 * 1024 * 1024


# cópias de disco inteiro: não são um vídeo que se abra ou arrume; e 3D não se vê num ecrã normal
_DISC = _token(r"br-?disk|bdmv|bd(?:25|50|66|100)|complete[ ._-](?:uhd[ ._-])?blu-?ray|dvd-?[59r]")
_STEREO = _token(r"3d|h-?sbs|h-?ou|half-(?:sbs|ou)")
# abaixo disto, o maior vídeo não é o que o nome diz (folgado: há episódios curtos em x265)
MIN_VIDEO = {Resolution.UHD: 300 * 1024**2, Resolution.FULL_HD: 60 * 1024**2, Resolution.HD: 30 * 1024**2}


def _rejections(result: SearchResult, prefs: SearchConfig) -> tuple[str, ...]:
    reasons = []
    if ReleaseTag.CAM in result.tags:
        reasons.append("gravado no cinema (CAM)")
    if _DISC.search(result.title):
        reasons.append("disco inteiro, não é um vídeo")
    if _STEREO.search(result.title):
        reasons.append("3D")
    if result.seeders < prefs.min_seeders:
        reasons.append(f"menos de {prefs.min_seeders} seeders")
    if result.size < (least := max(MIN_RELEASE_BYTES, MIN_VIDEO.get(result.resolution, 0))):
        reasons.append(f"pequeno demais (menos de {least // 1024**2} MB)")
    elif result.size > prefs.max_gb * GB:
        reasons.append(f"maior do que {prefs.max_gb:g} GB")
    return tuple(reasons)


def rate_release(result: SearchResult, prefs: SearchConfig) -> Rating:
    """Quanto vale um torrent para ver já: a resolução pedida, as tags preferidas e muitos seeders.

    Com motivos de rejeição não se recomenda, mas os fatores vão na mesma para a página explicar.
    """
    resolution = Factor("resolução desconhecida", 5.0)
    if result.resolution in RESOLUTION_ORDER and prefs.resolution in RESOLUTION_ORDER:
        steps = RESOLUTION_ORDER.index(result.resolution) - RESOLUTION_ORDER.index(prefs.resolution)
        # abaixo perde-se qualidade; acima ficam ficheiros enormes para o mesmo filme
        points = 40.0 - (18.0 * -steps if steps < 0 else 25.0 * steps)
        where = "a pedida" if steps == 0 else "abaixo da pedida" if steps < 0 else "acima da pedida"
        resolution = Factor(f"{result.resolution.value}, {where}", points)
    factors = [resolution]
    factors += [Factor(tag.value, 15.0) for tag in prefs.prefer if tag in result.tags]
    factors += [Factor(tag.value, -25.0) for tag in prefs.avoid if tag in result.tags]
    factors.append(
        Factor(f"{result.seeders} seeders", round(min(30.0, 10.0 * math.log10(result.seeders + 1)), 1))
    )
    return Rating(
        score=round(sum(factor.points for factor in factors), 1),
        factors=tuple(factors),
        rejections=_rejections(result, prefs),
    )


@dataclass(frozen=True)
class IndexerFailure:
    name: str
    error: str
    # falso = a culpa é do Jackett (API key recusada), não da fonte: não a põe em pausa
    indexer_fault: bool = True


@dataclass(frozen=True)
class SearchReply:
    results: list[SearchResult]
    failures: list[IndexerFailure]


def jackett_api_key(folder: Path = JACKETT_DIR) -> str:
    try:
        data = json.loads((folder / "ServerConfig.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError as error:
        raise AppError(HTTPStatus.SERVICE_UNAVAILABLE, "configuração do Jackett não encontrada") from error
    key = data.get("APIKey") if isinstance(data, dict) else None
    if not isinstance(key, str) or not key:
        raise AppError(HTTPStatus.SERVICE_UNAVAILABLE, "o Jackett não tem API key")
    return key


def indexers(folder: Path = JACKETT_DIR) -> list[str]:
    """Ids dos indexers configurados no Jackett (um .json por indexer)."""
    return sorted(path.stem for path in (folder / "Indexers").glob("*.json"))


def search(config: Config, query: str, category: Category, indexer: str) -> SearchReply:
    """Pesquisa num só indexer: a página pede-os em paralelo e mostra cada um quando chega."""
    if indexer not in indexers(config.jackett_dir):
        raise AppError(HTTPStatus.BAD_REQUEST, f"indexer desconhecido: {indexer}")
    params = [("apikey", jackett_api_key(config.jackett_dir)), ("Query", query)]
    if category is not Category.ALL:
        params.append(("Category[]", category.value))
    url = f"{config.jackett_url}/api/v2.0/indexers/{indexer}/results?{urllib.parse.urlencode(params)}"
    try:
        data = _json_object(_fetch(urllib.request.Request(url), timeout=SEARCH_TIMEOUT))
    except (AppError, urllib.error.HTTPError) as error:
        message = error.message if isinstance(error, AppError) else f"o Jackett deu {error.code}"
        refused = isinstance(error, urllib.error.HTTPError) and error.code in (401, 403)
        failure = IndexerFailure(name=indexer, error=message, indexer_fault=not refused)
        return SearchReply(results=[], failures=[failure])
    raw_results = data.get("Results", [])
    results = [SearchResult.from_json(item) for item in raw_results if isinstance(item, dict)]
    results = [
        replace(result, rating=rate_release(result, config.search)) for result in results if result.link
    ]
    results.sort(key=lambda result: result.seeders, reverse=True)
    failures = [
        IndexerFailure(name=_str(item.get("Name")), error=_str(item.get("Error")).split("\n", 1)[0][:200])
        for item in data.get("Indexers", [])
        if isinstance(item, dict) and item.get("Error")
    ]
    return SearchReply(results=results, failures=failures)


# ---------- pesquisa por temporada ----------


class ReleaseScope(enum.Enum):
    """O que um torrent traz da temporada procurada."""

    EPISODE = "episode"  # um episódio (ou uns poucos seguidos)
    SEASON = "season"  # a temporada inteira
    SEASONS = "seasons"  # várias temporadas ou a série toda, incluindo esta


# "S01-S03", "S01-03", "Seasons 1-3", "Temporadas 1 a 3"
_SEASON_SPAN = _token(
    r"s(\d{1,2})[ ._]?-[ ._]?s?(\d{1,2})"
    r"|(?:seasons?|temporadas?)[ ._-]?(\d{1,2})[ ._]?(?:-|to|a|&)[ ._]?(\d{1,2})"
)
# "S02E01-E03", "S02E01-03" (não "S02E05 - 720p")
_EPISODE_SPAN = re.compile(r"[Ss](\d{1,2})[ ._-]?[Ee](\d{1,3})-[Ee]?(\d{1,3})(?![\dpPiI])")
_COMPLETE_SERIES = _token(r"(?:the[ ._-])?complete[ ._-]series|all[ ._-]seasons|s[ée]rie[ ._-]completa")
# "The Office US" é "The Office"
_COUNTRY = frozenset({"us", "uk", "au", "nz", "ca"})
SEASON_SPAN_MAX = 40


@dataclass(frozen=True)
class SeriesRelease:
    scope: ReleaseScope
    first_episode: int  # 0 nos packs
    last_episode: int


@dataclass(frozen=True)
class SeriesHit:
    result: SearchResult
    scope: ReleaseScope
    first_episode: int
    last_episode: int


@dataclass(frozen=True)
class SeriesReply:
    hits: list[SeriesHit]
    failures: list[IndexerFailure]
    # pelo menos uma das pesquisas correu bem: a fonte está de pé
    answered: bool = True


def same_show(series: str, title: str) -> bool:
    if same_work(series, title):
        return True
    wanted, found = title_key(series), title_key(title)
    return bool(wanted) and found.startswith(wanted + " ") and found[len(wanted) + 1 :] in _COUNTRY


def series_release(title: str, series: str, season: int) -> SeriesRelease | None:
    """O que o release `title` traz da temporada `season` de `series`; None se for de outra coisa."""
    span = _SEASON_SPAN.search(title)
    complete = _COMPLETE_SERIES.search(title)
    full = guess_video(title)
    cut = min((match.start() for match in (span, complete) if match), default=len(title))
    name = guess_video(title[:cut]).title if cut < len(title) else full.title
    if not same_show(series, name):
        return None
    if span:
        first, last = sorted((int(span.group(1) or span.group(3)), int(span.group(2) or span.group(4))))
        return SeriesRelease(ReleaseScope.SEASONS, 0, 0) if first <= season <= last else None
    if complete and full.season is None:
        return SeriesRelease(ReleaseScope.SEASONS, 0, 0)
    if full.season != season:
        return None
    if full.episode is None:
        return SeriesRelease(ReleaseScope.SEASON, 0, 0)
    last = full.episode
    if (match := _EPISODE_SPAN.search(title)) and int(match.group(1)) == season:
        end = int(match.group(3))
        if full.episode < end <= full.episode + SEASON_SPAN_MAX:
            last = end
    return SeriesRelease(ReleaseScope.EPISODE, full.episode, last)


def series_queries(series: str, season: int, episode: int | None) -> list[str]:
    """As pesquisas a fazer: alguns indexers (TPB) só dão packs com "S02", por isso vai também o nome."""
    # "Grey's" → "Greys", "S.H.I.E.L.D." → "SHIELD"
    name = re.sub(r"(?<=\b[^\W\d_])\.(?=[^\W\d_]\b)", "", re.sub(r"['\u2019]", "", series))
    name = re.sub(r"[^\w\s&-]+", " ", name)
    name = " ".join(name.split())
    if episode is not None:
        return [f"{name} S{season:02d}E{episode:02d}", f"{name} S{season:02d}"]
    return [f"{name} S{season:02d}", name]


def search_series(config: Config, series: str, season: int, episode: int | None, indexer: str) -> SeriesReply:
    """As pesquisas de uma temporada (ou episódio) num indexer, só com o que é dessa temporada."""
    queries = series_queries(series, season, episode)
    with ThreadPoolExecutor(max_workers=len(queries)) as pool:
        replies = list(pool.map(lambda query: search(config, query, Category.TV, indexer), queries))
    hits: dict[str, SeriesHit] = {}
    for result in (result for reply in replies for result in reply.results):
        release = series_release(result.title, series, season)
        if release is None:
            continue
        if (
            episode is not None
            and release.scope is ReleaseScope.EPISODE
            and not release.first_episode <= episode <= release.last_episode
        ):
            continue
        key = result.infohash or result.link
        if key not in hits or result.seeders > hits[key].result.seeders:
            hits[key] = SeriesHit(result, release.scope, release.first_episode, release.last_episode)
    failures = {failure.name: failure for reply in replies for failure in reply.failures}
    ranked = sorted(hits.values(), key=lambda hit: hit.result.seeders, reverse=True)
    answered = any(not reply.failures for reply in replies)
    return SeriesReply(hits=ranked, failures=list(failures.values()), answered=answered)


# ---------- qBittorrent ----------


@dataclass(frozen=True)
class Torrent:
    hash: str
    name: str
    progress: float
    state: str
    size: int
    download_speed: int
    upload_speed: int
    eta: int
    seeders: int
    save_path: str
    content_path: str
    peers: int = 0
    # segundos desde 1970; completion_on fica a 0 (ou negativo) enquanto não acaba
    added_on: int = 0
    completion_on: int = 0
    tags: tuple[str, ...] = ()
    amount_left: int = 0  # bytes por descarregar (só os ficheiros escolhidos)

    @classmethod
    def from_json(cls, item: dict[str, Any]) -> Torrent:
        return cls(
            hash=_str(item.get("hash")),
            name=_str(item.get("name")),
            progress=_float(item.get("progress")),
            state=_str(item.get("state")),
            size=_int(item.get("size")),
            download_speed=_int(item.get("dlspeed")),
            upload_speed=_int(item.get("upspeed")),
            eta=_int(item.get("eta")),
            seeders=_int(item.get("num_seeds")),
            save_path=_str(item.get("save_path")),
            content_path=_str(item.get("content_path")),
            peers=_int(item.get("num_leechs")),
            added_on=_int(item.get("added_on")),
            completion_on=_int(item.get("completion_on")),
            tags=tuple(tag.strip() for tag in _str(item.get("tags")).split(",") if tag.strip()),
            amount_left=_int(item.get("amount_left")),
        )


@dataclass(frozen=True)
class TorrentFile:
    index: int
    name: str
    size: int
    progress: float
    # falso = o qBittorrent não o descarrega (prioridade 0)
    wanted: bool = True

    @classmethod
    def from_json(cls, item: dict[str, Any]) -> TorrentFile:
        return cls(
            index=_int(item.get("index")),
            name=_str(item.get("name")),
            size=_int(item.get("size")),
            progress=_float(item.get("progress")),
            wanted=item.get("priority") != 0,
        )


class Qbit:
    def __init__(self, config: QbitConfig) -> None:
        self._config = config
        self._lock = threading.Lock()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def _login(self) -> None:
        body = urllib.parse.urlencode({"username": self._config.username, "password": self._config.password})
        request = urllib.request.Request(f"{self._config.url}/api/v2/auth/login", data=body.encode())
        request.add_header("Referer", self._config.url)
        try:
            reply = _fetch(request, self._opener)
        except urllib.error.HTTPError as error:
            raise AppError(HTTPStatus.BAD_GATEWAY, f"o qBittorrent recusou o login ({error.code})") from error
        if reply.strip() == b"Fails.":
            raise AppError(HTTPStatus.BAD_GATEWAY, "user/password do qBittorrent errados (ver app.toml)")

    def _call(self, path: str, form: dict[str, str] | None = None) -> bytes:
        url = f"{self._config.url}/api/v2/{path}"
        with self._lock:
            for attempt in (1, 2):
                data = urllib.parse.urlencode(form).encode() if form is not None else None
                request = urllib.request.Request(url, data=data)
                request.add_header("Referer", self._config.url)
                try:
                    return _fetch(request, self._opener)
                except urllib.error.HTTPError as error:
                    if error.code in (401, 403) and attempt == 1:
                        self._login()
                        continue
                    raise AppError(HTTPStatus.BAD_GATEWAY, f"qBittorrent: {path} deu {error.code}") from error
        raise AssertionError("inalcançável")

    def _here(self, torrent: Torrent) -> Torrent:
        paths = self._config.paths
        if not paths.active:
            return torrent
        return replace(
            torrent,
            save_path=paths.to_host(torrent.save_path),
            content_path=paths.to_host(torrent.content_path),
        )

    def add(self, link: str) -> None:
        """Entra parado e etiquetado: só arranca depois de o Guard ver a lista de ficheiros."""
        link = jackett_link_for_qbit(link, self._config.jackett_url)
        form = {"urls": link, "stopped": "true", "stopCondition": "MetadataReceived", "tags": TAG_CHECKING}
        reply = self._call("torrents/add", form)
        if reply.strip() == b"Fails.":
            raise AppError(HTTPStatus.BAD_GATEWAY, "o qBittorrent não aceitou este torrent")

    def torrents(self) -> list[Torrent]:
        return [
            self._here(Torrent.from_json(item))
            for item in _json_list(self._call("torrents/info?sort=added_on&reverse=true"))
        ]

    def torrent(self, torrent_hash: str) -> Torrent:
        query = urllib.parse.urlencode({"hashes": torrent_hash})
        found = _json_list(self._call(f"torrents/info?{query}"))
        if not found:
            raise AppError(HTTPStatus.NOT_FOUND, "torrent não encontrado")
        return self._here(Torrent.from_json(found[0]))

    def files(self, torrent_hash: str) -> list[TorrentFile]:
        query = urllib.parse.urlencode({"hash": torrent_hash})
        return [TorrentFile.from_json(item) for item in _json_list(self._call(f"torrents/files?{query}"))]

    def act(self, torrent_hash: str, action: TorrentAction, *, delete_files: bool = False) -> None:
        form = {"hashes": torrent_hash}
        if action is TorrentAction.DELETE:
            form["deleteFiles"] = "true" if delete_files else "false"
        self._call(f"torrents/{action.value}", form)

    def transfer(self) -> Transfer:
        info = _json_object(self._call("transfer/info"))
        return Transfer(
            connection=Connection(_str(info.get("connection_status"))), dht_nodes=_int(info.get("dht_nodes"))
        )

    def default_save_path(self) -> Path:
        return Path(self._config.paths.to_host(self._call("app/defaultSavePath").decode().strip()))

    def rename_file(self, torrent_hash: str, old_path: str, new_path: str) -> None:
        self._call("torrents/renameFile", {"hash": torrent_hash, "oldPath": old_path, "newPath": new_path})

    def set_location(self, torrent_hash: str, location: Path) -> None:
        where = self._config.paths.to_container(location)
        self._call("torrents/setLocation", {"hashes": torrent_hash, "location": where})

    def add_tag(self, torrent_hash: str, tag: str) -> None:
        self._call("torrents/addTags", {"hashes": torrent_hash, "tags": tag})

    def remove_tag(self, torrent_hash: str, tag: str) -> None:
        self._call("torrents/removeTags", {"hashes": torrent_hash, "tags": tag})

    def want_files(self, torrent_hash: str, indexes: tuple[int, ...], wanted: bool) -> None:
        ids = "|".join(str(index) for index in indexes)
        self._call("torrents/filePrio", {"hash": torrent_hash, "id": ids, "priority": "1" if wanted else "0"})

    def exclude_names(self, patterns: tuple[str, ...]) -> None:
        """Liga os "Excluded file names" do qBittorrent, sem perder os que já lá estavam."""
        preferences = _json_object(self._call("app/preferences"))
        # desligada, a lista antiga não valia: não a ressuscitar
        enabled = preferences.get("excluded_file_names_enabled") is True
        current = _str(preferences.get("excluded_file_names")).splitlines() if enabled else []
        names = list(dict.fromkeys([*(line.strip() for line in current if line.strip()), *patterns]))
        if names != current:
            self.set_preferences(
                {"excluded_file_names_enabled": True, "excluded_file_names": "\n".join(names)}
            )

    def set_preferences(self, preferences: dict[str, object]) -> None:
        self._call("app/setPreferences", {"json": json.dumps(preferences)})


# ---------- vídeos e legendas ----------

_EPISODE = re.compile(r"[Ss](\d{1,2})[ ._-]?[Ee](\d{1,3})|(?<!\d)(\d{1,2})x(\d{2,3})(?!\d)")
# pack de uma temporada: "S01", "Season 1", "Temporada 1"
_SEASON = _token(r"s(\d{1,2})|(?:season|temporada)[ ._-]?(\d{1,2})")
# anime com episódio absoluto: "[Grupo] Série - 05 (1080p)"
_ABSOLUTE = re.compile(r"\s-\s(?!(?:19|20)\d\d\b)(\d{1,4})(?:v\d)?(?=\s|$)")
# onde o título acaba quando não há ano nem episódio
_JUNK = _token(
    r"2160p|1080[pi]|720p|480p|4k|uhd|web[ .-]?(?:dl|rip)|blu-?ray|brrip|bdrip|hdtv|dvdrip"
    r"|x\.?26[45]|h\.?26[45]|hevc|remux|complete|multi"
)
_YEAR = re.compile(r"(?<![\d])(19\d{2}|20\d{2})(?![\d])")
_TAG = re.compile(r"^\s*[\[(][^\])]*[\])]\s*")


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
    elif match := _SEASON.search(stem):
        season = int(match.group(1) or match.group(2))
        cuts.append(match.start())
    elif match := _ABSOLUTE.search(stem):
        episode = int(match.group(1))
        cuts.append(match.start())
    if match := _JUNK.search(stem):
        cuts.append(match.start())
    # o último ano antes do episódio, nunca no início (ex.: "Blade Runner 2049 2017" fica com 2017)
    years = [match for match in _YEAR.finditer(stem) if 0 < match.start() < min(cuts)]
    year = int(years[-1].group(1)) if years else None
    if years:
        cuts.append(years[-1].start())
    title = re.sub(r"[._]+", " ", stem[: min(cuts)])
    title = re.sub(r"\s+", " ", title).strip(" -([")
    return VideoGuess(title=title or stem, year=year, season=season, episode=episode)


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


@dataclass(frozen=True)
class Video:
    index: int
    name: str
    size: int
    complete: bool
    guess: VideoGuess
    subtitles: list[str]
    synced: list[str]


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


@dataclass(frozen=True)
class VideoTarget:
    """Um vídeo de um torrent (pode estar a meio) ou da biblioteca (sempre inteiro)."""

    path: Path
    complete: bool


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
            title = _str(details.get("movie_name")) or _str(details.get("title"))
            work = _str(details.get("parent_title")) or _str(details.get("title"))
        file_id = _int(files[0].get("file_id"))
        if not file_id:
            return None
        return cls(
            provider=SubtitleProvider.OPENSUBTITLES,
            file_id=str(file_id),
            language=_str(attributes.get("language")),
            release=_str(attributes.get("release")),
            downloads=_int(attributes.get("download_count")),
            hash_match=attributes.get("moviehash_match") is True,
            hearing_impaired=attributes.get("hearing_impaired") is True,
            title=title,
            work=work,
        )

    @classmethod
    def from_subdl(cls, item: dict[str, Any]) -> Subtitle | None:
        link = _str(item.get("url"))
        if not SUBDL_LINK.fullmatch(link):
            return None
        code = _str(item.get("language")).upper()
        return cls(
            provider=SubtitleProvider.SUBDL,
            file_id=link,
            language=SUBDL_NAMES.get(code, code.lower()),
            release=_str(item.get("release_name")) or _str(item.get("name")),
            downloads=0,
            hash_match=False,
            hearing_impaired=item.get("hi") is True,
            title=_str(item.get("name")),
        )


def title_key(title: str) -> str:
    """Um título comparável: sem acentos, pontuação, maiúsculas nem "The" no início."""
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    words = re.sub(r"[^a-z0-9]+", " ", plain.replace("'", "").replace("&", " and ")).split()
    if words and words[0] in ("the", "a", "an"):
        words = words[1:]
    return " ".join(words)


def same_work(work: str, title: str) -> bool:
    return bool(work) and title_key(work) == title_key(title)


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
class SyncJob:
    subtitle: str
    state: SyncState
    message: str


def ffsubsync_path() -> str:
    """O serviço não tem ~/.local/bin no PATH; o ffsubsync vem do `uv tool install ffsubsync`."""
    found = program("ffsubsync") or next(
        (str(path) for name in ("ffsubsync", "ffsubsync.exe") if (path := tool_bin() / name).is_file()), ""
    )
    if not found:
        raise AppError(HTTPStatus.NOT_FOUND, "o ffsubsync não está instalado (uv tool install ffsubsync)")
    return str(found)


def sync_summary(output: str) -> str:
    offset = re.search(r"offset seconds:\s*(-?[\d.]+)", output)
    scale = re.search(r"framerate scale factor:\s*([\d.]+)", output)
    parts = []
    if offset:
        parts.append(f"atraso {float(offset.group(1)):+.1f} s")
    if scale and abs(float(scale.group(1)) - 1.0) > 0.0005:
        parts.append(f"velocidade x{float(scale.group(1)):.3f}")
    return ", ".join(parts) or "já estava certa"


def sync_failure(output: str) -> str:
    errors = [
        line.strip() for line in output.splitlines() if re.search(r"error|exception", line, re.IGNORECASE)
    ]
    if errors:
        return f"o ffsubsync falhou: {errors[-1][:200]}"
    return "o ffsubsync não conseguiu ler a legenda (vazia ou num formato estranho?)"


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


class OpenSubtitles:
    def __init__(self, config: SubtitlesConfig) -> None:
        self._config = config
        self._lock = threading.Lock()
        self._token = ""
        self._base = OPENSUBTITLES_API

    def _request(self, url: str, payload: dict[str, Any] | None = None, auth: bool = False) -> dict[str, Any]:
        if not self._config.configured:
            raise AppError(
                HTTPStatus.PRECONDITION_FAILED, f"falta configurar o OpenSubtitles em {CONFIG_PATH}"
            )
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(url, data=data)
        request.add_header("Api-Key", self._config.api_key)
        request.add_header("User-Agent", USER_AGENT)
        request.add_header("Accept", "application/json")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if auth:
            request.add_header("Authorization", f"Bearer {self._token}")
        try:
            return _json_object(_fetch(request))
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")[:300]
            if error.code == 406 or ("download" in url and error.code == 429):
                raise AppError(
                    HTTPStatus.TOO_MANY_REQUESTS, "acabaram os downloads de legendas de hoje"
                ) from error
            raise AppError(HTTPStatus.BAD_GATEWAY, f"OpenSubtitles deu {error.code}: {detail}") from error

    def _login(self) -> None:
        reply = self._request(
            f"{OPENSUBTITLES_API}/login",
            {"username": self._config.username, "password": self._config.password},
        )
        self._token = _str(reply.get("token"))
        base = _str(reply.get("base_url"))
        self._base = f"https://{base}/api/v1" if base else OPENSUBTITLES_API
        if not self._token:
            raise AppError(HTTPStatus.BAD_GATEWAY, "o OpenSubtitles não devolveu token (user/password?)")

    def _get(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        # a API pede parâmetros ordenados e em minúsculas (senão redireciona)
        return self._request(f"{OPENSUBTITLES_API}/{path}?{urllib.parse.urlencode(sorted(params.items()))}")

    def _movie(self, guess: VideoGuess) -> int | None:
        """O id do filme com este título (o ano do ficheiro pode diferir 1 do da base)."""
        reply = self._get("features", {"query": guess.title.lower(), "type": "movie"})
        found: list[tuple[int, int]] = []
        for item in reply.get("data", []):
            attributes = item.get("attributes") if isinstance(item, dict) else None
            if not isinstance(attributes, dict) or not same_work(_str(attributes.get("title")), guess.title):
                continue
            # o /features devolve números como texto
            feature = _digits(attributes.get("feature_id"))
            year = _digits(attributes.get("year"))
            gap = abs(year - guess.year) if guess.year is not None and year else 0
            if feature and gap <= 1:
                found.append((gap, feature))
        found.sort()
        # sem ano, dois filmes com o mesmo nome (remakes) não se distinguem
        if not found or (len(found) > 1 and found[0][0] == found[1][0]):
            return None
        return found[0][1]

    def search(self, guess: VideoGuess, file_hash: str | None) -> list[Subtitle]:
        params: dict[str, str] = {"languages": ",".join(sorted(self._config.languages))}
        if file_hash:
            params["moviehash"] = file_hash
        if guess.season is not None and guess.episode is not None:
            params["season_number"] = str(guess.season)
            params["episode_number"] = str(guess.episode)
            params["type"] = "episode"
        # séries têm muitas vezes o mesmo nome e os ficheiros não trazem o ano: por texto + filtro
        movie = None if guess.is_series else self._movie(guess)
        if movie is not None:
            params["id"] = str(movie)
        else:
            # a pesquisa por texto é difusa ("return", "to"…): o filtro abaixo tira o que não é da obra
            params["query"] = guess.title.lower()
            if not guess.is_series and guess.year is not None:
                params["year"] = str(guess.year)
        reply = self._get("subtitles", params)
        found = [Subtitle.from_json(item) for item in reply.get("data", []) if isinstance(item, dict)]
        # nem o hash salva uma legenda de outra obra (há hashes iguais em ficheiros diferentes)
        return [s for s in found if s is not None and same_work(s.work, guess.title)]

    def download(self, file_id: int) -> tuple[bytes, str, int]:
        if file_id <= 0:
            raise AppError(HTTPStatus.BAD_REQUEST, "file_id inválido")
        with self._lock:
            if not self._config.has_account:
                reply = self._request(f"{self._base}/download", {"file_id": file_id})
            else:
                if not self._token:
                    self._login()
                try:
                    reply = self._request(f"{self._base}/download", {"file_id": file_id}, auth=True)
                except AppError as error:
                    if error.status is not HTTPStatus.BAD_GATEWAY:
                        raise
                    self._login()
                    reply = self._request(f"{self._base}/download", {"file_id": file_id}, auth=True)
        link = _str(reply.get("link"))
        if not link:
            raise AppError(
                HTTPStatus.BAD_GATEWAY, _str(reply.get("message")) or "o OpenSubtitles não deu link"
            )
        body = _fetch(urllib.request.Request(link, headers={"User-Agent": USER_AGENT}))
        return body, _str(reply.get("file_name")), _int(reply.get("remaining"))


SUBDL_LINK = re.compile(r"/subtitle/[\w.-]+\.zip")


class SubDL:
    """Segunda fonte de legendas (subdl.com). A pesquisa pede chave; o zip descarrega-se sem ela."""

    def __init__(self, config: SubtitlesConfig) -> None:
        self._config = config

    @property
    def configured(self) -> bool:
        return bool(self._config.subdl_key)

    def search(self, guess: VideoGuess) -> list[Subtitle]:
        if not self.configured:
            return []
        codes = [SUBDL_LANGUAGES[lang] for lang in self._config.languages if lang in SUBDL_LANGUAGES]
        params: dict[str, str] = {
            "api_key": self._config.subdl_key,
            "film_name": guess.title,
            "languages": ",".join(codes) or "EN",
            "subs_per_page": "30",
            "releases": "1",
        }
        if guess.season is not None and guess.episode is not None:
            params |= {
                "type": "tv",
                "season_number": str(guess.season),
                "episode_number": str(guess.episode),
            }
        else:
            params["type"] = "movie"
            if guess.year is not None:
                params["year"] = str(guess.year)
        request = urllib.request.Request(
            f"{SUBDL_API}?{urllib.parse.urlencode(params)}", headers={"User-Agent": USER_AGENT}
        )
        try:
            reply = _json_object(_fetch(request))
        except urllib.error.HTTPError as error:
            reply = _subdl_error(error)
        if reply.get("status") is False:
            reason = _str(reply.get("error"))
            if reason in ("daily_limit", "api_download_limit_exceeded", "rate_limit"):
                raise AppError(HTTPStatus.TOO_MANY_REQUESTS, "SubDL: acabaram as pesquisas de hoje")
            if reason == "not_authorized":
                raise AppError(HTTPStatus.PRECONDITION_FAILED, "SubDL: a chave não foi aceite")
            raise AppError(HTTPStatus.BAD_GATEWAY, f"SubDL: {reason or 'recusou a pesquisa'}")
        found = [Subtitle.from_subdl(item) for item in reply.get("subtitles", []) if isinstance(item, dict)]
        return [subtitle for subtitle in found if subtitle is not None]

    def download(self, link: str, guess: VideoGuess) -> tuple[bytes, str]:
        if not SUBDL_LINK.fullmatch(link):
            raise AppError(HTTPStatus.BAD_REQUEST, "link do SubDL inválido")
        request = urllib.request.Request(f"{SUBDL_DOWNLOADS}{link}", headers={"User-Agent": USER_AGENT})
        try:
            archive = _fetch(request)
        except urllib.error.HTTPError as error:
            raise AppError(HTTPStatus.BAD_GATEWAY, f"SubDL deu {error.code} no download") from error
        return pick_from_zip(archive, guess)


def _subdl_error(error: urllib.error.HTTPError) -> dict[str, Any]:
    """O SubDL responde com JSON também nos erros ({"status": false, "error": ...})."""
    try:
        return _json_object(error.read())
    except (ValueError, AppError):
        raise AppError(HTTPStatus.BAD_GATEWAY, f"SubDL deu {error.code}") from error


def pick_from_zip(archive: bytes, guess: VideoGuess) -> tuple[bytes, str]:
    """A legenda certa de um zip do SubDL: o episódio pedido num pack, senão a maior."""
    import io

    try:
        bundle = zipfile.ZipFile(io.BytesIO(archive))
    except zipfile.BadZipFile as error:
        raise AppError(HTTPStatus.BAD_GATEWAY, "o SubDL não devolveu um zip") from error
    with bundle:
        members = [
            info
            for info in bundle.infolist()
            if not info.is_dir()
            and PurePosixPath(info.filename).suffix.lower() in SUBTITLE_EXTENSIONS
            and info.file_size <= SUBTITLE_MAX_BYTES
        ]
        if guess.season is not None and guess.episode is not None:
            episode = re.compile(
                rf"(?<!\d)(s0*{guess.season}\W?e0*{guess.episode}|0*{guess.season}x0*{guess.episode})(?!\d)",
                re.IGNORECASE,
            )
            matching = [info for info in members if episode.search(PurePosixPath(info.filename).name)]
            members = matching or (members if len(members) == 1 else [])
        if not members:
            raise AppError(HTTPStatus.NOT_FOUND, "o zip do SubDL não tem a legenda deste vídeo")
        chosen = max(members, key=lambda info: info.file_size)
        body = bundle.read(chosen)
    if len(body) > SUBTITLE_MAX_BYTES:
        raise AppError(HTTPStatus.BAD_GATEWAY, "legenda grande demais")
    return body, PurePosixPath(chosen.filename).name


# ---------- faixas de legendas dentro do vídeo ----------


@dataclass(frozen=True)
class EmbeddedTrack:
    stream: int
    codec: str
    language: str
    title: str
    text: bool
    forced: bool
    hearing_impaired: bool


def embedded_tracks(video: Path) -> list[EmbeddedTrack]:
    if program("ffprobe") is None:
        raise AppError(HTTPStatus.NOT_FOUND, "o ffprobe (ffmpeg) não está instalado")
    try:
        result = run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "s",
                "-of",
                "json",
                "-show_entries",
                "stream=index,codec_name:stream_tags=language,title:stream_disposition=forced,hearing_impaired",
                str(video),
            ],
            capture_output=True,
            timeout=60,
            check=True,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise AppError(HTTPStatus.BAD_GATEWAY, "o ffprobe não conseguiu ler o vídeo") from error
    tracks = []
    for stream in _json_object(result.stdout).get("streams", []):
        if not isinstance(stream, dict):
            continue
        raw_tags, raw_disposition = stream.get("tags"), stream.get("disposition")
        tags: dict[str, Any] = raw_tags if isinstance(raw_tags, dict) else {}
        disposition: dict[str, Any] = raw_disposition if isinstance(raw_disposition, dict) else {}
        codec = _str(stream.get("codec_name"))
        tracks.append(
            EmbeddedTrack(
                stream=_int(stream.get("index")),
                codec=codec,
                language=_str(tags.get("language")),
                title=_str(tags.get("title")),
                text=codec in TEXT_SUBTITLE_CODECS,
                forced=disposition.get("forced") == 1,
                hearing_impaired=disposition.get("hearing_impaired") == 1,
            )
        )
    return tracks


def extracted_name(video: Path, track: EmbeddedTrack) -> Path:
    """Filme.en.srt; se já existir (outra faixa na mesma língua), Filme.en.<faixa>.srt."""
    language = TRACK_LANGUAGES.get(track.language.lower(), "")
    if not language and re.fullmatch(r"[a-z]{2}", track.language.lower()):
        language = track.language.lower()
    tag = language or "und"
    if track.forced:
        tag += ".forced"
    extension = TEXT_SUBTITLE_CODECS[track.codec]
    for name in (f"{video.stem}.{tag}{extension}", f"{video.stem}.{tag}.{track.stream}{extension}"):
        if not (video.parent / name).exists():
            return video.parent / name
    raise AppError(HTTPStatus.CONFLICT, "essa faixa já foi extraída")


def extract_track(video: Path, track: EmbeddedTrack, destination: Path) -> None:
    """Tira a faixa do vídeo com o ffmpeg (sem API). Escreve num temporário e só depois muda o nome."""
    if not track.text:
        raise AppError(HTTPStatus.BAD_REQUEST, f"a faixa {track.codec} é imagem, não dá para passar a texto")
    if program("ffmpeg") is None:
        raise AppError(HTTPStatus.NOT_FOUND, "o ffmpeg não está instalado")
    with tempfile.TemporaryDirectory(prefix="torstack-extract-") as folder:
        output = Path(folder) / f"out{destination.suffix}"
        try:
            result = run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    str(video),
                    "-map",
                    f"0:{track.stream}",
                    str(output),
                ],
                low_priority=True,
                capture_output=True,
                text=True,
                timeout=EXTRACT_TIMEOUT,
            )
        except subprocess.TimeoutExpired as error:
            raise AppError(HTTPStatus.GATEWAY_TIMEOUT, "o ffmpeg demorou demasiado") from error
        if result.returncode != 0 or not output.exists() or output.stat().st_size == 0:
            detail = result.stderr.strip().splitlines()[-1:] or ["sem texto"]
            raise AppError(HTTPStatus.BAD_GATEWAY, f"o ffmpeg falhou: {detail[0][:200]}")
        if destination.exists():
            raise AppError(HTTPStatus.CONFLICT, "essa legenda já existe")
        shutil.move(output, destination)


def subtitle_path(video: Path, language: str, file_name: str) -> Path:
    extension = Path(file_name).suffix.lower() or ".srt"
    if extension not in SUBTITLE_EXTENSIONS:
        extension = ".srt"
    return video.with_name(f"{video.stem}.{language}{extension}")


# ---------- legendas automáticas (quando um download acaba) ----------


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


_BRAZIL = _token(r"bra[sz]il(?:ian|eiro)?|pt[ ._-]?br")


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


# ---------- vistos e "Continuar a ver" ----------


class WatchSource(enum.Enum):
    MPV = "mpv"  # o torstack-watch.lua, quando o vídeo fecha
    MANUAL = "manual"  # "Marcar visto" / "Marcar por ver"
    MOVED = "moved"  # a arrumação mudou o vídeo de sítio: o estado vai com ele


@dataclass(frozen=True)
class WatchEvent:
    """Uma linha do watch.jsonl (só se acrescenta; o estado é a soma das linhas)."""

    source: WatchSource
    path: str
    at: float
    position: float = 0.0
    duration: float = 0.0
    eof: bool = False
    watched: bool = False
    moved_from: str = ""

    @classmethod
    def from_json(cls, item: dict[str, Any]) -> WatchEvent | None:
        try:
            source = WatchSource(_str(item.get("source")))
        except ValueError:
            return None
        path = _str(item.get("path"))
        if not path:
            return None
        return cls(
            source=source,
            path=path,
            at=_float(item.get("at")),
            position=max(0.0, _float(item.get("position"))),
            duration=max(0.0, _float(item.get("duration"))),
            eof=item.get("eof") is True,
            watched=item.get("watched") is True,
            moved_from=_str(item.get("moved_from")),
        )

    def to_json(self) -> dict[str, object]:
        data: dict[str, object] = asdict(self)
        data["source"] = self.source.value
        return data


@dataclass(frozen=True)
class WatchState:
    watched: bool = False
    # onde ficou (0 = do início); um visto que se volta a ver a meio guarda a posição e continua visto
    position: float = 0.0
    duration: float = 0.0
    at: float = 0.0


def fold_watch(events: list[WatchEvent]) -> dict[str, WatchState]:
    """O estado de cada vídeo, pela ordem das linhas."""
    states: dict[str, WatchState] = {}
    for event in events:
        before = states.get(event.path, WatchState())
        match event.source:
            case WatchSource.MOVED:
                if moved := states.pop(event.moved_from, None):
                    states[event.path] = moved
            case WatchSource.MANUAL:
                states[event.path] = WatchState(watched=event.watched, duration=before.duration, at=event.at)
            case WatchSource.MPV:
                duration = event.duration or before.duration
                ended = event.eof or (duration > 0 and event.position >= duration * WATCHED_SHARE)
                states[event.path] = WatchState(
                    watched=before.watched or ended,
                    position=0.0 if ended else event.position,
                    duration=duration,
                    at=event.at,
                )
    return states


class WatchLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()

    def append(self, event: WatchEvent) -> None:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event.to_json(), ensure_ascii=False) + "\n")

    def states(self) -> dict[str, WatchState]:
        try:
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        except FileNotFoundError:
            return {}
        events: list[WatchEvent] = []
        for line in lines:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue  # uma linha cortada (o mpv morreu a meio) não estraga as outras
            if isinstance(item, dict) and (event := WatchEvent.from_json(item)):
                events.append(event)
        return fold_watch(events)


# ---------- biblioteca ----------

# ficheiros que não podem ir para nomes de pastas/ficheiros
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_SAMPLE = _token(r"sample")
# vídeos maiores do que isto contam como filmes (um pack com vários fica por arrumar)
FEATURE_SIZE = 300 * 1024 * 1024
MOVE_WAIT = 120


def clean_name(text: str) -> str:
    text = _UNSAFE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    return text.title() if text.islower() else text


@dataclass(frozen=True)
class Rename:
    old: str
    new: str


@dataclass(frozen=True)
class Placement:
    kind: MediaKind
    title: str
    location: Path
    renames: tuple[Rename, ...]


class NotPlaced(Exception):
    """O torrent fica onde está; a mensagem diz porquê."""


def _is_video(name: str) -> bool:
    return PurePosixPath(name).suffix.lower() in VIDEO_EXTENSIONS


def _without_root(name: str) -> str:
    parts = PurePosixPath(name).parts
    return str(PurePosixPath(*parts[1:])) if len(parts) > 1 else name


def _episode_name(series: str, guess: VideoGuess) -> str:
    if guess.season is not None and guess.episode is not None:
        return f"Temporada {guess.season}/{series} - S{guess.season:02d}E{guess.episode:02d}"
    return f"{series} - {guess.episode:02d}"


def without_group(file_name: str, torrent_name: str) -> str:
    """Tira o grupo do início do nome ("classicalhd-sintel.2010.mkv"), se o torrent acabar nele."""
    path = PurePosixPath(file_name)
    _, dash, group = torrent_name.rpartition("-")
    group = re.sub(r"\[[^\]]*\]$", "", group).strip()  # "-GRUPO[rarbg]"
    prefix = f"{group}-".lower()
    if not dash or not group or " " in group or not path.name.lower().startswith(prefix):
        return file_name
    rest = path.name[len(prefix) :]
    return file_name if not rest or rest.startswith(".") else str(path.with_name(rest))


def check_files(torrent_name: str, files: list[TorrentFile]) -> Verdict:
    guess = guess_video(torrent_name)
    resolution = resolution_of(torrent_name)
    claims = (
        resolution is not Resolution.UNKNOWN
        or guess.is_series
        or guess.year is not None
        or _JUNK.search(torrent_name) is not None
        or any(_is_video(item.name) for item in files)
    )
    return triage(files, claims_video=claims, videos=VIDEO_EXTENSIONS, min_video=MIN_VIDEO.get(resolution, 0))


def plan_placement(torrent_name: str, files: list[TorrentFile], library: LibraryConfig) -> Placement:
    """Para onde vai um torrent acabado e como se chamam os ficheiros lá (caminhos relativos)."""
    videos = [f for f in files if _is_video(f.name) and not _SAMPLE.search(PurePosixPath(f.name).name)]
    if not videos:
        raise NotPlaced("não tem vídeos")
    by_torrent = guess_video(torrent_name)
    episodes = {f.name: guess_video(without_group(f.name, torrent_name)) for f in videos}
    episodes = {name: guess for name, guess in episodes.items() if guess.episode is not None}
    stems: dict[str, str] = {}  # caminho antigo sem extensão -> novo
    if episodes:
        kind = MediaKind.SERIES
        first = next(iter(episodes.values()))
        # o nome do torrent costuma ter as maiúsculas certas; o do ficheiro serve para o anime solto
        title = clean_name((by_torrent.title if by_torrent.is_series else "") or first.title)
        location = library.series / title
        seasons = {guess.season for guess in episodes.values()}
        base = f"Temporada {seasons.pop()}" if len(seasons) == 1 and None not in seasons else ""
        for name, guess in episodes.items():
            stems[str(PurePosixPath(name).with_suffix(""))] = _episode_name(title, guess)
    else:
        if by_torrent.is_series:
            raise NotPlaced("parece uma série mas não percebi os episódios")
        features = [f for f in videos if f.size >= FEATURE_SIZE]
        if len(features) > 1:
            raise NotPlaced("tem vários filmes")
        main = max(videos, key=lambda f: f.size)
        guess = guess_video(without_group(main.name, torrent_name))
        kind = MediaKind.MOVIE
        name = clean_name(guess.title or by_torrent.title)
        year = guess.year or by_torrent.year
        title = f"{name} ({year})" if year else name
        location = library.movies
        base = title
        stems[str(PurePosixPath(main.name).with_suffix(""))] = f"{title}/{title}"
    renames = []
    for item in files:
        path = PurePosixPath(item.name)
        new = ""
        for old_stem, new_stem in stems.items():
            # o vídeo e as legendas com o mesmo nome (Filme.mkv, Filme.en.srt)
            if item.name.startswith(old_stem) and (
                str(path.with_suffix("")) == old_stem
                or (path.suffix.lower() in SUBTITLE_EXTENSIONS and item.name[len(old_stem)] == ".")
            ):
                new = new_stem + item.name[len(old_stem) :]
                break
        if not new:
            rest = _without_root(item.name)
            new = f"{base}/{rest}" if base else item.name
        renames.append(Rename(old=item.name, new=new))
    return Placement(kind=kind, title=title, location=location, renames=tuple(renames))


def launch(argv: list[str]) -> None:
    """Abre um programa gráfico que continua vivo depois de a app parar."""
    try:
        torstack_platform.launch(argv)
    except LaunchError as error:
        raise AppError(HTTPStatus.INTERNAL_SERVER_ERROR, str(error)) from error


def show_folder(folder: Path) -> None:
    try:
        open_folder(folder)
    except LaunchError as error:
        raise AppError(HTTPStatus.INTERNAL_SERVER_ERROR, str(error)) from error


def prune_empty(folder: Path, stop: Path) -> None:
    """Apaga as pastas vazias que sobram (rmdir nunca apaga pastas com coisas)."""
    if not folder.is_relative_to(stop) or folder == stop or not folder.is_dir():
        return
    for path in sorted(folder.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if path.is_dir():
            with contextlib.suppress(OSError):
                path.rmdir()
    with contextlib.suppress(OSError):
        folder.rmdir()


@dataclass(frozen=True)
class LibraryVideo:
    path: str
    name: str
    size: int
    episode: int | None
    subtitles: list[str]
    synced: list[str]
    watch: WatchState = WatchState()


@dataclass(frozen=True)
class LibraryMovie:
    title: str
    folder: str
    added: float
    videos: list[LibraryVideo]


@dataclass(frozen=True)
class LibrarySeason:
    number: int  # 0 = episódios sem temporada (anime com número absoluto)
    episodes: list[LibraryVideo]


@dataclass(frozen=True)
class LibrarySeries:
    title: str
    folder: str
    added: float
    seasons: list[LibrarySeason]


@dataclass(frozen=True)
class Library:
    movies: list[LibraryMovie]
    series: list[LibrarySeries]


def _library_videos(root: Path) -> list[Path]:
    """Os vídeos debaixo de uma pasta, sem escondidos, samples nem symlinks para fora."""
    if not root.is_dir():
        return []
    resolved_root = root.resolve()
    found: list[Path] = []
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if any(part.startswith(".") for part in relative.parts) or _SAMPLE.search(path.stem):
            continue
        if not _is_video(path.name) or not path.is_file():
            continue
        if not path.resolve().is_relative_to(resolved_root):
            continue
        found.append(path)
    return found


def _library_video(path: Path, watch: dict[str, WatchState]) -> LibraryVideo:
    subtitles, synced = subtitles_beside(path)
    return LibraryVideo(
        path=str(path),
        name=path.name,
        size=path.stat().st_size,
        episode=guess_video(path.name).episode,
        subtitles=subtitles,
        synced=synced,
        # o mpv grava o caminho que lhe deram, e a app dá-lhe sempre o resolvido
        watch=watch.get(str(path.resolve())) or WatchState(),
    )


def _added(paths: list[Path]) -> float:
    return max((path.stat().st_mtime for path in paths), default=0.0)


def _season_of(path: Path, series_folder: Path) -> int:
    if (season := guess_video(path.name).season) is not None:
        return season
    for part in path.relative_to(series_folder).parts[:-1]:
        if match := _SEASON.search(part):
            return int(match.group(1) or match.group(2))
    return 0


def scan_library(movies: Path, series: Path, watch: dict[str, WatchState] | None = None) -> Library:
    """Lê as pastas da biblioteca: cada pasta de Filmes é um filme, cada pasta de Séries uma série."""
    watch = watch or {}
    by_movie: dict[Path, list[Path]] = {}
    for path in _library_videos(movies):
        relative = path.relative_to(movies)
        key = movies / relative.parts[0] if len(relative.parts) > 1 else path
        by_movie.setdefault(key, []).append(path)
    movie_list = [
        LibraryMovie(
            title=key.name if key.is_dir() else key.stem,
            folder=str(key if key.is_dir() else key.parent),
            added=_added(paths),
            videos=[_library_video(path, watch) for path in sorted(paths, key=lambda p: -p.stat().st_size)],
        )
        for key, paths in by_movie.items()
    ]

    by_series: dict[str, tuple[Path, list[Path]]] = {}
    for path in _library_videos(series):
        relative = path.relative_to(series)
        if len(relative.parts) > 1:
            folder = series / relative.parts[0]
            title = folder.name
        else:
            folder = series
            title = guess_video(path.name).title
        by_series.setdefault(title, (folder, []))[1].append(path)
    series_list: list[LibrarySeries] = []
    for title, (folder, paths) in by_series.items():
        seasons: dict[int, list[Path]] = {}
        for path in paths:
            seasons.setdefault(_season_of(path, folder), []).append(path)
        series_list.append(
            LibrarySeries(
                title=title,
                folder=str(folder),
                added=_added(paths),
                seasons=[
                    LibrarySeason(
                        number=number,
                        episodes=sorted(
                            (_library_video(path, watch) for path in episodes),
                            key=lambda v: (v.episode is None, v.episode or 0, v.name.casefold()),
                        ),
                    )
                    # a temporada 0 (sem número) fica no fim
                    for number, episodes in sorted(seasons.items(), key=lambda item: (item[0] == 0, item[0]))
                ],
            )
        )
    return Library(
        movies=sorted(movie_list, key=lambda m: m.title.casefold()),
        series=sorted(series_list, key=lambda s: s.title.casefold()),
    )


# ---------- TMDB (capas, sinopses e notas) ----------

TMDB_API = "https://api.themoviedb.org/3"
TMDB_IMAGES = "https://image.tmdb.org/t/p/w342"
TMDB_CACHE = (
    Path(_HOME) / "cache/tmdb"
    if _HOME
    else Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "torstack/tmdb"
)
TMDB_FRESH = 30 * 24 * 3600
# "não encontrei" também fica guardado, mas menos tempo (pode aparecer depois)
TMDB_MISS = 7 * 24 * 3600
TMDB_POSTER_MAX = 2 * 1024 * 1024
# listas (em alta, populares...) e temporadas em curso mudam depressa
TMDB_LIST_FRESH = 12 * 3600
TMDB_SEASON_FRESH = 24 * 3600
_POSTER_PATH = re.compile(r"/[A-Za-z0-9_-]+\.(?:jpg|png)")


class TmdbPath(enum.Enum):
    """Como o TMDB chama cada tipo nas rotas da API e no site."""

    MOVIE = "movie"
    SERIES = "tv"

    @classmethod
    def of(cls, kind: MediaKind) -> TmdbPath:
        return cls.MOVIE if kind is MediaKind.MOVIE else cls.SERIES


class Chart(enum.Enum):
    """As listas da vista Descobrir."""

    TRENDING = "trending"
    POPULAR = "popular"
    TOP_RATED = "top_rated"
    CURRENT = "current"  # filmes nos cinemas, séries com episódios a sair

    def route(self, kind: MediaKind) -> str:
        path = TmdbPath.of(kind).value
        match self:
            case Chart.TRENDING:
                return f"trending/{path}/week"
            case Chart.CURRENT:
                return "movie/now_playing" if kind is MediaKind.MOVIE else "tv/on_the_air"
            case _:
                return f"{path}/{self.value}"


@dataclass(frozen=True)
class MediaInfo:
    tmdb_id: int
    kind: MediaKind
    title: str
    year: int | None
    overview: str
    rating: float
    votes: int
    runtime: int  # minutos (séries: duração de um episódio); 0 = não se sabe
    genres: list[str]
    poster: str  # caminho do poster no TMDB ("/abc.jpg") ou ""
    url: str
    english: str = ""  # o título em inglês, que é o dos torrents ("" = não se pediu)

    @classmethod
    def from_tmdb(cls, kind: MediaKind, details: dict[str, Any], overview: str = "") -> MediaInfo:
        """Os detalhes de movie/{id} ou tv/{id}; overview substitui uma sinopse vazia."""
        tmdb_id = _int(details.get("id"))
        if tmdb_id <= 0:
            raise AppError(HTTPStatus.BAD_GATEWAY, "resposta do TMDB sem id")
        if kind is MediaKind.MOVIE:
            title, date, runtime = (
                _str(details.get("title")),
                _str(details.get("release_date")),
                _int(details.get("runtime")),
            )
        else:
            runs = details.get("episode_run_time")
            first_run = runs[0] if isinstance(runs, list) and runs else 0
            title, date, runtime = (
                _str(details.get("name")),
                _str(details.get("first_air_date")),
                _int(first_run),
            )
        genres = details.get("genres")
        poster = _str(details.get("poster_path"))
        return cls(
            tmdb_id=tmdb_id,
            kind=kind,
            title=title,
            year=int(date[:4]) if re.match(r"\d{4}", date) else None,
            overview=_str(details.get("overview")).strip() or overview.strip(),
            rating=round(_float(details.get("vote_average")), 1),
            votes=_int(details.get("vote_count")),
            runtime=runtime,
            genres=[
                _str(genre.get("name"))
                for genre in (genres if isinstance(genres, list) else [])
                if isinstance(genre, dict) and _str(genre.get("name"))
            ],
            poster=poster if _POSTER_PATH.fullmatch(poster) else "",
            url=f"https://www.themoviedb.org/{TmdbPath.of(kind).value}/{tmdb_id}",
        )

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> MediaInfo:
        """O que a própria app gravou na cache (to_json)."""
        year = data.get("year")
        genres = data.get("genres")
        poster = _str(data.get("poster"))
        return cls(
            tmdb_id=_int(data.get("tmdb_id")),
            kind=MediaKind(_str(data.get("kind"))),
            title=_str(data.get("title")),
            year=year if isinstance(year, int) and not isinstance(year, bool) else None,
            overview=_str(data.get("overview")),
            rating=_float(data.get("rating")),
            votes=_int(data.get("votes")),
            runtime=_int(data.get("runtime")),
            genres=[_str(genre) for genre in (genres if isinstance(genres, list) else []) if _str(genre)],
            poster=poster if _POSTER_PATH.fullmatch(poster) else "",
            url=_str(data.get("url")),
            english=_str(data.get("english")),
        )

    def to_json(self) -> dict[str, object]:
        return {**asdict(self), "kind": self.kind.value}


@dataclass(frozen=True)
class TmdbSeason:
    number: int
    name: str
    episodes: int
    air_date: str  # "AAAA-MM-DD" ou "" (ainda sem data)


@dataclass(frozen=True)
class TmdbEpisode:
    number: int
    name: str
    air_date: str
    runtime: int


@dataclass(frozen=True)
class SeriesInfo:
    info: MediaInfo
    seasons: list[TmdbSeason]


@dataclass(frozen=True)
class SeasonHave:
    """Os episódios de uma temporada que já estão na biblioteca."""

    season: int
    episodes: list[int]


@dataclass(frozen=True)
class SeriesView:
    info: MediaInfo
    seasons: list[TmdbSeason]
    have: list[SeasonHave]


@dataclass(frozen=True)
class Pick:
    """Um filme/série das listas do TMDB, e se já está na biblioteca."""

    info: MediaInfo
    owned: bool


@dataclass(frozen=True)
class CachedInfo:
    """Uma entrada da cache: a info, ou None quando o TMDB não encontrou nada."""

    info: MediaInfo | None


def _with_english(info: MediaInfo, english: str) -> MediaInfo:
    """Junta o título em inglês; sem tradução, o TMDB dá o original ("ゴジラ-0.0") e fica o inglês."""
    if not re.search(r"[A-Za-zÀ-ÿ]", info.title) and english:
        return replace(info, title=english, english=english)
    return replace(info, english=english)


class Tmdb:
    def __init__(
        self,
        config: TmdbConfig,
        cache: Path = TMDB_CACHE,
        fetch: Callable[[str], bytes] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._config = config
        self._cache = cache
        self._fetch_url = fetch or self._download
        self._clock = clock

    @property
    def configured(self) -> bool:
        return self._config.configured

    def _download(self, url: str) -> bytes:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        key = self._config.api_key
        if key.startswith("eyJ"):
            headers["Authorization"] = f"Bearer {key}"
        elif url.startswith(TMDB_API):
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode({"api_key": key})
        try:
            return _fetch(urllib.request.Request(url, headers=headers), timeout=15)
        except urllib.error.HTTPError as error:
            if error.code == HTTPStatus.UNAUTHORIZED:
                raise AppError(HTTPStatus.BAD_GATEWAY, "o TMDB recusou a chave ([tmdb] api_key)") from error
            if error.code == HTTPStatus.NOT_FOUND:
                raise AppError(HTTPStatus.NOT_FOUND, "o TMDB não tem isto") from error
            raise AppError(HTTPStatus.BAD_GATEWAY, f"o TMDB respondeu {error.code}") from error

    def _api(self, route: str, params: dict[str, str]) -> dict[str, Any]:
        query = urllib.parse.urlencode(params)
        return _json_object(self._fetch_url(f"{TMDB_API}/{route}?{query}"))

    @staticmethod
    def cache_key(kind: MediaKind, title: str, year: int | None) -> str:
        text = f"{kind.value}|{' '.join(title.lower().split())}|{year or ''}"
        return hashlib.sha1(text.encode()).hexdigest()

    def poster_file(self, kind: MediaKind, tmdb_id: int) -> Path:
        return self._cache / f"poster-{kind.value}-{tmdb_id}.jpg"

    def _read(self, key: str) -> CachedInfo | None:
        try:
            entry = _json_object((self._cache / f"{key}.json").read_bytes())
        except (OSError, ValueError, AppError):
            return None
        info = entry.get("info")
        age = self._clock() - _float(entry.get("at"))
        if age < 0 or age > (TMDB_FRESH if isinstance(info, dict) else TMDB_MISS):
            return None
        try:
            return CachedInfo(MediaInfo.from_json(info) if isinstance(info, dict) else None)
        except ValueError:
            return None

    def _write(self, name: str, body: bytes) -> None:
        self._cache.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self._cache, prefix=".tmp-", delete=False) as handle:
            handle.write(body)
        os.replace(handle.name, self._cache / name)

    def _find(self, kind: MediaKind, title: str, year: int | None) -> int:
        """O id do primeiro resultado (com o ano e, se não houver nada, sem ele); 0 se nada."""
        route = TmdbPath.of(kind).value
        year_param = "year" if kind is MediaKind.MOVIE else "first_air_date_year"
        attempts = [{year_param: str(year)}, {}] if year else [{}]
        for extra in attempts:
            found = self._api(
                f"search/{route}",
                {"query": title, "include_adult": "false", "language": self._config.language, **extra},
            ).get("results")
            for item in found if isinstance(found, list) else []:
                if isinstance(item, dict) and _int(item.get("id")) > 0:
                    return _int(item.get("id"))
        return 0

    def lookup(self, kind: MediaKind, title: str, year: int | None) -> MediaInfo | None:
        """A info de um filme/série pelo título (e ano); guarda na cache, com o poster."""
        if not self.configured or not title.strip():
            return None
        key = self.cache_key(kind, title, year)
        if (cached := self._read(key)) is not None:
            return cached.info
        info: MediaInfo | None = None
        if tmdb_id := self._find(kind, title, year):
            route = f"{TmdbPath.of(kind).value}/{tmdb_id}"
            details = self._api(route, {"language": self._config.language})
            fallback = ""
            if not _str(details.get("overview")).strip() and self._config.language != "en-US":
                fallback = _str(self._api(route, {"language": "en-US"}).get("overview"))
            info = MediaInfo.from_tmdb(kind, details, fallback)
            if info.poster and not self.save_poster(kind, info.tmdb_id, info.poster):
                info = replace(info, poster="")
        entry = {"at": self._clock(), "info": info.to_json() if info else None}
        self._write(f"{key}.json", json.dumps(entry, ensure_ascii=False).encode())
        return info

    def save_poster(self, kind: MediaKind, tmdb_id: int, poster: str) -> bool:
        """Descarrega o poster para a cache (se ainda lá não está); False se não for uma imagem."""
        if self.poster_file(kind, tmdb_id).exists():
            return True
        if not self.configured or not _POSTER_PATH.fullmatch(poster):
            return False
        image = self._fetch_url(TMDB_IMAGES + poster)
        if len(image) > TMDB_POSTER_MAX or not image.startswith((b"\xff\xd8", b"\x89PNG")):
            return False
        self._write(self.poster_file(kind, tmdb_id).name, image)
        return True

    def _cached_api(self, route: str, params: dict[str, str], max_age: float) -> dict[str, Any]:
        """Uma resposta do TMDB guardada `max_age` segundos (listas e temporadas mudam pouco)."""
        name = "api-" + hashlib.sha1(f"{route}?{sorted(params.items())}".encode()).hexdigest() + ".json"
        with contextlib.suppress(OSError, ValueError, AppError):
            entry = _json_object((self._cache / name).read_bytes())
            data = entry.get("data")
            if isinstance(data, dict) and 0 <= self._clock() - _float(entry.get("at")) <= max_age:
                return data
        data = self._api(route, params)
        self._write(name, json.dumps({"at": self._clock(), "data": data}, ensure_ascii=False).encode())
        return data

    def _items(self, kind: MediaKind, route: str, params: dict[str, str]) -> list[MediaInfo]:
        """Uma lista do TMDB (descobrir, parecidos, pesquisa), cada um com o título em inglês ao lado."""
        if not self.configured:
            return []
        found: list[MediaInfo] = []
        for language in (self._config.language, "en-US"):
            data = self._cached_api(route, {**params, "language": language}, TMDB_LIST_FRESH)
            raw = data.get("results")
            items = [
                MediaInfo.from_tmdb(kind, item)
                for item in (raw if isinstance(raw, list) else [])
                if isinstance(item, dict) and _int(item.get("id")) > 0
            ]
            if not found:
                found = items
            else:
                english = {item.tmdb_id: item.title for item in items}
                found = [_with_english(item, english.get(item.tmdb_id, item.title)) for item in found]
        return found

    def discover(self, chart: Chart, kind: MediaKind, page: int) -> list[MediaInfo]:
        return self._items(kind, chart.route(kind), {"page": str(max(1, min(page, 50)))})

    def similar(self, kind: MediaKind, tmdb_id: int) -> list[MediaInfo]:
        return self._items(kind, f"{TmdbPath.of(kind).value}/{tmdb_id}/recommendations", {})

    def find(self, kind: MediaKind, query: str) -> list[MediaInfo]:
        if not query.strip():
            return []
        route = f"search/{TmdbPath.of(kind).value}"
        return self._items(kind, route, {"query": query.strip(), "include_adult": "false"})

    def series(self, tmdb_id: int) -> SeriesInfo:
        """A série com as temporadas (sem os especiais, temporada 0)."""
        route = f"tv/{tmdb_id}"
        details = self._cached_api(route, {"language": self._config.language}, TMDB_SEASON_FRESH)
        english = self._cached_api(route, {"language": "en-US"}, TMDB_SEASON_FRESH)
        info = MediaInfo.from_tmdb(MediaKind.SERIES, details, _str(english.get("overview")))
        info = replace(info, english=_str(english.get("name")) or info.title)
        raw = details.get("seasons")
        seasons = [
            TmdbSeason(
                number=_int(item.get("season_number")),
                name=_str(item.get("name")),
                episodes=_int(item.get("episode_count")),
                air_date=_str(item.get("air_date")),
            )
            for item in (raw if isinstance(raw, list) else [])
            if isinstance(item, dict) and _int(item.get("season_number")) > 0
        ]
        return SeriesInfo(info=info, seasons=sorted(seasons, key=lambda season: season.number))

    def season(self, tmdb_id: int, number: int) -> list[TmdbEpisode]:
        route = f"tv/{tmdb_id}/season/{number}"
        data = self._cached_api(route, {"language": self._config.language}, TMDB_SEASON_FRESH)
        raw = data.get("episodes")
        episodes = [
            TmdbEpisode(
                number=_int(item.get("episode_number")),
                name=_str(item.get("name")),
                air_date=_str(item.get("air_date")),
                runtime=_int(item.get("runtime")),
            )
            for item in (raw if isinstance(raw, list) else [])
            if isinstance(item, dict) and _int(item.get("episode_number")) > 0
        ]
        return sorted(episodes, key=lambda episode: episode.number)


# ---------- aplicação ----------


class App:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.qbit = Qbit(config.qbit)
        self.subtitles = OpenSubtitles(config.subtitles)
        self.subdl = SubDL(config.subtitles)
        self.tmdb = Tmdb(config.tmdb)
        self.sync_jobs: dict[Path, SyncJob] = {}
        self.sync_lock = threading.Lock()
        # o portátil é fraco: um acerto de cada vez
        self.sync_slot = threading.Semaphore(1)
        self.watch = WatchLog(WATCH_LOG)
        self.health = HealthLog(HEALTH_LOG)
        # o que as legendas automáticas estão a fazer, por torrent (aparece na lista de downloads)
        self.auto_notes: dict[str, str] = {}
        # o que a triagem (ou o antivírus) disse de cada torrent
        self.verdicts: dict[str, Verdict] = {}

    def status(self) -> dict[str, Any]:
        helpers = (("Jackett", self.config.jackett_url), ("Byparr", BYPARR_URL))
        with ThreadPoolExecutor(max_workers=len(helpers) + 1) as pool:
            qbit = pool.submit(self._qbit_pills)
            others = list(pool.map(lambda item: service_pill(item[0], answers(item[1])), helpers))
            pills = [*qbit.result(), *others]
        return {
            "pills": [asdict(pill) for pill in pills],
            "subtitles": self.config.subtitles.any_provider,
            "tmdb": self.tmdb.configured,
        }

    def _qbit_pills(self) -> list[Pill]:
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

    def indexers(self) -> list[IndexerHealth]:
        names = indexers(self.config.jackett_dir)
        try:
            return self.health.health(names, time.time())
        except (OSError, sqlite3.Error) as problem:
            print(f"saúde: {problem}", flush=True)  # sem histórico ninguém está em pausa
            return [IndexerHealth(name) for name in names]

    def search(self, query: str, category: Category, indexer: str) -> SearchReply:
        start = time.monotonic()
        reply = search(self.config, query, category, indexer)
        self._note_search(indexer, time.monotonic() - start, reply.failures)
        return reply

    def search_series(self, series: str, season: int, episode: int | None, indexer: str) -> SeriesReply:
        start = time.monotonic()
        reply = search_series(self.config, series, season, episode, indexer)
        self._note_search(indexer, time.monotonic() - start, [] if reply.answered else reply.failures)
        return reply

    def _note_search(self, indexer: str, seconds: float, failures: list[IndexerFailure]) -> None:
        """Guarda como correu; uma falha só conta se a culpa for mesmo da fonte."""
        if failures and not (
            all(failure.indexer_fault for failure in failures)
            and answers(self.config.jackett_url)
            and answers(BYPARR_URL)
        ):
            return
        error = "; ".join(failure.error or "sem explicação" for failure in failures)
        try:
            self.health.add(indexer, Check(at=time.time(), seconds=seconds, error=error))
        except (OSError, sqlite3.Error) as problem:
            print(f"saúde: {problem}", flush=True)  # sem histórico, a pesquisa serve na mesma

    def info(self, name: str, kind: MediaKind | None) -> MediaInfo | None:
        """A info do TMDB para um nome de torrent, ficheiro ou pasta da biblioteca."""
        guess = guess_video(name)
        if kind is None:
            kind = MediaKind.SERIES if guess.is_series else MediaKind.MOVIE
        return self.tmdb.lookup(kind, guess.title, guess.year)

    def poster(self, kind: MediaKind, tmdb_id: int, poster: str = "") -> bytes:
        """O poster da cache; com `poster` (o caminho no TMDB), descarrega-o se ainda não estiver lá."""
        path = self.tmdb.poster_file(kind, tmdb_id)
        if tmdb_id > 0 and poster and not path.is_file():
            self.tmdb.save_poster(kind, tmdb_id, poster)
        if tmdb_id <= 0 or not path.is_file():
            raise AppError(HTTPStatus.NOT_FOUND, "sem poster")
        return path.read_bytes()

    def torrent_target(self, torrent_hash: str, index: int) -> VideoTarget:
        torrent = self.qbit.torrent(torrent_hash)
        for item in self.qbit.files(torrent_hash):
            if item.index == index:
                path = (Path(torrent.save_path) / item.name).resolve()
                if not path.is_relative_to(Path(torrent.save_path).resolve()):
                    raise AppError(HTTPStatus.BAD_REQUEST, "caminho fora da pasta do torrent")
                return VideoTarget(path=path, complete=item.progress >= 1.0 and path.exists())
        raise AppError(HTTPStatus.NOT_FOUND, "ficheiro não encontrado no torrent")

    def _in_library(self, raw: str) -> Path:
        """Um caminho dentro das pastas da biblioteca (nunca fora, nem por symlink nem por ..)."""
        path = Path(raw)
        if not path.is_absolute():
            raise AppError(HTTPStatus.BAD_REQUEST, "caminho inválido")
        resolved = path.resolve()
        roots = (self.config.library.movies.resolve(), self.config.library.series.resolve())
        if not any(resolved.is_relative_to(root) for root in roots):
            raise AppError(HTTPStatus.FORBIDDEN, "caminho fora da biblioteca")
        if not resolved.exists():
            raise AppError(HTTPStatus.NOT_FOUND, "já não existe")
        return resolved

    def library_target(self, raw: str) -> VideoTarget:
        path = self._in_library(raw)
        if not path.is_file() or not _is_video(path.name):
            raise AppError(HTTPStatus.BAD_REQUEST, "não é um vídeo")
        return VideoTarget(path=path, complete=True)

    def library(self) -> Library:
        library = self.config.library
        return scan_library(library.movies, library.series, self.watch.states())

    def mark_watched(self, target: VideoTarget, watched: bool) -> None:
        self.watch.append(
            WatchEvent(
                source=WatchSource.MANUAL, path=str(target.path.resolve()), at=time.time(), watched=watched
            )
        )

    def picks(self, kind: MediaKind, items: list[MediaInfo]) -> list[Pick]:
        library = self.library()
        folders = library.movies if kind is MediaKind.MOVIE else library.series
        owned = {title_key(guess_video(folder.title).title) for folder in folders}
        return [
            Pick(info=item, owned=bool({title_key(item.title), title_key(item.english)} & owned))
            for item in items
        ]

    def series_view(self, tmdb_id: int) -> SeriesView:
        """A série do TMDB com as temporadas, e os episódios de cada uma que já estão na biblioteca."""
        details = self.tmdb.series(tmdb_id)
        info = details.info
        have: list[SeasonHave] = []
        for series in self.library().series:
            name = guess_video(series.title).title
            if not (same_show(info.english, name) or same_show(info.title, name)):
                continue
            for season in series.seasons:
                numbers = sorted(
                    {episode.episode for episode in season.episodes if episode.episode is not None}
                )
                if season.number and numbers:
                    have.append(SeasonHave(season=season.number, episodes=numbers))
        return SeriesView(info=info, seasons=details.seasons, have=have)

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

    def find_subtitles(self, target: VideoTarget) -> SubtitleSearch:
        path = target.path
        file_hash: str | None = None
        if target.complete:
            try:
                file_hash = movie_hash(path)
            except (OSError, ValueError):
                file_hash = None
        guess = guess_video(path.name)
        searches: list[tuple[str, Callable[[], list[Subtitle]]]] = []
        if self.config.subtitles.configured:
            searches.append(("OpenSubtitles", lambda: self.subtitles.search(guess, file_hash)))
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
            subtitles=rank_subtitles(found, self.config.subtitles.languages),
            errors=errors,
        )

    def save_subtitle(
        self, target: VideoTarget, provider: SubtitleProvider, file_id: str, language: str
    ) -> SavedSubtitle:
        path = target.path
        if not re.fullmatch(r"[a-z]{2}(-[a-z]{2})?", language.lower()):
            raise AppError(HTTPStatus.BAD_REQUEST, "língua inválida")
        match provider:
            case SubtitleProvider.OPENSUBTITLES:
                if not file_id.isdigit():
                    raise AppError(HTTPStatus.BAD_REQUEST, "file_id inválido")
                body, file_name, remaining = self.subtitles.download(int(file_id))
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
        if not self.sync_slot.acquire(blocking=False):
            raise AppError(HTTPStatus.CONFLICT, "está a acertar uma legenda; tenta quando acabar")
        try:
            extract_track(video, track, destination)
        finally:
            self.sync_slot.release()
        return destination

    def _subtitle_beside(self, video: Path, name: str) -> Path:
        subtitle = video.parent / name
        if (
            Path(name).name != name
            or not name.startswith(video.stem + ".")
            or subtitle.suffix.lower() not in SUBTITLE_EXTENSIONS
            or not subtitle.is_file()
        ):
            raise AppError(HTTPStatus.BAD_REQUEST, "legenda inválida")
        if subtitle.suffix.lower() not in SYNCABLE_EXTENSIONS:
            raise AppError(HTTPStatus.BAD_REQUEST, f"o ffsubsync não acerta legendas {subtitle.suffix}")
        return subtitle

    def sync_subtitle(self, target: VideoTarget, name: str) -> SyncJob:
        """Acerta a legenda ao áudio do vídeo (ffsubsync) em segundo plano; a original fica em .orig."""
        video = target.path
        if not target.complete:
            raise AppError(HTTPStatus.CONFLICT, "o vídeo ainda não acabou de descarregar")
        subtitle = self._subtitle_beside(video, name)
        program = ffsubsync_path()
        with self.sync_lock:
            current = self.sync_jobs.get(subtitle)
            if current and current.state in (SyncState.QUEUED, SyncState.RUNNING):
                return current
            job = SyncJob(subtitle=name, state=SyncState.QUEUED, message="à espera")
            self.sync_jobs[subtitle] = job
        threading.Thread(target=self._run_sync, args=(program, video, subtitle), daemon=True).start()
        return job

    def _set_sync(self, subtitle: Path, state: SyncState, message: str) -> None:
        with self.sync_lock:
            self.sync_jobs[subtitle] = SyncJob(subtitle=subtitle.name, state=state, message=message)

    def _run_sync(self, program: str, video: Path, subtitle: Path) -> None:
        with self.sync_slot:
            self._set_sync(subtitle, SyncState.RUNNING, "a ouvir o áudio")
            original = subtitle.with_name(subtitle.name + ORIGINAL_SUFFIX)
            # volta a acertar sempre a partir da original, nunca de uma já acertada
            source = original if original.exists() else subtitle
            try:
                with tempfile.TemporaryDirectory(prefix="torstack-sync-") as folder:
                    # o ffsubsync escolhe o formato pela extensão (a .orig não tem nenhuma que ele conheça)
                    given = Path(folder) / f"in{subtitle.suffix}"
                    shutil.copyfile(source, given)
                    output = Path(folder) / f"out{subtitle.suffix}"
                    result = run(
                        [program, str(video), "-i", str(given), "-o", str(output)],
                        low_priority=True,
                        timeout=SYNC_TIMEOUT,
                        capture_output=True,
                        text=True,
                        env={**os.environ, "COLUMNS": "300"},
                    )
                    if result.returncode != 0 or not output.exists() or output.stat().st_size == 0:
                        self._set_sync(
                            subtitle, SyncState.FAILED, sync_failure(result.stdout + result.stderr)
                        )
                        return
                    if not original.exists():
                        shutil.copy2(subtitle, original)
                    shutil.move(output, subtitle)
            except subprocess.TimeoutExpired:
                self._set_sync(subtitle, SyncState.FAILED, "demorou mais de 15 minutos")
                return
            except OSError as error:
                self._set_sync(subtitle, SyncState.FAILED, str(error))
                return
            summary = sync_summary(result.stdout + result.stderr)
            print(f"legenda acertada: {subtitle.name} ({summary})", flush=True)
            self._set_sync(subtitle, SyncState.DONE, summary)

    def sync_jobs_for(self, target: VideoTarget) -> list[SyncJob]:
        video = target.path
        with self.sync_lock:
            return [
                job
                for path, job in self.sync_jobs.items()
                if path.parent == video.parent and job.subtitle.startswith(video.stem + ".")
            ]

    def _wait(self, torrent_hash: str, done: Callable[[Torrent], bool]) -> Torrent:
        deadline = time.monotonic() + MOVE_WAIT
        while True:
            torrent = self.qbit.torrent(torrent_hash)
            if done(torrent):
                return torrent
            if time.monotonic() > deadline:
                raise NotPlaced("o qBittorrent demorou demasiado a mexer nos ficheiros")
            time.sleep(1)

    def organise(self, torrent: Torrent) -> Placement:
        """Muda os ficheiros de um torrent acabado para a biblioteca, com nomes limpos."""
        library = self.config.library
        default = self.qbit.default_save_path()
        old_root = Path(torrent.save_path)
        if old_root.resolve() != default.resolve():
            raise NotPlaced("já não está na pasta de downloads")
        files = self.qbit.files(torrent.hash)
        placement = plan_placement(torrent.name, files, library)
        for rename in placement.renames:
            target = placement.location / rename.new
            if target.exists() and rename.old != rename.new:
                raise NotPlaced(f"já existe {target}")
        # legendas que a app gravou ao lado dos vídeos (não são do torrent): vão atrás deles
        known = {item.name for item in files}
        extras: list[tuple[Path, str]] = []
        for rename in placement.renames:
            old = PurePosixPath(rename.old)
            if old.suffix.lower() not in VIDEO_EXTENSIONS or old.with_suffix("") == PurePosixPath(rename.new):
                continue
            folder = old_root / old.parent
            for found in folder.glob(f"{glob_escape(old.stem)}.*"):
                relative = str(PurePosixPath(old.parent) / found.name)
                if travels_with_video(found.name) and relative not in known:
                    new_stem = str(PurePosixPath(rename.new).with_suffix(""))
                    extras.append((found, new_stem + found.name[len(old.stem) :]))
        for rename in placement.renames:
            if rename.old != rename.new:
                self.qbit.rename_file(torrent.hash, rename.old, rename.new)
        wanted = {rename.new for rename in placement.renames}
        deadline = time.monotonic() + MOVE_WAIT
        while {item.name for item in self.qbit.files(torrent.hash)} != wanted:
            if time.monotonic() > deadline:
                raise NotPlaced("o qBittorrent não mudou os nomes a tempo")
            time.sleep(0.5)
        placement.location.mkdir(parents=True, exist_ok=True)
        self.qbit.set_location(torrent.hash, placement.location)
        self._wait(
            torrent.hash,
            lambda t: t.state != "moving" and Path(t.save_path).resolve() == placement.location.resolve(),
        )
        self._move_watch(
            [(old_root / rename.old, placement.location / rename.new) for rename in placement.renames]
        )
        for source, new in extras:
            target = placement.location / new
            if source.exists() and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(source, target)
        # a pasta antiga do torrent fica vazia (ou só com o que já lá estava)
        for rename in placement.renames:
            top = PurePosixPath(rename.old).parts
            if len(top) > 1:
                prune_empty(old_root / top[0], old_root)
        return placement

    def _move_watch(self, moves: list[tuple[Path, Path]]) -> None:
        """O que já se viu de um vídeo (antes de acabar de descarregar) vai com ele para a biblioteca."""
        states = self.watch.states()
        for old, new in moves:
            old_key, new_key = str(old.resolve()), str(new.resolve())
            if old_key in states and old_key != new_key:
                self.watch.append(
                    WatchEvent(source=WatchSource.MOVED, path=new_key, at=time.time(), moved_from=old_key)
                )

    # ---------- segurança ----------

    def review(self, torrent: Torrent) -> None:
        """Um torrent acabado de adicionar: com a lista de ficheiros, arranca-o ou bloqueia-o."""
        files = self.qbit.files(torrent.hash)
        if not files:
            # um magnet parado não vai buscar os metadados; a stopCondition pára-o assim que chegam
            if torrent.state in ("stoppedDL", "pausedDL"):
                self.qbit.act(torrent.hash, TorrentAction.START)
            return
        # os metadados podem ter chegado depois da lista de torrents: até lá, o nome de um magnet é o hash
        torrent = self.qbit.torrent(torrent.hash)
        verdict = check_files(torrent.name, files)
        if verdict.level is SafetyLevel.RED:
            self.block(torrent, verdict)
            return
        if verdict.level is SafetyLevel.YELLOW:
            self.verdicts[torrent.hash] = verdict
            self.qbit.add_tag(torrent.hash, TAG_WARNED)
            print(f"aviso: {torrent.name}: {'; '.join(verdict.reasons)}", flush=True)
        self.qbit.act(torrent.hash, TorrentAction.START)
        # por último: se algo falhar antes, a próxima volta repete a triagem
        self.qbit.remove_tag(torrent.hash, TAG_CHECKING)

    def block(self, torrent: Torrent, verdict: Verdict) -> None:
        self.verdicts[torrent.hash] = verdict
        self.qbit.act(torrent.hash, TorrentAction.STOP)
        self.qbit.add_tag(torrent.hash, TAG_BLOCKED)
        self.qbit.remove_tag(torrent.hash, TAG_CHECKING)
        reasons = "; ".join(verdict.reasons)
        print(f"bloqueado: {torrent.name}: {reasons}", flush=True)
        if self.config.library.notify:
            notify("Download bloqueado", f"{torrent.name}\n{reasons}")

    def verdict_of(self, torrent: Torrent) -> Verdict:
        """O veredicto a mostrar; as etiquetas do qBittorrent mandam, a memória só guarda os motivos."""
        blocked = TAG_BLOCKED in torrent.tags
        if not blocked and TAG_WARNED not in torrent.tags:
            return Verdict()
        if (known := self.verdicts.get(torrent.hash)) is not None:
            return known
        # a app reiniciou: a lista de ficheiros volta a dizer porquê
        verdict = check_files(torrent.name, self.qbit.files(torrent.hash))
        if blocked and verdict.level is not SafetyLevel.RED:
            verdict = Verdict(SafetyLevel.RED, ("o conteúdo não passou na verificação (ver o log)",))
        self.verdicts[torrent.hash] = verdict
        return verdict

    def check_content(self, torrent: Torrent) -> Verdict:
        """Depois de acabar: a lista outra vez, ficheiros disfarçados e o antivírus."""
        files = [item for item in self.qbit.files(torrent.hash) if item.wanted]
        verdict = check_files(torrent.name, files)
        if verdict.level is SafetyLevel.RED and TAG_ALLOWED not in torrent.tags:
            return verdict
        root = Path(torrent.save_path)
        paths = [root / item.name for item in files]
        missing = [path.name for path in paths if not path.is_file()]
        if missing and root.is_dir():
            return Verdict(
                SafetyLevel.RED,
                (f"faltam ficheiros no disco (o antivírus pode tê-los apagado): {', '.join(missing[:3])}",),
            )
        fakes = [f"{path.name} é {what}" for path in paths if (what := disguise(path))]
        if fakes:
            return Verdict(SafetyLevel.RED, (f"ficheiros disfarçados: {', '.join(fakes[:3])}",))
        if not self.config.safety.antivirus:
            return Verdict()
        # a pasta do torrent de uma vez; sem pasta própria, ficheiro a ficheiro (nunca os Downloads todos)
        content = Path(torrent.content_path)
        own_folder = torrent.content_path and content.is_dir() and content.resolve() != root.resolve()
        for target in [content] if own_folder else paths:
            result = scan(target)
            if result.state is ScanState.THREAT:
                return Verdict(SafetyLevel.RED, (f"o antivírus encontrou: {result.message}",))
            if result.state is ScanState.FAILED:
                print(f"antivírus: {torrent.name}: {result.message}", flush=True)
                break
        return Verdict()

    def resolve_block(self, torrent_hash: str, choice: SafetyChoice) -> None:
        torrent = self.qbit.torrent(torrent_hash)
        if TAG_BLOCKED not in torrent.tags:
            raise AppError(HTTPStatus.CONFLICT, "este torrent não está bloqueado")
        done = torrent.progress >= 1.0
        match choice:
            case SafetyChoice.DISCARD:
                self.qbit.act(torrent_hash, TorrentAction.DELETE, delete_files=True)
                self.verdicts.pop(torrent_hash, None)
                return
            case SafetyChoice.SKIP:
                verdict = self.verdict_of(torrent)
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
        self.verdicts.pop(torrent_hash, None)
        self.qbit.act(torrent_hash, TorrentAction.START)
        if done:
            threading.Thread(
                target=self.finished, args=(torrent,), kwargs={"trusted": True}, name="finish", daemon=True
            ).start()

    def finished(self, torrent: Torrent, *, trusted: bool = False) -> None:
        library = self.config.library
        if not trusted:
            verdict = self.check_content(torrent)
            if verdict.level is SafetyLevel.RED:
                self.block(torrent, verdict)
                return
        where = ""
        if library.enabled:
            try:
                placement = self.organise(torrent)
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
            if _is_video(item.name)
            and item.progress >= 1.0
            and not _SAMPLE.search(PurePosixPath(item.name).stem)
            and (root / item.name).is_file()
        ]

    def _auto_and_notify(self, torrent: Torrent, videos: list[Path], where: str) -> None:
        results: list[AutoResult] = []
        try:
            results = self.auto_subtitles(torrent.hash, videos)
        except Exception as error:
            print(f"legendas automáticas falharam: {error}", flush=True)
        finally:
            self.auto_notes.pop(torrent.hash, None)
        with_subs = [r for r in results if has_subtitle_in(Path(r.video), self.first_language) or r.source]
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
        if self.config.library.notify:
            notify(title, "\n".join(line for line in lines if line))

    @property
    def first_language(self) -> str:
        languages = self.config.subtitles.languages
        return languages[0] if languages else "en"

    def auto_subtitles(self, torrent_hash: str, videos: list[Path]) -> list[AutoResult]:
        """Uma legenda para cada vídeo que ainda não a tem na língua preferida."""
        results: list[AutoResult] = []
        downloads = self.config.subtitles.any_provider
        for number, video in enumerate(videos, start=1):
            if len(videos) > 1:
                self.auto_notes[torrent_hash] = f"a tratar das legendas ({number} de {len(videos)})"
            else:
                self.auto_notes[torrent_hash] = "a tratar das legendas"
            result, quota_left = self.auto_subtitle(video, downloads)
            downloads = downloads and quota_left
            results.append(result)
        return results

    def auto_subtitle(self, video: Path, downloads: bool) -> tuple[AutoResult, bool]:
        """(o que fez, se ainda dá para descarregar legendas hoje)."""
        languages = self.config.subtitles.languages
        if has_subtitle_in(video, self.first_language):
            return AutoResult(
                video=str(video), source=None, language=self.first_language, message="já tinha"
            ), True
        target = VideoTarget(path=video, complete=True)
        online: list[Subtitle] = []
        problems: list[str] = []
        if downloads:
            try:
                online = self.find_subtitles(target).subtitles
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
                saved = self.save_subtitle(target, subtitle.provider, subtitle.file_id, subtitle.language)
            except AppError as error:
                # sem downloads hoje (ou a fonte falhou): ainda pode haver uma faixa dentro do vídeo
                quota_left = error.status is not HTTPStatus.TOO_MANY_REQUESTS
                problems.append(error.message)
                choice = choose_auto_subtitle([], tracks, languages)
            else:
                if saved.remaining == 0:
                    quota_left = False
                if choice.source is AutoSource.HASHED:
                    return self._auto_done(video, choice, "feita para este ficheiro"), quota_left
                return self._auto_done(video, choice, self._auto_sync(video, Path(saved.path))), quota_left
        if choice and choice.track:
            try:
                self._auto_extract(video, choice)
            except AppError as error:
                problems.append(error.message)
            else:
                return self._auto_done(video, choice, "a que vinha no vídeo"), quota_left
        reason = " · ".join(problems) or "nenhuma nas línguas escolhidas"
        return AutoResult(
            video=str(video), source=None, language="", message=f"sem legenda: {reason}"
        ), quota_left

    def _auto_done(self, video: Path, choice: AutoChoice, how: str) -> AutoResult:
        language = language_tag(choice.language)
        return AutoResult(
            video=str(video), source=choice.source, language=choice.language, message=f"{language}, {how}"
        )

    def _auto_extract(self, video: Path, choice: AutoChoice) -> None:
        track = choice.track
        if track is None:
            return
        destination = subtitle_path(
            video, language_tag(choice.language), "x" + TEXT_SUBTITLE_CODECS[track.codec]
        )
        if destination.exists():
            destination = extracted_name(video, track)
        with self.sync_slot:
            extract_track(video, track, destination)

    def _auto_sync(self, video: Path, subtitle: Path) -> str:
        """Acerta ao áudio uma legenda que não foi feita para este ficheiro (no mesmo fio, à vez)."""
        try:
            program = ffsubsync_path()
        except AppError:
            return "da net (sem o ffsubsync para a acertar)"
        if subtitle.suffix.lower() not in SYNCABLE_EXTENSIONS:
            return f"da net (o ffsubsync não acerta {subtitle.suffix})"
        self._set_sync(subtitle, SyncState.QUEUED, "à espera")
        self._run_sync(program, video, subtitle)
        with self.sync_lock:
            job = self.sync_jobs.get(subtitle)
        if job and job.state is SyncState.DONE:
            return f"da net, acertada ao áudio ({job.message})"
        return f"da net, não deu para acertar ({job.message if job else 'sem resposta'})"

    def play(self, torrent_hash: str, index: int | None) -> str:
        if program("mpv") is None:
            raise AppError(HTTPStatus.NOT_FOUND, "o mpv não está instalado")
        videos = self.videos(torrent_hash)
        if not videos:
            raise AppError(HTTPStatus.NOT_FOUND, "o torrent não tem vídeos")
        found = (
            max(videos, key=lambda v: v.size)
            if index is None
            else next((v for v in videos if v.index == index), None)
        )
        if found is None:
            raise AppError(HTTPStatus.NOT_FOUND, "vídeo não encontrado")
        video = found
        if not video.complete:
            raise AppError(HTTPStatus.CONFLICT, "o vídeo ainda não acabou de descarregar")
        return self.play_target(self.torrent_target(torrent_hash, video.index))

    def play_target(self, target: VideoTarget) -> str:
        if program("mpv") is None:
            raise AppError(HTTPStatus.NOT_FOUND, "o mpv não está instalado")
        if not target.complete:
            raise AppError(HTTPStatus.CONFLICT, "o vídeo ainda não acabou de descarregar")
        argv = [program("mpv") or "mpv", "--force-window=immediate", "--save-position-on-quit"]
        if MPV_SCRIPT.is_file():
            WATCH_LOG.parent.mkdir(parents=True, exist_ok=True)
            argv += [f"--script={MPV_SCRIPT}", f"--script-opts=torstack-log={WATCH_LOG}"]
        video = target.path.resolve()  # a chave do watch.jsonl é o caminho real
        state = self.watch.states().get(str(video))
        if state and state.position == 0:
            # visto até ao fim (ou marcado à mão): começa do início, não do que o mpv tenha guardado
            argv.append("--no-resume-playback")
        if subtitle := self.preferred_subtitle(target.path):
            argv.append(f"--sub-file={subtitle}")
        launch([*argv, "--", str(video)])
        return target.path.name

    def preferred_subtitle(self, video: Path) -> Path | None:
        """A legenda ao lado do vídeo na ordem das línguas (Filme.pt-pt.srt antes de Filme.en.srt)."""
        found = [
            p
            for p in video.parent.glob(f"{glob_escape(video.stem)}.*")
            if p.suffix.lower() in SUBTITLE_EXTENSIONS
        ]
        order = {language: rank for rank, language in enumerate(self.config.subtitles.languages)}

        def rank(path: Path) -> int:
            language = path.name[len(video.stem) + 1 : -len(path.suffix)].lower()
            return order.get(language, len(order))

        return min(found, key=lambda p: (rank(p), p.name)) if found else None

    def open_folder(self, torrent_hash: str) -> str:
        torrent = self.qbit.torrent(torrent_hash)
        content = Path(torrent.content_path)
        folder = content if content.is_dir() else content.parent
        if not folder.is_dir():
            raise AppError(HTTPStatus.NOT_FOUND, "a pasta ainda não existe")
        show_folder(folder)
        return str(folder)

    def open_library(self, raw: str) -> str:
        path = self._in_library(raw)
        folder = path if path.is_dir() else path.parent
        show_folder(folder)
        return str(folder)


class Watcher(threading.Thread):
    """Vê de 10 em 10 s quais torrents acabaram (só os que viu a meio) e trata deles."""

    def __init__(self, app: App) -> None:
        super().__init__(name="watcher", daemon=True)
        self.app = app
        self.pending: set[str] = set()
        self.limits_applied = False

    def apply_limits(self) -> None:
        library = self.app.config.library
        if library.max_ratio <= 0:
            return
        self.app.qbit.set_preferences(
            {
                "max_ratio_enabled": True,
                "max_ratio": library.max_ratio,
                "max_seeding_time_enabled": library.max_seeding_minutes > 0,
                "max_seeding_time": library.max_seeding_minutes,
                "max_ratio_act": 0,  # parar o torrent (os ficheiros ficam)
            }
        )

    def tick(self) -> None:
        if not self.limits_applied:
            self.app.qbit.exclude_names(EXCLUDED_NAMES)
            self.apply_limits()
            self.limits_applied = True
        for torrent in self.app.qbit.torrents():
            if torrent.progress < 1.0:
                self.pending.add(torrent.hash)
            elif torrent.hash in self.pending and torrent.state in SETTLED_STATES:
                self.app.finished(torrent)
                # só depois: se o qBittorrent falhar a meio da verificação, repete-se na próxima volta
                self.pending.discard(torrent.hash)

    def run(self) -> None:
        while True:
            try:
                self.tick()
            except (AppError, OSError, ValueError) as error:
                message = error.message if isinstance(error, AppError) else str(error)
                print(f"vigia: {message}", flush=True)
            time.sleep(WATCH_EVERY)


class Guard(threading.Thread):
    """Faz a triagem dos torrents acabados de adicionar; à parte do Watcher, que pode demorar a arrumar."""

    def __init__(self, app: App) -> None:
        super().__init__(name="guard", daemon=True)
        self.app = app
        self.wake = threading.Event()

    def tick(self) -> bool:
        """Verdadeiro se ainda há torrents por ver (espera pelos metadados)."""
        waiting = [t for t in self.app.qbit.torrents() if TAG_CHECKING in t.tags]
        for torrent in waiting:
            self.app.review(torrent)
        return bool(waiting)

    def run(self) -> None:
        while True:
            busy = False
            try:
                busy = self.tick()
            except (AppError, OSError, ValueError) as error:
                # o Watcher já escreve no log que o qBittorrent não responde
                if not isinstance(error, AppError):
                    print(f"triagem: {error}", flush=True)
            self.wake.wait(GUARD_BUSY_EVERY if busy else GUARD_EVERY)
            self.wake.clear()


def travels_with_video(name: str) -> bool:
    """Legendas e as originais guardadas pelo acerto (Filme.pt-PT.srt.orig) mudam-se com o vídeo."""
    base = name.removesuffix(ORIGINAL_SUFFIX)
    return Path(base).suffix.lower() in SUBTITLE_EXTENSIONS


def glob_escape(text: str) -> str:
    return re.sub(r"([*?\[])", r"[\1]", text)


def _plain(value: object) -> object:
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"não sei mandar {type(value).__name__} em JSON")


ALLOWED_HOSTS = frozenset({f"127.0.0.1:{PORT}", f"localhost:{PORT}"})


class Handler(BaseHTTPRequestHandler):
    app: App
    guard: Guard
    server_version = "torstack"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send(self, status: HTTPStatus, body: bytes, content_type: str, cache: str = "no-store") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value: object, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(value, ensure_ascii=False, default=_plain).encode()
        self._send(status, body, "application/json; charset=utf-8")

    def _guard(self) -> None:
        # contra DNS rebinding e pedidos de outras origens
        if self.headers.get("Host") not in ALLOWED_HOSTS:
            raise AppError(HTTPStatus.FORBIDDEN, "host não permitido")
        origin = self.headers.get("Origin")
        if self.command == "POST":
            if origin is not None and urllib.parse.urlsplit(origin).netloc not in ALLOWED_HOSTS:
                raise AppError(HTTPStatus.FORBIDDEN, "origem não permitida")
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                raise AppError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "esperava JSON")

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length > 16384:
            raise AppError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "pedido grande demais")
        value = json.loads(self.rfile.read(length) or b"{}")
        if not isinstance(value, dict):
            raise AppError(HTTPStatus.BAD_REQUEST, "esperava um objeto JSON")
        return value

    def _handle(self) -> None:
        try:
            self._guard()
            url = urllib.parse.urlsplit(self.path)
            params = {key: values[0] for key, values in urllib.parse.parse_qs(url.query).items()}
            self._route(url.path, params)
        except AppError as error:
            self._json({"error": error.message}, error.status)
        except (ValueError, KeyError, json.JSONDecodeError) as error:
            self._json({"error": f"pedido inválido: {error}"}, HTTPStatus.BAD_REQUEST)

    def _target(self, values: dict[str, Any]) -> VideoTarget:
        """O vídeo de um pedido: da biblioteca ({path}) ou de um torrent ({hash, index})."""
        if "path" in values:
            return self.app.library_target(_str(values["path"]))
        index = values.get("index")
        return self.app.torrent_target(
            _str(values.get("hash")), int(index) if isinstance(index, str) else _int(index)
        )

    def _route(self, path: str, params: dict[str, str]) -> None:
        app = self.app
        match (self.command, path):
            case ("GET", "/"):
                self._send(HTTPStatus.OK, PAGE.read_bytes(), "text/html; charset=utf-8")
            case ("GET", "/api/status"):
                self._json(app.status())
            case ("GET", "/api/search"):
                query = params.get("q", "").strip()
                if not query:
                    raise AppError(HTTPStatus.BAD_REQUEST, "pesquisa vazia")
                category = Category[params.get("cat", "ALL")]
                self._json(asdict(app.search(query, category, params.get("indexer", ""))))
            case ("GET", "/api/indexers"):
                self._json([asdict(indexer) for indexer in app.indexers()])
            case ("POST", "/api/add"):
                link = _str(self._body().get("link"))
                if not link.startswith(("magnet:", "http://127.0.0.1:9117/", "http://localhost:9117/")):
                    raise AppError(HTTPStatus.BAD_REQUEST, "link inválido")
                app.qbit.add(link)
                self.guard.wake.set()
                self._json({"ok": True})
            case ("GET", "/api/torrents"):
                notes = dict(app.auto_notes)
                self._json(
                    [
                        {
                            **asdict(torrent),
                            "note": notes.get(torrent.hash, ""),
                            "checking": TAG_CHECKING in torrent.tags,
                            "safety": asdict(app.verdict_of(torrent)),
                        }
                        for torrent in app.qbit.torrents()
                    ]
                )
            case ("POST", "/api/torrent"):
                body = self._body()
                action = TorrentAction(_str(body.get("action")))
                torrent_hash = _str(body.get("hash"))
                if action is TorrentAction.START and (
                    {TAG_BLOCKED, TAG_CHECKING} & set(app.qbit.torrent(torrent_hash).tags)
                ):
                    raise AppError(HTTPStatus.CONFLICT, "este torrent ainda não passou na verificação")
                app.qbit.act(torrent_hash, action)
                self._json({"ok": True})
            case ("POST", "/api/safety"):
                body = self._body()
                app.resolve_block(_str(body.get("hash")), SafetyChoice(_str(body.get("choice"))))
                self._json({"ok": True})
            case ("GET", "/api/videos"):
                self._json([asdict(video) for video in app.videos(params["hash"])])
            case ("GET", "/api/subtitles"):
                self._json(asdict(app.find_subtitles(self._target(dict(params)))))
            case ("POST", "/api/subtitles"):
                body = self._body()
                try:
                    provider = SubtitleProvider(_str(body.get("provider")) or "opensubtitles")
                except ValueError as error:
                    raise AppError(HTTPStatus.BAD_REQUEST, "fonte de legendas inválida") from error
                saved = app.save_subtitle(
                    self._target(body),
                    provider,
                    str(body.get("file_id", "")),
                    _str(body.get("language")),
                )
                self._json(asdict(saved))
            case ("GET", "/api/embedded"):
                self._json([asdict(track) for track in app.embedded(self._target(dict(params)))])
            case ("POST", "/api/embedded"):
                body = self._body()
                saved_path = app.extract(self._target(body), _int(body.get("stream")))
                self._json({"ok": True, "name": saved_path.name})
            case ("POST", "/api/subsync"):
                body = self._body()
                job = app.sync_subtitle(self._target(body), _str(body.get("subtitle")))
                self._json(asdict(job))
            case ("GET", "/api/subsync"):
                self._json([asdict(job) for job in app.sync_jobs_for(self._target(dict(params)))])
            case ("POST", "/api/play"):
                body = self._body()
                if "path" in body:
                    name = app.play_target(app.library_target(_str(body["path"])))
                else:
                    index = body.get("index")
                    name = app.play(_str(body.get("hash")), None if index is None else _int(index))
                self._json({"ok": True, "name": name})
            case ("POST", "/api/open"):
                body = self._body()
                if "path" in body:
                    folder = app.open_library(_str(body["path"]))
                else:
                    folder = app.open_folder(_str(body.get("hash")))
                self._json({"ok": True, "folder": folder})
            case ("GET", "/api/library"):
                self._json(asdict(app.library()))
            case ("POST", "/api/watched"):
                body = self._body()
                app.mark_watched(app.library_target(_str(body.get("path"))), body.get("watched") is True)
                self._json({"ok": True})
            case ("GET", "/api/info"):
                kind = params.get("kind")
                info = app.info(params.get("name", ""), MediaKind(kind) if kind else None)
                self._json(info.to_json() if info else None)
            case ("GET", "/api/series/search"):
                name = params.get("name", "").strip()
                if not name:
                    raise AppError(HTTPStatus.BAD_REQUEST, "falta o nome da série")
                episode = params.get("episode")
                season = int(params.get("season", "1"))
                wanted = int(episode) if episode else None
                self._json(asdict(app.search_series(name, season, wanted, params.get("indexer", ""))))
            case ("GET", "/api/tmdb/find"):
                media = MediaKind(params.get("kind", "series"))
                found = app.tmdb.find(media, params.get("q", ""))
                self._json([asdict(pick) for pick in app.picks(media, found)])
            case ("GET", "/api/tmdb/discover"):
                media = MediaKind(params.get("kind", "movie"))
                chart = Chart(params.get("chart", "trending"))
                found = app.tmdb.discover(chart, media, int(params.get("page", "1")))
                self._json([asdict(pick) for pick in app.picks(media, found)])
            case ("GET", "/api/tmdb/similar"):
                media = MediaKind(params.get("kind", "movie"))
                found = app.tmdb.similar(media, int(params.get("id", "0")))
                self._json([asdict(pick) for pick in app.picks(media, found)])
            case ("GET", "/api/tmdb/series"):
                self._json(asdict(app.series_view(int(params.get("id", "0")))))
            case ("GET", "/api/tmdb/season"):
                episodes = app.tmdb.season(int(params.get("id", "0")), int(params.get("season", "1")))
                self._json([asdict(episode) for episode in episodes])
            case ("GET", "/api/poster"):
                image = app.poster(
                    MediaKind(params.get("kind", "")), int(params.get("id", "0")), params.get("path", "")
                )
                content_type = "image/png" if image.startswith(b"\x89PNG") else "image/jpeg"
                self._send(HTTPStatus.OK, image, content_type, "private, max-age=604800")
            case _:
                raise AppError(HTTPStatus.NOT_FOUND, "não existe")

    def handle(self) -> None:
        # a página fechou-se a meio de um pedido: não é um erro
        with contextlib.suppress(ConnectionError):
            super().handle()

    def do_GET(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()


def main() -> None:
    parser = argparse.ArgumentParser(description="torstack: página local em http://localhost:8099")
    parser.add_argument("--log", type=Path, help="escreve o log neste ficheiro (pythonw não tem consola)")
    args = parser.parse_args()
    if args.log is not None:
        args.log.parent.mkdir(parents=True, exist_ok=True)
        stream = args.log.open("a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = stream
    app = App(Config.load())
    Handler.app = app
    Watcher(app).start()
    Handler.guard = Guard(app)
    Handler.guard.start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"torstack em http://localhost:{PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
