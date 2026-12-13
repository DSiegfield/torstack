"""O diálogo de informação: um torrent da pesquisa, um título da biblioteca ou um de Descobrir."""

from __future__ import annotations

from dataclasses import dataclass

from torstack.library.infos import InfoReply
from torstack.library.media import MediaInfo, Pick
from torstack.library.scan import LibraryMovie, LibrarySeason, LibrarySeries, LibraryVideo
from torstack.library.shelf import Episode, episodes_of, next_episode, seen, started
from torstack.net import AppError
from torstack.web import text
from torstack.web.live import Region
from torstack.web.panels.context import Context
from torstack.web.panels.library import LibraryPanel, Title, subtitles_note
from torstack.web.render import watch_note


def media_name(info: MediaInfo) -> str:
    """ "Ruptura · Severance (2022)"."""
    english = f" · {info.english}" if info.english and info.english != info.title else ""
    return f"{info.title}{english}" + (f" ({info.year})" if info.year else "")


def season_name(number: int) -> str:
    return f"Temporada {number}" if number else "Episódios"


@dataclass(frozen=True)
class SeasonView:
    number: int
    name: str
    episodes: list[Episode]
    summary: str
    all_seen: bool
    open: bool


@dataclass(frozen=True)
class MovieView:
    id: str
    title: LibraryMovie
    status: str
    single: LibraryVideo | None
    resume: bool
    all_seen: bool


@dataclass(frozen=True)
class SeriesDialogView:
    id: str
    title: LibrarySeries
    following: Episode | None
    seasons: list[SeasonView]


class InfoPanel:
    def __init__(self, context: Context, library: LibraryPanel) -> None:
        self._context = context
        self._library = library
        self.release = ""  # o nome de um torrent
        self.title_id = ""  # um título da biblioteca
        self.pick: Pick | None = None  # de Descobrir
        self.opening = 0

    def _set(self, *, release: str = "", title_id: str = "", pick: Pick | None = None) -> None:
        self.release, self.title_id, self.pick = release, title_id, pick
        self.opening += 1
        self._context.open_dialog(Region.INFO, "dlgInfo")

    def open_release(self, name: str) -> None:
        self._set(release=name)

    def open_title(self, wanted: str) -> None:
        self._library.title(wanted)  # se já não existe, o erro sai aqui
        self._set(title_id=wanted)

    def open_pick(self, pick: Pick) -> None:
        self._set(pick=pick)

    # ---------- o que o template lê ----------

    @property
    def tmdb(self) -> bool:
        return self._context.tmdb

    @staticmethod
    def media_name(info: MediaInfo) -> str:
        return media_name(info)

    def release_info(self) -> InfoReply:
        return self._context.app.infos.get(self.release, None, self._changed)

    def title(self) -> Title | None:
        try:
            return self._library.title(self.title_id)
        except AppError:
            return None  # apagou-se com o diálogo aberto

    def title_info(self, title: Title) -> InfoReply:
        return self._library.info(title)

    def movie(self, title: Title) -> MovieView | None:
        if not isinstance(title, LibraryMovie):
            return None
        videos = title.videos
        single = videos[0] if len(videos) == 1 else None
        total = text.size(sum(video.size for video in videos))
        added = f"adicionado {text.day(title.added)}" if title.added else ""
        if single:
            status = text.joined(watch_note(single), total, subtitles_note(videos), added)
        else:
            status = text.joined(f"{len(videos)} vídeos", total, subtitles_note(videos))
        return MovieView(
            id=self.title_id,
            title=title,
            status=status,
            single=single,
            resume=single is not None and started(single),
            all_seen=all(seen(video) for video in videos),
        )

    def series(self, title: Title) -> SeriesDialogView | None:
        if not isinstance(title, LibrarySeries):
            return None
        following = next_episode(title)
        current = following.season if following else None
        seasons = sorted(title.seasons, key=lambda season: season.number)
        return SeriesDialogView(
            id=self.title_id,
            title=title,
            following=following,
            seasons=[self._season(title, s, len(seasons) == 1 or s.number == current) for s in seasons],
        )

    @staticmethod
    def _season(title: LibrarySeries, season: LibrarySeason, is_open: bool) -> SeasonView:
        episodes = [episode for episode in episodes_of(title) if episode.season == season.number]
        videos = [episode.video for episode in episodes]
        watched = sum(seen(video) for video in videos)
        name = season_name(season.number)
        return SeasonView(
            number=season.number,
            name=name,
            episodes=episodes,
            summary=text.joined(
                name,
                text.plural(len(videos), "episódio", "episódios"),
                f"{watched} vistos" if watched else "por ver",
                subtitles_note(videos),
            ),
            all_seen=watched == len(videos),
            open=is_open,
        )

    def _changed(self) -> None:
        self._context.changed(Region.INFO)
