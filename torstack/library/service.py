"""A biblioteca: o que há, o que se viu e o que o TMDB sabe dela."""

from __future__ import annotations

import time
from http import HTTPStatus
from pathlib import Path

from torstack.config import LibraryConfig
from torstack.library.media import MediaInfo, Pick, SeasonHave, SeriesView
from torstack.library.scan import Library, scan_library
from torstack.library.tmdb import Tmdb
from torstack.library.watch import WatchEvent, WatchLog, WatchSource
from torstack.names import MediaKind, guess_video, is_video, same_show, title_key
from torstack.net import AppError
from torstack.videos import VideoTarget


class LibraryService:
    def __init__(self, folders: LibraryConfig, watch: WatchLog, tmdb: Tmdb) -> None:
        self.folders = folders
        self.watch = watch
        self.tmdb = tmdb

    def contents(self) -> Library:
        folders = self.folders
        return scan_library(folders.movies, folders.series, self.watch.states())

    def _inside(self, raw: str) -> Path:
        """Um caminho dentro das pastas da biblioteca (nunca fora, nem por symlink nem por ..)."""
        path = Path(raw)
        if not path.is_absolute():
            raise AppError(HTTPStatus.BAD_REQUEST, "caminho inválido")
        resolved = path.resolve()
        roots = (self.folders.movies.resolve(), self.folders.series.resolve())
        if not any(resolved.is_relative_to(root) for root in roots):
            raise AppError(HTTPStatus.FORBIDDEN, "caminho fora da biblioteca")
        if not resolved.exists():
            raise AppError(HTTPStatus.NOT_FOUND, "já não existe")
        return resolved

    def target(self, raw: str) -> VideoTarget:
        path = self._inside(raw)
        if not path.is_file() or not is_video(path.name):
            raise AppError(HTTPStatus.BAD_REQUEST, "não é um vídeo")
        return VideoTarget(path=path, complete=True)

    def folder(self, raw: str) -> Path:
        path = self._inside(raw)
        return path if path.is_dir() else path.parent

    def mark_watched(self, target: VideoTarget, watched: bool) -> None:
        self.watch.append(
            WatchEvent(
                source=WatchSource.MANUAL, path=str(target.path.resolve()), at=time.time(), watched=watched
            )
        )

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

    def picks(self, kind: MediaKind, items: list[MediaInfo]) -> list[Pick]:
        library = self.contents()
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
        for series in self.contents().series:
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
