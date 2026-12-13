"""Lê as pastas da biblioteca."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from torstack.library.watch import WatchState
from torstack.names import SAMPLE, SEASON, guess_video, is_video
from torstack.videos import subtitles_beside


@dataclass(frozen=True)
class LibraryVideo:
    path: str
    name: str
    size: int
    episode: int | None
    subtitles: list[str]
    synced: list[str]
    watch: WatchState = field(default_factory=WatchState)


@dataclass(frozen=True)
class LibraryMovie:
    title: str
    folder: str
    added: float
    videos: list[LibraryVideo]


@dataclass(frozen=True)
class LibrarySeason:
    number: int  # 0 = episódios sem temporada (anime com número absoluto)
    episodes: list[LibraryVideo]


@dataclass(frozen=True)
class LibrarySeries:
    title: str
    folder: str
    added: float
    seasons: list[LibrarySeason]


@dataclass(frozen=True)
class Library:
    movies: list[LibraryMovie]
    series: list[LibrarySeries]


def _library_videos(root: Path) -> list[Path]:
    """Os vídeos debaixo de uma pasta, sem escondidos, samples nem symlinks para fora."""
    if not root.is_dir():
        return []
    resolved_root = root.resolve()
    found: list[Path] = []
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if any(part.startswith(".") for part in relative.parts) or SAMPLE.search(path.stem):
            continue
        if not is_video(path.name) or not path.is_file():
            continue
        if not path.resolve().is_relative_to(resolved_root):
            continue
        found.append(path)
    return found


def _library_video(path: Path, watch: dict[str, WatchState]) -> LibraryVideo:
    subtitles, synced = subtitles_beside(path)
    return LibraryVideo(
        path=str(path),
        name=path.name,
        size=path.stat().st_size,
        episode=guess_video(path.name).episode,
        subtitles=subtitles,
        synced=synced,
        # o mpv grava o caminho que lhe deram, e a app dá-lhe sempre o resolvido
        watch=watch.get(str(path.resolve())) or WatchState(),
    )


def _added(paths: list[Path]) -> float:
    return max((path.stat().st_mtime for path in paths), default=0.0)


def _season_of(path: Path, series_folder: Path) -> int:
    if (season := guess_video(path.name).season) is not None:
        return season
    for part in path.relative_to(series_folder).parts[:-1]:
        if match := SEASON.search(part):
            return int(match.group(1) or match.group(2))
    return 0


def scan_library(movies: Path, series: Path, watch: dict[str, WatchState] | None = None) -> Library:
    """Lê as pastas da biblioteca: cada pasta de Filmes é um filme, cada pasta de Séries uma série."""
    watch = watch or {}
    by_movie: dict[Path, list[Path]] = {}
    for path in _library_videos(movies):
        relative = path.relative_to(movies)
        key = movies / relative.parts[0] if len(relative.parts) > 1 else path
        by_movie.setdefault(key, []).append(path)
    movie_list = [
        LibraryMovie(
            title=key.name if key.is_dir() else key.stem,
            folder=str(key if key.is_dir() else key.parent),
            added=_added(paths),
            videos=[_library_video(path, watch) for path in sorted(paths, key=lambda p: -p.stat().st_size)],
        )
        for key, paths in by_movie.items()
    ]

    by_series: dict[str, tuple[Path, list[Path]]] = {}
    for path in _library_videos(series):
        relative = path.relative_to(series)
        if len(relative.parts) > 1:
            folder = series / relative.parts[0]
            title = folder.name
        else:
            folder = series
            title = guess_video(path.name).title
        by_series.setdefault(title, (folder, []))[1].append(path)
    series_list: list[LibrarySeries] = []
    for title, (folder, paths) in by_series.items():
        seasons: dict[int, list[Path]] = {}
        for path in paths:
            seasons.setdefault(_season_of(path, folder), []).append(path)
        series_list.append(
            LibrarySeries(
                title=title,
                folder=str(folder),
                added=_added(paths),
                seasons=[
                    LibrarySeason(
                        number=number,
                        episodes=sorted(
                            (_library_video(path, watch) for path in episodes),
                            key=lambda v: (v.episode is None, v.episode or 0, v.name.casefold()),
                        ),
                    )
                    # a temporada 0 (sem número) fica no fim
                    for number, episodes in sorted(seasons.items(), key=lambda item: (item[0] == 0, item[0]))
                ],
            )
        )
    return Library(
        movies=sorted(movie_list, key=lambda m: m.title.casefold()),
        series=sorted(series_list, key=lambda s: s.title.casefold()),
    )
