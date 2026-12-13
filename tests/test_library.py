"""Testes: a leitura da biblioteca e os vistos."""

from __future__ import annotations

import contextlib
import tempfile
import unittest
from pathlib import Path

from torstack.config import LibraryConfig, TmdbConfig
from torstack.library.scan import scan_library
from torstack.library.service import LibraryService
from torstack.library.tmdb import Tmdb
from torstack.library.watch import WatchEvent, WatchLog, WatchSource, WatchState, fold_watch
from torstack.net import AppError


class LibraryScan(unittest.TestCase):
    def _touch(self, path: Path, size: int = 10) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        return path

    def test_groups_movies_and_series(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            movies, series = root / "Filmes", root / "Séries"
            dune = self._touch(movies / "Dune (2021)" / "Dune (2021).mkv", 50)
            self._touch(movies / "Dune (2021)" / "Dune (2021).pt-PT.srt")
            self._touch(movies / "Dune (2021)" / "Dune (2021).en.srt.orig")
            self._touch(movies / "Dune (2021)" / "Dune (2021).en.srt")
            self._touch(movies / "Dune (2021)" / "sample.mkv")
            self._touch(movies / "Alien (1979).mp4")
            self._touch(movies / ".escondido" / "x.mkv")
            self._touch(series / "Severance" / "Temporada 2" / "Severance - S02E01.mkv")
            self._touch(series / "Severance" / "Temporada 1" / "Severance - S01E10.mkv")
            self._touch(series / "Severance" / "Temporada 1" / "Severance - S01E02.mkv")
            self._touch(series / "Frieren" / "Frieren - 03.mkv")
            self._touch(series / "Frieren" / "Extras" / "Season 1" / "Making of.mkv")
            library = scan_library(movies, series)

        self.assertEqual([m.title for m in library.movies], ["Alien (1979)", "Dune (2021)"])
        dune_entry = library.movies[1]
        self.assertEqual([v.name for v in dune_entry.videos], ["Dune (2021).mkv"])
        self.assertEqual(dune_entry.videos[0].path, str(dune))
        self.assertEqual(dune_entry.videos[0].subtitles, ["Dune (2021).en.srt", "Dune (2021).pt-PT.srt"])
        self.assertEqual(dune_entry.videos[0].synced, ["Dune (2021).en.srt"])
        self.assertEqual(library.movies[0].folder, str(movies))

        self.assertEqual([s.title for s in library.series], ["Frieren", "Severance"])
        severance = library.series[1]
        self.assertEqual([s.number for s in severance.seasons], [1, 2])
        self.assertEqual([e.episode for e in severance.seasons[0].episodes], [2, 10])
        frieren = library.series[0]
        # a pasta "Season 1" dá temporada; sem número fica no fim (0)
        self.assertEqual([s.number for s in frieren.seasons], [1, 0])
        self.assertEqual(frieren.seasons[1].episodes[0].episode, 3)

    def test_loose_series_files_group_by_title(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            series = Path(folder) / "Séries"
            self._touch(series / "Show.S01E01.1080p.mkv")
            self._touch(series / "Show.S01E02.1080p.mkv")
            library = scan_library(Path(folder) / "Filmes", series)
        self.assertEqual(len(library.series), 1)
        self.assertEqual(library.series[0].title, "Show")
        self.assertEqual(len(library.series[0].seasons[0].episodes), 2)

    def test_library_target_stays_inside(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            folders = LibraryConfig(movies=root / "Filmes", series=root / "Séries")
            library = LibraryService(folders, WatchLog(root / "watch.jsonl"), Tmdb(TmdbConfig()))
            video = self._touch(root / "Filmes" / "A" / "A.mkv")
            outside = self._touch(root / "fora.mkv")
            # no Windows sem modo de programador não se criam symlinks: testa-se o resto
            with contextlib.suppress(OSError):
                (root / "Filmes" / "link.mkv").symlink_to(outside)
            linked = (root / "Filmes" / "link.mkv").is_symlink()
            self._touch(root / "Filmes" / "A" / "notas.txt")

            self.assertTrue(library.target(str(video)).complete)
            for bad, status in [
                (str(outside), 403),
                *([(str(root / "Filmes" / "link.mkv"), 403)] if linked else []),
                (str(root / "Filmes" / ".." / "fora.mkv"), 403),
                ("Filmes/A/A.mkv", 400),
                (str(root / "Filmes" / "A" / "notas.txt"), 400),
                (str(root / "Filmes" / "nada.mkv"), 404),
            ]:
                with self.subTest(bad=bad), self.assertRaises(AppError) as caught:
                    library.target(bad)
                self.assertEqual(caught.exception.status, status)
            # a pasta abre-se, mas só dentro da biblioteca
            with self.assertRaises(AppError):
                library.folder(str(root))


def _mpv(path: str, at: float, position: float, duration: float = 1000.0, eof: bool = False) -> WatchEvent:
    return WatchEvent(source=WatchSource.MPV, path=path, at=at, position=position, duration=duration, eof=eof)


class Watched(unittest.TestCase):
    def test_fold(self) -> None:
        states = fold_watch([_mpv("/a.mkv", 1, 300)])
        self.assertEqual(states["/a.mkv"], WatchState(watched=False, position=300, duration=1000, at=1))
        # perto do fim (créditos) conta como visto e volta ao início
        states = fold_watch([_mpv("/a.mkv", 1, 300), _mpv("/a.mkv", 2, 950)])
        self.assertEqual(states["/a.mkv"], WatchState(watched=True, position=0, duration=1000, at=2))
        # rever a meio guarda a posição e continua visto
        states = fold_watch([_mpv("/a.mkv", 1, 10, eof=True), _mpv("/a.mkv", 2, 120)])
        self.assertTrue(states["/a.mkv"].watched)
        self.assertEqual(states["/a.mkv"].position, 120)
        # à mão: visto/por ver, sempre do início
        unmark = WatchEvent(source=WatchSource.MANUAL, path="/a.mkv", at=3, watched=False)
        states = fold_watch([_mpv("/a.mkv", 1, 120), unmark])
        self.assertEqual((states["/a.mkv"].watched, states["/a.mkv"].position), (False, 0))
        # a arrumação muda o vídeo de sítio e o estado vai com ele
        moved = WatchEvent(source=WatchSource.MOVED, path="/b.mkv", at=4, moved_from="/a.mkv")
        states = fold_watch([_mpv("/a.mkv", 1, 120), moved])
        self.assertNotIn("/a.mkv", states)
        self.assertEqual(states["/b.mkv"].position, 120)

    def test_log_ignores_broken_lines(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            log = WatchLog(Path(folder) / "sub" / "watch.jsonl")
            self.assertEqual(log.states(), {})
            log.append(_mpv("/a.mkv", 1, 300))
            with log.path.open("a", encoding="utf-8") as handle:
                handle.write("não é json\n")
                handle.write('{"source": "outra", "path": "/c.mkv"}\n')
                handle.write('{"source": "mpv", "path": "/b.mkv", "at": 5, "position": 58, "duration": 60}\n')
                handle.write('{"source": "mpv", "path": "/x.mkv", "at": 6, "pos')  # o mpv fechou a meio
            states = log.states()
        self.assertEqual(set(states), {"/a.mkv", "/b.mkv"})
        self.assertTrue(states["/b.mkv"].watched)
        self.assertEqual(WatchEvent.from_json(_mpv("/a.mkv", 1, 2).to_json()), _mpv("/a.mkv", 1, 2))

    def test_library_carries_the_state(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            movies = Path(folder) / "Filmes"
            video = movies / "Dune (2021)" / "Dune (2021).mkv"
            video.parent.mkdir(parents=True)
            video.write_bytes(b"x")
            state = WatchState(watched=True, at=5)
            library = scan_library(movies, Path(folder) / "Séries", {str(video.resolve()): state})
        self.assertEqual(library.movies[0].videos[0].watch, state)

    def test_marking_writes_the_resolved_path(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            folders = LibraryConfig(movies=root / "Filmes", series=root / "Séries")
            library = LibraryService(folders, WatchLog(root / "watch.jsonl"), Tmdb(TmdbConfig()))
            video = root / "Filmes" / "A" / "A.mkv"
            video.parent.mkdir(parents=True)
            video.write_bytes(b"x")
            library.mark_watched(library.target(str(root / "Filmes" / "." / "A" / "A.mkv")), True)
            self.assertTrue(library.contents().movies[0].videos[0].watch.watched)
