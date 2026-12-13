"""Muda os ficheiros de um torrent acabado para a biblioteca."""

from __future__ import annotations

import shutil
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from torstack.config import LibraryConfig
from torstack.downloads.placement import NotPlaced, Placement, plan_placement, prune_empty
from torstack.downloads.qbittorrent import Qbit, Torrent
from torstack.library.watch import WatchEvent, WatchLog, WatchSource
from torstack.names import VIDEO_EXTENSIONS
from torstack.videos import glob_escape, travels_with_video

MOVE_WAIT = 120


class Organiser:
    def __init__(self, qbit: Qbit, library: LibraryConfig, watch: WatchLog) -> None:
        self.qbit = qbit
        self.library = library
        self.watch = watch

    def organise(self, torrent: Torrent) -> Placement:
        """Muda os ficheiros de um torrent acabado para a biblioteca, com nomes limpos."""
        library = self.library
        default = self.qbit.default_save_path()
        old_root = Path(torrent.save_path)
        if old_root.resolve() != default.resolve():
            raise NotPlaced("já não está na pasta de downloads")
        files = self.qbit.files(torrent.hash)
        placement = plan_placement(torrent.name, files, library)
        for rename in placement.renames:
            target = placement.location / rename.new
            if target.exists() and rename.old != rename.new:
                raise NotPlaced(f"já existe {target}")
        # legendas que a app gravou ao lado dos vídeos (não são do torrent): vão atrás deles
        known = {item.name for item in files}
        extras: list[tuple[Path, str]] = []
        for rename in placement.renames:
            old = PurePosixPath(rename.old)
            if old.suffix.lower() not in VIDEO_EXTENSIONS or old.with_suffix("") == PurePosixPath(rename.new):
                continue
            folder = old_root / old.parent
            for found in folder.glob(f"{glob_escape(old.stem)}.*"):
                relative = str(PurePosixPath(old.parent) / found.name)
                if travels_with_video(found.name) and relative not in known:
                    new_stem = str(PurePosixPath(rename.new).with_suffix(""))
                    extras.append((found, new_stem + found.name[len(old.stem) :]))
        for rename in placement.renames:
            if rename.old != rename.new:
                self.qbit.rename_file(torrent.hash, rename.old, rename.new)
        wanted = {rename.new for rename in placement.renames}
        deadline = time.monotonic() + MOVE_WAIT
        while {item.name for item in self.qbit.files(torrent.hash)} != wanted:
            if time.monotonic() > deadline:
                raise NotPlaced("o qBittorrent não mudou os nomes a tempo")
            time.sleep(0.5)
        placement.location.mkdir(parents=True, exist_ok=True)
        self.qbit.set_location(torrent.hash, placement.location)
        self._wait(
            torrent.hash,
            lambda t: t.state != "moving" and Path(t.save_path).resolve() == placement.location.resolve(),
        )
        self._move_watch(
            [(old_root / rename.old, placement.location / rename.new) for rename in placement.renames]
        )
        for source, new in extras:
            target = placement.location / new
            if source.exists() and not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(source, target)
        # a pasta antiga do torrent fica vazia (ou só com o que já lá estava)
        for rename in placement.renames:
            top = PurePosixPath(rename.old).parts
            if len(top) > 1:
                prune_empty(old_root / top[0], old_root)
        return placement

    def _wait(self, torrent_hash: str, done: Callable[[Torrent], bool]) -> Torrent:
        deadline = time.monotonic() + MOVE_WAIT
        while True:
            torrent = self.qbit.torrent(torrent_hash)
            if done(torrent):
                return torrent
            if time.monotonic() > deadline:
                raise NotPlaced("o qBittorrent demorou demasiado a mexer nos ficheiros")
            time.sleep(1)

    def _move_watch(self, moves: list[tuple[Path, Path]]) -> None:
        """O que já se viu de um vídeo (antes de acabar de descarregar) vai com ele para a biblioteca."""
        states = self.watch.states()
        for old, new in moves:
            old_key, new_key = str(old.resolve()), str(new.resolve())
            if old_key in states and old_key != new_key:
                self.watch.append(
                    WatchEvent(source=WatchSource.MOVED, path=new_key, at=time.time(), moved_from=old_key)
                )
