"""O cliente do TMDB, com cache em disco."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import replace
from http import HTTPStatus
from pathlib import Path
from typing import Any

from torstack.config import TMDB_CACHE, TmdbConfig
from torstack.library.media import (
    POSTER_PATH,
    CachedInfo,
    Chart,
    MediaInfo,
    SeriesInfo,
    TmdbEpisode,
    TmdbPath,
    TmdbSeason,
    with_english,
)
from torstack.names import MediaKind
from torstack.net import USER_AGENT, AppError, as_float, as_int, as_str, fetch, json_object

TMDB_API = "https://api.themoviedb.org/3"
TMDB_IMAGES = "https://image.tmdb.org/t/p/w342"
TMDB_FRESH = 30 * 24 * 3600
# "não encontrei" também fica guardado, mas menos tempo (pode aparecer depois)
TMDB_MISS = 7 * 24 * 3600
TMDB_POSTER_MAX = 2 * 1024 * 1024
# listas (em alta, populares...) e temporadas em curso mudam depressa
TMDB_LIST_FRESH = 12 * 3600
TMDB_SEASON_FRESH = 24 * 3600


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
            return fetch(urllib.request.Request(url, headers=headers), timeout=15)
        except urllib.error.HTTPError as error:
            if error.code == HTTPStatus.UNAUTHORIZED:
                raise AppError(HTTPStatus.BAD_GATEWAY, "o TMDB recusou a chave ([tmdb] api_key)") from error
            if error.code == HTTPStatus.NOT_FOUND:
                raise AppError(HTTPStatus.NOT_FOUND, "o TMDB não tem isto") from error
            raise AppError(HTTPStatus.BAD_GATEWAY, f"o TMDB respondeu {error.code}") from error

    def _api(self, route: str, params: dict[str, str]) -> dict[str, Any]:
        query = urllib.parse.urlencode(params)
        return json_object(self._fetch_url(f"{TMDB_API}/{route}?{query}"))

    @staticmethod
    def cache_key(kind: MediaKind, title: str, year: int | None) -> str:
        text = f"{kind.value}|{' '.join(title.lower().split())}|{year or ''}"
        return hashlib.sha1(text.encode()).hexdigest()

    def poster_file(self, kind: MediaKind, tmdb_id: int) -> Path:
        return self._cache / f"poster-{kind.value}-{tmdb_id}.jpg"

    def _read(self, key: str) -> CachedInfo | None:
        try:
            entry = json_object((self._cache / f"{key}.json").read_bytes())
        except (OSError, ValueError, AppError):
            return None
        info = entry.get("info")
        age = self._clock() - as_float(entry.get("at"))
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
                if isinstance(item, dict) and as_int(item.get("id")) > 0:
                    return as_int(item.get("id"))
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
            if not as_str(details.get("overview")).strip() and self._config.language != "en-US":
                fallback = as_str(self._api(route, {"language": "en-US"}).get("overview"))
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
        if not self.configured or not POSTER_PATH.fullmatch(poster):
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
            entry = json_object((self._cache / name).read_bytes())
            data = entry.get("data")
            if isinstance(data, dict) and 0 <= self._clock() - as_float(entry.get("at")) <= max_age:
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
                if isinstance(item, dict) and as_int(item.get("id")) > 0
            ]
            if not found:
                found = items
            else:
                english = {item.tmdb_id: item.title for item in items}
                found = [with_english(item, english.get(item.tmdb_id, item.title)) for item in found]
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
        info = MediaInfo.from_tmdb(MediaKind.SERIES, details, as_str(english.get("overview")))
        info = replace(info, english=as_str(english.get("name")) or info.title)
        raw = details.get("seasons")
        seasons = [
            TmdbSeason(
                number=as_int(item.get("season_number")),
                name=as_str(item.get("name")),
                episodes=as_int(item.get("episode_count")),
                air_date=as_str(item.get("air_date")),
            )
            for item in (raw if isinstance(raw, list) else [])
            if isinstance(item, dict) and as_int(item.get("season_number")) > 0
        ]
        return SeriesInfo(info=info, seasons=sorted(seasons, key=lambda season: season.number))

    def season(self, tmdb_id: int, number: int) -> list[TmdbEpisode]:
        route = f"tv/{tmdb_id}/season/{number}"
        data = self._cached_api(route, {"language": self._config.language}, TMDB_SEASON_FRESH)
        raw = data.get("episodes")
        episodes = [
            TmdbEpisode(
                number=as_int(item.get("episode_number")),
                name=as_str(item.get("name")),
                air_date=as_str(item.get("air_date")),
                runtime=as_int(item.get("runtime")),
            )
            for item in (raw if isinstance(raw, list) else [])
            if isinstance(item, dict) and as_int(item.get("episode_number")) > 0
        ]
        return sorted(episodes, key=lambda episode: episode.number)
