"""Testes: a arrumação dos downloads."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from torstack.config import LibraryConfig
from torstack.downloads.placement import NotPlaced, Placement, clean_name, plan_placement, without_group
from torstack.downloads.qbittorrent import Torrent, TorrentFile
from torstack.names import GB, MediaKind
from torstack.videos import glob_escape, travels_with_video

MB = 1024**2


def _files(*items: tuple[str, int]) -> list[TorrentFile]:
    return [TorrentFile(index=i, name=name, size=size, progress=0.0) for i, (name, size) in enumerate(items)]


class PlacementPlan(unittest.TestCase):
    library = LibraryConfig(movies=Path("/lib/Filmes"), series=Path("/lib/Séries"))

    def _files(self, *items: tuple[str, int]) -> list[TorrentFile]:
        return [
            TorrentFile(index=i, name=name, size=size, progress=1.0) for i, (name, size) in enumerate(items)
        ]

    def _renames(self, placement: Placement) -> dict[str, str]:
        return {rename.old: rename.new for rename in placement.renames}

    def test_movie_folder(self) -> None:
        placement = plan_placement(
            "Dune.Part.Two.2024.1080p.WEB-DL",
            self._files(
                ("Dune.Part.Two.2024.1080p.WEB-DL/Dune.Part.Two.2024.1080p.WEB-DL.mkv", 4 * GB),
                ("Dune.Part.Two.2024.1080p.WEB-DL/Dune.Part.Two.2024.1080p.WEB-DL.en.srt", 90_000),
                ("Dune.Part.Two.2024.1080p.WEB-DL/Sample/sample.mkv", 50_000_000),
                ("Dune.Part.Two.2024.1080p.WEB-DL/info.nfo", 1_000),
            ),
            self.library,
        )
        self.assertEqual(placement.kind, MediaKind.MOVIE)
        self.assertEqual(placement.title, "Dune Part Two (2024)")
        self.assertEqual(placement.location, Path("/lib/Filmes"))
        renames = self._renames(placement)
        root = "Dune.Part.Two.2024.1080p.WEB-DL/"
        self.assertEqual(
            renames[root + "Dune.Part.Two.2024.1080p.WEB-DL.mkv"],
            "Dune Part Two (2024)/Dune Part Two (2024).mkv",
        )
        self.assertEqual(
            renames[root + "Dune.Part.Two.2024.1080p.WEB-DL.en.srt"],
            "Dune Part Two (2024)/Dune Part Two (2024).en.srt",
        )
        self.assertEqual(renames[root + "info.nfo"], "Dune Part Two (2024)/info.nfo")

    def test_single_file_movie(self) -> None:
        placement = plan_placement(
            "the.thing.1982.mkv", self._files(("the.thing.1982.mkv", 2 * GB)), self.library
        )
        self.assertEqual(placement.title, "The Thing (1982)")
        self.assertEqual(
            self._renames(placement), {"the.thing.1982.mkv": "The Thing (1982)/The Thing (1982).mkv"}
        )

    def test_season_pack(self) -> None:
        placement = plan_placement(
            "Severance.S02.1080p.WEB-DL",
            self._files(
                ("Severance.S02.1080p.WEB-DL/Severance.S02E01.1080p.mkv", GB),
                ("Severance.S02.1080p.WEB-DL/Severance.S02E02.1080p.mkv", GB),
                ("Severance.S02.1080p.WEB-DL/Severance.S02E02.1080p.pt.srt", 50_000),
            ),
            self.library,
        )
        self.assertEqual(placement.kind, MediaKind.SERIES)
        self.assertEqual(placement.location, Path("/lib/Séries/Severance"))
        renames = self._renames(placement)
        root = "Severance.S02.1080p.WEB-DL/"
        self.assertEqual(renames[root + "Severance.S02E01.1080p.mkv"], "Temporada 2/Severance - S02E01.mkv")
        self.assertEqual(
            renames[root + "Severance.S02E02.1080p.pt.srt"], "Temporada 2/Severance - S02E02.pt.srt"
        )

    def test_anime_episode(self) -> None:
        placement = plan_placement(
            "[SubsPlease] Frieren - 05 (1080p).mkv",
            self._files(("[SubsPlease] Frieren - 05 (1080p).mkv", 700_000_000)),
            self.library,
        )
        self.assertEqual(placement.kind, MediaKind.SERIES)
        self.assertEqual(
            self._renames(placement), {"[SubsPlease] Frieren - 05 (1080p).mkv": "Frieren - 05.mkv"}
        )

    def test_not_placed(self) -> None:
        with self.assertRaises(NotPlaced):
            plan_placement("Album", self._files(("Album/01.flac", 30_000_000)), self.library)
        with self.assertRaises(NotPlaced):
            plan_placement(
                "Trilogy.1080p",
                self._files(("Trilogy/One.2001.mkv", 2 * GB), ("Trilogy/Two.2002.mkv", 2 * GB)),
                self.library,
            )
        with self.assertRaises(NotPlaced):
            plan_placement("Show.S01.1080p", self._files(("Show.S01/Extras.mkv", 2 * GB)), self.library)


class Helpers(unittest.TestCase):
    def test_clean_name(self) -> None:
        self.assertEqual(clean_name('AC/DC: "Live"? '), "AC DC Live")
        self.assertEqual(clean_name("the thing"), "The Thing")
        self.assertEqual(clean_name("Already Fine..."), "Already Fine")

    def test_travels_with_video(self) -> None:
        self.assertTrue(travels_with_video("Movie.pt-PT.srt"))
        self.assertTrue(travels_with_video("Movie.pt-PT.srt.orig"))
        self.assertFalse(travels_with_video("Movie.nfo"))
        self.assertFalse(travels_with_video("Movie.orig"))

    def test_glob_escape(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            for name in ("Show [1080p].srt", "Show 1.srt"):
                (Path(folder) / name).touch()
            found = sorted(p.name for p in Path(folder).glob(glob_escape("Show [1080p]") + ".*"))
            self.assertEqual(found, ["Show [1080p].srt"])

    def test_torrent_from_json(self) -> None:
        torrent = Torrent.from_json({"hash": "ab", "name": "n", "progress": 0.5, "dlspeed": 10, "eta": "9"})
        # a fronteira é estrita: o que não vem com o tipo certo fica a zero
        self.assertEqual(
            (torrent.hash, torrent.progress, torrent.download_speed, torrent.eta), ("ab", 0.5, 10, 0)
        )
        item = TorrentFile.from_json({"index": 2, "name": "a/b.mkv", "size": 5, "progress": 1})
        self.assertEqual(item, TorrentFile(index=2, name="a/b.mkv", size=5, progress=1.0))


class GroupPrefix(unittest.TestCase):
    def test_without_group(self) -> None:
        torrent = "Sintel.2010.1080p.WEB.H264-CLASSiCALHD"
        self.assertEqual(
            without_group("S/classicalhd-sintel.2010.1080p.mkv", torrent), "S/sintel.2010.1080p.mkv"
        )
        for name in ("Spider-Man.2002.mkv", "sintel.mkv", "classicalhd-.mkv"):
            self.assertEqual(without_group(name, torrent), name)
        # o "-" faz parte do título, não é um grupo
        self.assertEqual(without_group("Spider-Man.2002.mkv", "Spider-Man 2002"), "Spider-Man.2002.mkv")

    def test_placement_title(self) -> None:
        placement = plan_placement(
            "Sintel.2010.1080p.WEB.H264-CLASSiCALHD",
            _files(("classicalhd-sintel.2010.1080p.web.h264.mkv", 900 * MB)),
            LibraryConfig(),
        )
        self.assertEqual(placement.title, "Sintel (2010)")
