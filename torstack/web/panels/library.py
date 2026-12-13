"""A biblioteca: continuar a ver, e a grelha de filmes e séries."""

from __future__ import annotations

from dataclasses import dataclass, replace
from http import HTTPStatus

from torstack.library.infos import InfoReply
from torstack.library.media import MediaInfo
from torstack.library.scan import Library, LibraryMovie, LibrarySeries, LibraryVideo
from torstack.library.shelf import (
    Continue,
    LibrarySort,
    ShelfFilters,
    arrange,
    continue_list,
    episodes_of,
    progress,
    seen,
    started,
)
from torstack.names import MediaKind
from torstack.net import AppError
from torstack.web.live import Region
from torstack.web.panels.context import Context
from torstack.web.text import joined, plural, short_id, size

type Title = LibraryMovie | LibrarySeries

SORTS = {LibrarySort.ADDED: "Mais recentes", LibrarySort.NAME: "Nome", LibrarySort.RATING: "Nota"}


def kind_of(title: Title) -> MediaKind:
    return MediaKind.MOVIE if isinstance(title, LibraryMovie) else MediaKind.SERIES


def videos_of(title: Title, season: int | None = None) -> list[LibraryVideo]:
    """Os vídeos de um título; nas séries, pode ser só uma temporada."""
    if isinstance(title, LibraryMovie):
        return title.videos
    return [episode.video for episode in episodes_of(title) if season in (None, episode.season)]


def title_id(title: Title) -> str:
    return short_id(f"{kind_of(title).value}|{title.title}")


def subtitles_note(videos: list[LibraryVideo]) -> str:
    count = sum(bool(video.subtitles) for video in videos)
    if count == 0:
        return "sem legendas"
    return "com legendas" if count == len(videos) else f"{count} de {len(videos)} com legendas"


@dataclass(frozen=True)
class Tile:
    """Uma capa da grelha."""

    id: str
    title: str
    extra: str
    seen: bool
    flags: list[str]
    progress: float
    info: MediaInfo | None


@dataclass(frozen=True)
class LibraryView:
    note: str
    continues: list[Continue]
    movies: list[Tile]
    series: list[Tile]
    no_movies: str
    no_series: str


class LibraryPanel:
    def __init__(self, context: Context) -> None:
        self._context = context
        self.library: Library | None = None
        self.text = ""

    # ---------- o que o template lê ----------

    def info(self, title: Title) -> InfoReply:
        if not self._context.tmdb:
            return InfoReply(ready=True)
        return self._context.app.infos.get(title.title, kind_of(title), self._info_arrived)

    def view(self) -> LibraryView | None:
        library, prefs = self.library, self._context.prefs
        if library is None:
            return None
        filters = ShelfFilters(self.text, prefs.library_unseen, prefs.library_no_subtitles)
        movies = arrange([m for m in library.movies if filters.movie(m)], prefs.library_sort, self._rating)
        series = arrange([s for s in library.series if filters.series(s)], prefs.library_sort, self._rating)
        total, shown = len(library.movies) + len(library.series), len(movies) + len(series)
        return LibraryView(
            note=joined(
                f"{len(library.movies)} filmes · {len(library.series)} séries" if total else "",
                f"a mostrar {shown}" if filters.active and shown < total else "",
            ),
            continues=[] if self.text.strip() else continue_list(library),
            movies=[self._tile(movie) for movie in movies],
            series=[self._tile(each) for each in series],
            no_movies=self._empty(bool(library.movies), "filmes"),
            no_series=self._empty(bool(library.series), "séries"),
        )

    @staticmethod
    def _empty(any_at_all: bool, what: str) -> str:
        return "Nada com estes filtros." if any_at_all else f"Ainda não há {what} na biblioteca."

    def _rating(self, title: Title) -> float:
        info = self.info(title).info
        return info.rating if info and info.votes else -1.0

    def _tile(self, title: Title) -> Tile:
        videos = videos_of(title)
        watched = sum(seen(video) for video in videos)
        done = bool(videos) and watched == len(videos)
        single = isinstance(title, LibraryMovie) and len(videos) == 1
        flags = []
        if done:
            flags.append("visto")
        elif not single and any(seen(video) or started(video) for video in videos):
            flags.append(f"{watched} de {len(videos)} vistos")
        if missing := sum(not video.subtitles for video in videos):
            flags.append("sem legendas" if missing == len(videos) else "faltam legendas")
        if isinstance(title, LibraryMovie):
            total = size(sum(video.size for video in videos))
            extra = joined(total, f"{len(videos)} vídeos" if len(videos) > 1 else "")
        else:
            left = len(videos) - watched
            extra = joined(
                plural(len(videos), "episódio", "episódios"), f"{left} por ver" if watched and left else ""
            )
        return Tile(
            id=title_id(title),
            title=title.title,
            extra=extra,
            seen=done,
            flags=flags,
            progress=progress(videos[0]) if single else 0.0,
            info=self.info(title).info,
        )

    # ---------- ações ----------

    def refresh(self) -> None:
        """Volta a ler as pastas (e o que se viu entretanto no mpv)."""
        self.library = self._context.app.library.contents()
        self._context.changed(Region.LIBRARY, Region.INFO)

    def open(self) -> None:
        self._context.app.infos.forget_failures()
        self.refresh()

    def filter(self, text: str, sort: LibrarySort, unseen: bool, no_subtitles: bool) -> None:
        self.text = text
        self._context.save(
            replace(
                self._context.prefs,
                library_sort=sort,
                library_unseen=unseen,
                library_no_subtitles=no_subtitles,
            )
        )
        self._context.changed(Region.LIBRARY)

    def _titles(self) -> list[Title]:
        library = self.library or self._context.app.library.contents()
        return [*library.movies, *library.series]

    def title(self, wanted: str) -> Title:
        for title in self._titles():
            if title_id(title) == wanted:
                return title
        raise AppError(HTTPStatus.NOT_FOUND, "já não está na biblioteca")

    @staticmethod
    def seasons(title: Title) -> list[int]:
        return [] if isinstance(title, LibraryMovie) else [season.number for season in title.seasons]

    def video(self, wanted: str) -> tuple[Title, int, LibraryVideo]:
        """O título, a temporada (0 num filme) e o vídeo."""
        for title in self._titles():
            for season in self.seasons(title) or [0]:
                for video in videos_of(title, season):
                    if short_id(video.path) == wanted:
                        return title, season, video
        raise AppError(HTTPStatus.NOT_FOUND, "esse vídeo já não está na biblioteca")

    def mark(self, videos: list[LibraryVideo], watched: bool) -> None:
        library = self._context.app.library
        try:
            for video in videos:
                library.mark_watched(library.target(video.path), watched)
        finally:
            self.refresh()

    def _info_arrived(self) -> None:
        self._context.changed(Region.LIBRARY, Region.INFO)
