"""A estante: o que se vê a seguir, o que está a meio, e os filtros e a ordem da biblioteca."""

from __future__ import annotations

import enum
from collections.abc import Callable
from dataclasses import dataclass

from torstack.library.scan import Library, LibraryMovie, LibrarySeries, LibraryVideo

CONTINUE_MAX = 8


class LibrarySort(enum.Enum):
    ADDED = "added"
    NAME = "name"
    RATING = "rating"


def started(video: LibraryVideo) -> bool:
    return video.watch.position > 0


def seen(video: LibraryVideo) -> bool:
    return video.watch.watched


def progress(video: LibraryVideo) -> float:
    """Que parte já se viu, em percentagem (0 = não está a meio ou não se sabe)."""
    if not started(video) or not video.watch.duration:
        return 0.0
    return round(min(100.0, 100 * video.watch.position / video.watch.duration), 1)


@dataclass(frozen=True)
class Episode:
    season: int
    video: LibraryVideo
    resume: bool = False

    @property
    def label(self) -> str:
        """ "S01E02", ou o nome do ficheiro quando não se sabe o número."""
        if self.video.episode is None:
            return self.video.name.rsplit(".", 1)[0]
        number = f"E{self.video.episode:02d}"
        return f"S{self.season:02d}{number}" if self.season else number


def episodes_of(series: LibrarySeries) -> list[Episode]:
    """Os episódios pela ordem certa, cada um com a sua temporada."""
    return [
        Episode(season.number, video)
        for season in sorted(series.seasons, key=lambda s: s.number)
        for video in sorted(season.episodes, key=lambda v: (v.episode or 0, v.name.casefold()))
    ]


def next_episode(series: LibrarySeries) -> Episode | None:
    """O episódio a meio; senão, o primeiro por ver depois do último em que se mexeu."""
    episodes = episodes_of(series)
    last = -1
    for index, episode in enumerate(episodes):
        at = episode.video.watch.at
        if at and (last < 0 or at >= episodes[last].video.watch.at):
            last = index
    if last >= 0 and started(episodes[last].video) and not seen(episodes[last].video):
        return Episode(episodes[last].season, episodes[last].video, resume=True)
    unseen = [episode for episode in episodes[last + 1 :] if not seen(episode.video)]
    unseen += [episode for episode in episodes if not seen(episode.video)]
    return unseen[0] if unseen else None


@dataclass(frozen=True)
class Continue:
    """Um cartão de "Continuar a ver": um vídeo a meio ou o próximo episódio."""

    label: str
    video: LibraryVideo
    at: float
    resume: bool


def continue_list(library: Library) -> list[Continue]:
    out = [
        Continue(movie.title, video, video.watch.at, resume=True)
        for movie in library.movies
        for video in movie.videos
        if started(video)
    ]
    for series in library.series:
        episodes = episodes_of(series)
        out += [
            Continue(f"{series.title} · {e.label}", e.video, e.video.watch.at, resume=True)
            for e in episodes
            if started(e.video)
        ]
        # uma série que se anda a ver: o próximo episódio também entra na fila
        at = max((e.video.watch.at for e in episodes if seen(e.video)), default=0.0)
        following = next_episode(series)
        if at and following and not following.resume:
            out.append(Continue(f"{series.title} · {following.label}", following.video, at, resume=False))
    return sorted(out, key=lambda item: -item.at)[:CONTINUE_MAX]


@dataclass(frozen=True)
class ShelfFilters:
    text: str = ""
    unseen: bool = False
    no_subtitles: bool = False

    @property
    def active(self) -> bool:
        return bool(self.text.strip() or self.unseen or self.no_subtitles)

    def _matches(self, name: str) -> bool:
        return all(word in name.casefold() for word in self.text.casefold().split())

    def _keeps(self, videos: list[LibraryVideo]) -> bool:
        return (not self.unseen or any(not seen(v) for v in videos)) and (
            not self.no_subtitles or any(not v.subtitles for v in videos)
        )

    def movie(self, movie: LibraryMovie) -> bool:
        return self._matches(movie.title) and self._keeps(movie.videos)

    def series(self, series: LibrarySeries) -> bool:
        videos = [episode.video for episode in episodes_of(series)]
        named = self._matches(series.title) or any(self._matches(video.name) for video in videos)
        return named and self._keeps(videos)


def arrange[T: LibraryMovie | LibrarySeries](
    items: list[T], sort: LibrarySort, rating: Callable[[T], float]
) -> list[T]:
    """Pela ordem pedida; `rating` dá a nota do TMDB (-1 = sem nota)."""
    match sort:
        case LibrarySort.NAME:
            return sorted(items, key=lambda item: item.title.casefold())
        case LibrarySort.ADDED:
            return sorted(items, key=lambda item: -item.added)
        case LibrarySort.RATING:
            return sorted(items, key=lambda item: (-rating(item), -item.added))
