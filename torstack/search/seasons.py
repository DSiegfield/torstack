"""Pesquisa por temporada: perceber que episódios traz cada torrent."""

from __future__ import annotations

import enum
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from torstack.config import Config
from torstack.names import guess_video, same_show, word_pattern
from torstack.search.jackett import search_indexer
from torstack.search.models import Category, IndexerFailure, SearchResult


class ReleaseScope(enum.Enum):
    """O que um torrent traz da temporada procurada."""

    EPISODE = "episode"  # um episódio (ou uns poucos seguidos)
    SEASON = "season"  # a temporada inteira
    SEASONS = "seasons"  # várias temporadas ou a série toda, incluindo esta


# "S01-S03", "S01-03", "Seasons 1-3", "Temporadas 1 a 3"
_SEASON_SPAN = word_pattern(
    r"s(\d{1,2})[ ._]?-[ ._]?s?(\d{1,2})"
    r"|(?:seasons?|temporadas?)[ ._-]?(\d{1,2})[ ._]?(?:-|to|a|&)[ ._]?(\d{1,2})"
)
# "S02E01-E03", "S02E01-03" (não "S02E05 - 720p")
_EPISODE_SPAN = re.compile(r"[Ss](\d{1,2})[ ._-]?[Ee](\d{1,3})-[Ee]?(\d{1,3})(?![\dpPiI])")
_COMPLETE_SERIES = word_pattern(r"(?:the[ ._-])?complete[ ._-]series|all[ ._-]seasons|s[ée]rie[ ._-]completa")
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


def search_season(config: Config, series: str, season: int, episode: int | None, indexer: str) -> SeriesReply:
    """As pesquisas de uma temporada (ou episódio) num indexer, só com o que é dessa temporada."""
    queries = series_queries(series, season, episode)
    with ThreadPoolExecutor(max_workers=len(queries)) as pool:
        replies = list(pool.map(lambda query: search_indexer(config, query, Category.TV, indexer), queries))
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
