"""Para onde vai um torrent acabado e como se chamam os ficheiros lá."""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from torstack.config import LibraryConfig
from torstack.downloads.qbittorrent import TorrentFile
from torstack.names import SAMPLE, SUBTITLE_EXTENSIONS, MediaKind, VideoGuess, guess_video, is_video

# ficheiros que não podem ir para nomes de pastas/ficheiros
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# vídeos maiores do que isto contam como filmes (um pack com vários fica por arrumar)
FEATURE_SIZE = 300 * 1024 * 1024


def clean_name(text: str) -> str:
    text = _UNSAFE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    return text.title() if text.islower() else text


@dataclass(frozen=True)
class Rename:
    old: str
    new: str


@dataclass(frozen=True)
class Placement:
    kind: MediaKind
    title: str
    location: Path
    renames: tuple[Rename, ...]


class NotPlaced(Exception):
    """O torrent fica onde está; a mensagem diz porquê."""


def _without_root(name: str) -> str:
    parts = PurePosixPath(name).parts
    return str(PurePosixPath(*parts[1:])) if len(parts) > 1 else name


def _episode_name(series: str, guess: VideoGuess) -> str:
    if guess.season is not None and guess.episode is not None:
        return f"Temporada {guess.season}/{series} - S{guess.season:02d}E{guess.episode:02d}"
    return f"{series} - {guess.episode:02d}"


def without_group(file_name: str, torrent_name: str) -> str:
    """Tira o grupo do início do nome ("classicalhd-sintel.2010.mkv"), se o torrent acabar nele."""
    path = PurePosixPath(file_name)
    _, dash, group = torrent_name.rpartition("-")
    group = re.sub(r"\[[^\]]*\]$", "", group).strip()  # "-GRUPO[rarbg]"
    prefix = f"{group}-".lower()
    if not dash or not group or " " in group or not path.name.lower().startswith(prefix):
        return file_name
    rest = path.name[len(prefix) :]
    return file_name if not rest or rest.startswith(".") else str(path.with_name(rest))


def plan_placement(torrent_name: str, files: list[TorrentFile], library: LibraryConfig) -> Placement:
    """Para onde vai um torrent acabado e como se chamam os ficheiros lá (caminhos relativos)."""
    videos = [f for f in files if is_video(f.name) and not SAMPLE.search(PurePosixPath(f.name).name)]
    if not videos:
        raise NotPlaced("não tem vídeos")
    by_torrent = guess_video(torrent_name)
    episodes = {f.name: guess_video(without_group(f.name, torrent_name)) for f in videos}
    episodes = {name: guess for name, guess in episodes.items() if guess.episode is not None}
    stems: dict[str, str] = {}  # caminho antigo sem extensão -> novo
    if episodes:
        kind = MediaKind.SERIES
        first = next(iter(episodes.values()))
        # o nome do torrent costuma ter as maiúsculas certas; o do ficheiro serve para o anime solto
        title = clean_name((by_torrent.title if by_torrent.is_series else "") or first.title)
        location = library.series / title
        seasons = {guess.season for guess in episodes.values()}
        base = f"Temporada {seasons.pop()}" if len(seasons) == 1 and None not in seasons else ""
        for name, guess in episodes.items():
            stems[str(PurePosixPath(name).with_suffix(""))] = _episode_name(title, guess)
    else:
        if by_torrent.is_series:
            raise NotPlaced("parece uma série mas não percebi os episódios")
        features = [f for f in videos if f.size >= FEATURE_SIZE]
        if len(features) > 1:
            raise NotPlaced("tem vários filmes")
        main = max(videos, key=lambda f: f.size)
        guess = guess_video(without_group(main.name, torrent_name))
        kind = MediaKind.MOVIE
        name = clean_name(guess.title or by_torrent.title)
        year = guess.year or by_torrent.year
        title = f"{name} ({year})" if year else name
        location = library.movies
        base = title
        stems[str(PurePosixPath(main.name).with_suffix(""))] = f"{title}/{title}"
    renames = []
    for item in files:
        path = PurePosixPath(item.name)
        new = ""
        for old_stem, new_stem in stems.items():
            # o vídeo e as legendas com o mesmo nome (Filme.mkv, Filme.en.srt)
            if item.name.startswith(old_stem) and (
                str(path.with_suffix("")) == old_stem
                or (path.suffix.lower() in SUBTITLE_EXTENSIONS and item.name[len(old_stem)] == ".")
            ):
                new = new_stem + item.name[len(old_stem) :]
                break
        if not new:
            rest = _without_root(item.name)
            new = f"{base}/{rest}" if base else item.name
        renames.append(Rename(old=item.name, new=new))
    return Placement(kind=kind, title=title, location=location, renames=tuple(renames))


def prune_empty(folder: Path, stop: Path) -> None:
    """Apaga as pastas vazias que sobram (rmdir nunca apaga pastas com coisas)."""
    if not folder.is_relative_to(stop) or folder == stop or not folder.is_dir():
        return
    for path in sorted(folder.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if path.is_dir():
            with contextlib.suppress(OSError):
                path.rmdir()
    with contextlib.suppress(OSError):
        folder.rmdir()
