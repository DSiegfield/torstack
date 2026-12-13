"""Os tipos do TMDB: filmes, séries, temporadas e listas."""

from __future__ import annotations

import enum
import re
from dataclasses import asdict, dataclass, replace
from http import HTTPStatus
from typing import Any

from torstack.names import MediaKind
from torstack.net import AppError, as_float, as_int, as_str

POSTER_PATH = re.compile(r"/[A-Za-z0-9_-]+\.(?:jpg|png)")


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
        tmdb_id = as_int(details.get("id"))
        if tmdb_id <= 0:
            raise AppError(HTTPStatus.BAD_GATEWAY, "resposta do TMDB sem id")
        if kind is MediaKind.MOVIE:
            title, date, runtime = (
                as_str(details.get("title")),
                as_str(details.get("release_date")),
                as_int(details.get("runtime")),
            )
        else:
            runs = details.get("episode_run_time")
            first_run = runs[0] if isinstance(runs, list) and runs else 0
            title, date, runtime = (
                as_str(details.get("name")),
                as_str(details.get("first_air_date")),
                as_int(first_run),
            )
        genres = details.get("genres")
        poster = as_str(details.get("poster_path"))
        return cls(
            tmdb_id=tmdb_id,
            kind=kind,
            title=title,
            year=int(date[:4]) if re.match(r"\d{4}", date) else None,
            overview=as_str(details.get("overview")).strip() or overview.strip(),
            rating=round(as_float(details.get("vote_average")), 1),
            votes=as_int(details.get("vote_count")),
            runtime=runtime,
            genres=[
                as_str(genre.get("name"))
                for genre in (genres if isinstance(genres, list) else [])
                if isinstance(genre, dict) and as_str(genre.get("name"))
            ],
            poster=poster if POSTER_PATH.fullmatch(poster) else "",
            url=f"https://www.themoviedb.org/{TmdbPath.of(kind).value}/{tmdb_id}",
        )

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> MediaInfo:
        """O que a própria app gravou na cache (to_json)."""
        year = data.get("year")
        genres = data.get("genres")
        poster = as_str(data.get("poster"))
        return cls(
            tmdb_id=as_int(data.get("tmdb_id")),
            kind=MediaKind(as_str(data.get("kind"))),
            title=as_str(data.get("title")),
            year=year if isinstance(year, int) and not isinstance(year, bool) else None,
            overview=as_str(data.get("overview")),
            rating=as_float(data.get("rating")),
            votes=as_int(data.get("votes")),
            runtime=as_int(data.get("runtime")),
            genres=[as_str(genre) for genre in (genres if isinstance(genres, list) else []) if as_str(genre)],
            poster=poster if POSTER_PATH.fullmatch(poster) else "",
            url=as_str(data.get("url")),
            english=as_str(data.get("english")),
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


def with_english(info: MediaInfo, english: str) -> MediaInfo:
    """Junta o título em inglês; sem tradução, o TMDB dá o original ("ゴジラ-0.0") e fica o inglês."""
    if not re.search(r"[A-Za-zÀ-ÿ]", info.title) and english:
        return replace(info, title=english, english=english)
    return replace(info, english=english)
