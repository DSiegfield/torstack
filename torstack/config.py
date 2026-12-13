"""O app.toml (fronteira tipada) e onde ficam os ficheiros da app."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from torstack.names import ReleaseTag, Resolution

# TORSTACK_HOME junta tudo numa pasta (no Windows, D:\\Torstack\\app); sem ela, as pastas XDG
_HOME = os.environ.get("TORSTACK_HOME")
CONFIG_PATH = Path(_HOME) / "app.toml" if _HOME else Path.home() / ".config/torstack/app.toml"
WATCH_LOG = (
    Path(_HOME) / "watch.jsonl"
    if _HOME
    else Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "torstack/watch.jsonl"
)
# as pesquisas que correram bem e mal em cada fonte (pausas e histórico)
HEALTH_LOG = WATCH_LOG.with_name("health.db")
PREFS = WATCH_LOG.with_name("prefs.json")
# só o Jackett o usa (configura-se lá); aqui é para saber se está de pé
BYPARR_URL = "http://127.0.0.1:8191"
TMDB_CACHE = (
    Path(_HOME) / "cache/tmdb"
    if _HOME
    else Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "torstack/tmdb"
)
JACKETT_DIR = Path.home() / ".config/Jackett"
VIDEOS = Path.home() / "Videos"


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


@dataclass(frozen=True)
class TmdbConfig:
    """Capas e sinopses do TMDB: chave v3 (api_key) ou token de leitura v4 ("eyJ...")."""

    api_key: str = ""
    language: str = "pt-PT"

    @property
    def configured(self) -> bool:
        return bool(self.api_key)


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
