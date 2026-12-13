"""Os tipos da pesquisa: resultados, notas e falhas das fontes."""

from __future__ import annotations

import base64
import enum
import re
from dataclasses import dataclass
from typing import Any

from torstack.names import ReleaseTag, Resolution, release_tags, resolution_of
from torstack.net import as_int, as_str


class Category(enum.Enum):
    """Categorias do Jackett (códigos Newznab)."""

    ALL = ""
    MOVIES = "2000"
    TV = "5000"
    ANIME = "5070"
    MUSIC = "3000"
    BOOKS = "7000"
    SOFTWARE = "4000"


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


_BTIH = re.compile(r"xt=urn:btih:([0-9a-f]{40}|[a-z2-7]{32})", re.IGNORECASE)


def infohash_of(declared: str, link: str) -> str:
    """Infohash em hex minúsculo (o mesmo torrent em vários indexers dá o mesmo); "" se não se souber."""
    if re.fullmatch(r"[0-9a-fA-F]{40}", declared):
        return declared.lower()
    if not (match := _BTIH.search(link)):
        return ""
    value = match.group(1)
    return value.lower() if len(value) == 40 else base64.b32decode(value.upper()).hex()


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
        title = as_str(item.get("Title"))
        link = as_str(item.get("MagnetUri")) or as_str(item.get("Link"))
        return cls(
            title=title,
            tracker=as_str(item.get("Tracker")),
            category=as_str(item.get("CategoryDesc")),
            size=as_int(item.get("Size")),
            seeders=as_int(item.get("Seeders")),
            peers=as_int(item.get("Peers")),
            published=as_str(item.get("PublishDate")),
            link=link,
            details=as_str(item.get("Details")) or as_str(item.get("Guid")),
            infohash=infohash_of(as_str(item.get("InfoHash")), link),
            resolution=resolution_of(title),
            tags=release_tags(title),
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
