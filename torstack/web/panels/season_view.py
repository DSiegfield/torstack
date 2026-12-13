"""O que se vê de uma temporada: episódios, versões de cada um, e o que falta descarregar."""

from __future__ import annotations

from dataclasses import dataclass, field

from torstack.library.media import MediaInfo, TmdbEpisode, TmdbSeason
from torstack.search.filters import Filters
from torstack.search.pool import AddState
from torstack.search.season_session import SeasonHit, SeasonSession
from torstack.search.seasons import ReleaseScope
from torstack.web import text

SCOPE = {ReleaseScope.SEASON: "temporada inteira", ReleaseScope.SEASONS: "várias temporadas"}


@dataclass(frozen=True)
class Show:
    """A série aberta; sem `info` foi escrita à mão (não há TMDB)."""

    name: str
    info: MediaInfo | None = None
    seasons: list[TmdbSeason] = field(default_factory=list)
    have: dict[int, list[int]] = field(default_factory=dict)

    def season(self, number: int) -> TmdbSeason | None:
        return next((season for season in self.seasons if season.number == number), None)


@dataclass(frozen=True)
class Chip:
    """O botão de uma temporada."""

    number: int
    what: str
    title: str
    current: bool


@dataclass(frozen=True)
class EpisodeRow:
    number: int
    known: TmdbEpisode | None
    facts: str
    future: bool
    owned: bool
    options: list[SeasonHit]
    only_hidden: bool  # há torrents, mas os filtros escondem-nos todos

    @property
    def best(self) -> SeasonHit | None:
        return self.options[0] if self.options else None


@dataclass(frozen=True)
class SeasonView:
    """A temporada calculada de uma vez, para os números baterem certo."""

    note: str
    any_hits: bool
    packs: list[SeasonHit]
    rows: list[EpisodeRow]
    missing: list[SeasonHit]


def is_future(season: TmdbSeason) -> bool:
    return not season.air_date or season.air_date > text.today()


def chips(show: Show, current: int) -> list[Chip]:
    return [
        Chip(
            season.number,
            _fact(show, season),
            f"{season.name} · {season.episodes} episódios",
            season.number == current,
        )
        for season in show.seasons
    ]


def _fact(show: Show, season: TmdbSeason) -> str:
    if have := show.have.get(season.number):
        return f"{len(have)}/{season.episodes}"
    if not season.air_date:
        return "sem data"
    return text.iso_day(season.air_date) if is_future(season) else season.air_date[:4]


def season_view(
    show: Show | None,
    number: int,
    episodes: list[TmdbEpisode],
    session: SeasonSession | None,
    filters: Filters,
) -> SeasonView:
    owned = set(show.have.get(number, [])) if show else set()
    every = list(session.hits.values()) if session else []
    hits = session.visible(filters) if session else []
    known = {episode.number: episode for episode in episodes}
    numbers = list(known) or (session.episode_numbers() if session else [])
    rows = [_row(each, known.get(each), each in owned, hits, every) for each in numbers]
    return SeasonView(
        note=_note(session, len(hits), len(owned)) if session else _not_aired(show, number),
        any_hits=bool(every),
        packs=SeasonSession.packs(hits),
        rows=rows,
        missing=[
            row.best
            for row in rows
            if row.best and not row.owned and not row.future and row.best.found.state is AddState.NEW
        ],
    )


def _row(
    number: int, known: TmdbEpisode | None, owned: bool, hits: list[SeasonHit], every: list[SeasonHit]
) -> EpisodeRow:
    future = known is not None and (not known.air_date or known.air_date > text.today())
    facts = ""
    if known is not None:
        aired = ("sai a " if future else "") + text.iso_day(known.air_date) if known.air_date else "sem data"
        facts = text.joined(aired, f"{known.runtime} min" if known.runtime else "")
    options = [hit for hit in hits if hit.brings(number)]
    return EpisodeRow(
        number=number,
        known=known,
        facts=facts,
        future=future,
        owned=owned,
        options=options,
        only_hidden=not options and any(hit.brings(number) for hit in every),
    )


def _note(session: SeasonSession, shown: int, owned: int) -> str:
    if session.error:
        return session.error
    total = len(session.hits)
    found = f"{shown} torrents desta temporada" if total else ""
    if hidden := total - shown:
        found += f" ({hidden} escondidos pelos filtros)"
    return text.joined(
        found,
        f"{owned} episódio{'s' if owned > 1 else ''} já na biblioteca" if owned else "",
        f"à espera de: {', '.join(sorted(session.waiting))}" if session.waiting else "",
        f"sem resposta de: {', '.join(session.failed)}" if session.failed else "",
    )


def _not_aired(show: Show | None, number: int) -> str:
    meta = show.season(number) if show else None
    if meta is None:
        return ""
    if not meta.air_date:
        return "Esta temporada ainda não tem data."
    return f"Esta temporada estreia a {text.iso_day(meta.air_date)}." if is_future(meta) else ""
