"""Testes da lógica pura (sem rede, sem qBittorrent): `python3 -m unittest`."""

from __future__ import annotations

import base64
import contextlib
import io
import json
import tempfile
import unittest
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest import mock

import torstack_app as app
from torstack_app import (
    AppError,
    EmbeddedTrack,
    LibraryConfig,
    MediaKind,
    NotPlaced,
    ReleaseScope,
    ReleaseTag,
    Resolution,
    SearchResult,
    Subtitle,
    SubtitleProvider,
    TorrentFile,
    VideoGuess,
)

GB = 1024**3


def _subtitle(
    language: str,
    *,
    hash_match: bool = False,
    provider: SubtitleProvider = SubtitleProvider.OPENSUBTITLES,
    downloads: int = 0,
    hearing_impaired: bool = False,
) -> Subtitle:
    return Subtitle(
        provider=provider,
        file_id=f"{language}-{downloads}",
        language=language,
        release="",
        downloads=downloads,
        hash_match=hash_match,
        hearing_impaired=hearing_impaired,
        title="",
    )


def _zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for name, body in files.items():
            bundle.writestr(name, body)
    return buffer.getvalue()


def _hit(title: str, seeders: int, infohash: str) -> SearchResult:
    return SearchResult(
        title=title,
        tracker="tpb",
        category="TV",
        size=GB,
        seeders=seeders,
        peers=0,
        published="",
        link=f"magnet:?xt=urn:btih:{infohash}",
        details="",
        infohash=infohash,
        resolution=Resolution.UNKNOWN,
        tags=(),
    )


class SeasonSearch(unittest.TestCase):
    def test_release_scope(self) -> None:
        cases = [
            ("Severance.S02E05.1080p.WEB.h264", ReleaseScope.EPISODE, 5, 5),
            ("Severance S02E01-E03 720p", ReleaseScope.EPISODE, 1, 3),
            ("Severance S02E01-03 720p", ReleaseScope.EPISODE, 1, 3),
            ("Severance S02E05 - 720p", ReleaseScope.EPISODE, 5, 5),
            ("Severance.S02.COMPLETE.1080p", ReleaseScope.SEASON, 0, 0),
            ("Severance Season 2 Complete 2160p", ReleaseScope.SEASON, 0, 0),
            ("Severance S01-S02 1080p", ReleaseScope.SEASONS, 0, 0),
            ("Severance Seasons 1-3 WEB", ReleaseScope.SEASONS, 0, 0),
            ("Severance The Complete Series 1080p", ReleaseScope.SEASONS, 0, 0),
        ]
        for title, scope, first, last in cases:
            with self.subTest(title=title):
                self.assertEqual(
                    app.series_release(title, "Severance", 2), app.SeriesRelease(scope, first, last)
                )

    def test_other_seasons_and_shows_are_out(self) -> None:
        for title in [
            "Severance.S01E05.1080p",
            "Severance.S01.1080p",
            "Severance S03-S04 1080p",
            "Seven Seas S02E05 1080p",
            "Severance Behind the Scenes S02E05",
        ]:
            with self.subTest(title=title):
                self.assertIsNone(app.series_release(title, "Severance", 2))

    def test_same_show(self) -> None:
        self.assertTrue(app.same_show("The Office", "The Office US"))
        self.assertTrue(app.same_show("Grey's Anatomy", "Greys Anatomy"))
        self.assertFalse(app.same_show("The Office", "The Office Party"))
        self.assertFalse(app.same_show("", "US"))

    def test_queries(self) -> None:
        self.assertEqual(
            app.series_queries("Grey's Anatomy", 2, None), ["Greys Anatomy S02", "Greys Anatomy"]
        )
        self.assertEqual(
            app.series_queries("Agents of S.H.I.E.L.D.", 1, 5),
            ["Agents of SHIELD S01E05", "Agents of SHIELD S01"],
        )

    def test_search_keeps_the_season_and_dedupes(self) -> None:
        replies = {
            "Severance S02E05": app.SearchReply(
                [_hit("Severance.S02E05.1080p", 50, "a"), _hit("Severance.S02E06.1080p", 90, "b")],
                [app.IndexerFailure("eztv", "timeout")],
            ),
            "Severance S02": app.SearchReply(
                [
                    _hit("Severance.S02E05.1080p", 70, "a"),
                    _hit("Severance.S02.1080p", 30, "c"),
                    _hit("Severance.S01.1080p", 99, "d"),
                ],
                [app.IndexerFailure("eztv", "timeout")],
            ),
        }
        config = app.Config(qbit=app.QbitConfig(), subtitles=app.SubtitlesConfig(), library=LibraryConfig())
        with mock.patch.object(app, "search", side_effect=lambda _c, query, _cat, _i: replies[query]):
            reply = app.search_series(config, "Severance", 2, 5, "all")
        self.assertEqual(
            [(hit.result.infohash, hit.result.seeders) for hit in reply.hits], [("a", 70), ("c", 30)]
        )
        self.assertEqual([hit.scope for hit in reply.hits], [ReleaseScope.EPISODE, ReleaseScope.SEASON])
        self.assertEqual([failure.name for failure in reply.failures], ["eztv"])


class ReleaseNames(unittest.TestCase):
    def test_resolution(self) -> None:
        self.assertEqual(app.resolution_of("Dune.Part.Two.2024.2160p.WEB-DL"), Resolution.UHD)
        self.assertEqual(app.resolution_of("Movie 4K HDR"), Resolution.UHD)
        self.assertEqual(app.resolution_of("Show.S01E02.1080p.WEB"), Resolution.FULL_HD)
        self.assertEqual(app.resolution_of("Show.S01E02.720p"), Resolution.HD)
        self.assertEqual(app.resolution_of("Old.Movie.DVDRip.XviD"), Resolution.SD)
        self.assertEqual(app.resolution_of("Something"), Resolution.UNKNOWN)

    def test_resolution_needs_a_whole_word(self) -> None:
        # "4k" dentro de outra palavra não conta
        self.assertEqual(app.resolution_of("The.4kids.Show"), Resolution.UNKNOWN)

    def test_tags(self) -> None:
        tags = app.release_tags("Movie.2023.2160p.UHD.BluRay.REMUX.HDR10.DV.HEVC")
        self.assertEqual(
            set(tags), {ReleaseTag.X265, ReleaseTag.HDR, ReleaseTag.DOLBY_VISION, ReleaseTag.REMUX}
        )
        self.assertEqual(app.release_tags("Movie.2024.HDCAM.x264"), (ReleaseTag.CAM,))
        self.assertEqual(app.release_tags("Movie.2024.1080p.AV1"), (ReleaseTag.AV1,))
        self.assertEqual(app.release_tags("Camera.Obscura.2024"), ())

    def test_infohash_declared_wins(self) -> None:
        declared = "ABCDEF0123456789ABCDEF0123456789ABCDEF01"
        self.assertEqual(app.infohash_of(declared, ""), declared.lower())

    def test_infohash_from_magnet_hex_and_base32(self) -> None:
        hexa = "0123456789abcdef0123456789abcdef01234567"
        self.assertEqual(app.infohash_of("", f"magnet:?xt=urn:btih:{hexa.upper()}&dn=x"), hexa)
        b32 = base64.b32encode(bytes.fromhex(hexa)).decode().lower()
        self.assertEqual(app.infohash_of("", f"magnet:?xt=urn:btih:{b32}"), hexa)
        self.assertEqual(app.infohash_of("nope", "http://example/file.torrent"), "")

    def test_search_result_from_json(self) -> None:
        result = SearchResult.from_json(
            {
                "Title": "Movie.2024.1080p.x265",
                "Tracker": "YTS",
                "Size": 2 * GB,
                "Seeders": 12,
                "Peers": None,
                "Link": "http://jackett/dl",
                "MagnetUri": "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567",
                "Guid": "http://details",
            }
        )
        self.assertEqual(result.link.split(":")[0], "magnet")
        self.assertEqual(result.infohash, "0123456789abcdef0123456789abcdef01234567")
        self.assertEqual(result.resolution, Resolution.FULL_HD)
        self.assertEqual(result.tags, (ReleaseTag.X265,))
        self.assertEqual((result.seeders, result.peers), (12, 0))
        self.assertEqual(result.details, "http://details")


class GuessVideo(unittest.TestCase):
    def test_movie_with_year(self) -> None:
        self.assertEqual(
            app.guess_video("Dune.Part.Two.2024.2160p.WEB-DL.mkv"),
            VideoGuess(title="Dune Part Two", year=2024, season=None, episode=None),
        )

    def test_year_in_title_keeps_the_last_one(self) -> None:
        guess = app.guess_video("Blade.Runner.2049.2017.1080p.mkv")
        self.assertEqual((guess.title, guess.year), ("Blade Runner 2049", 2017))

    def test_episode(self) -> None:
        guess = app.guess_video("The.Office.US.S03E07.720p.HDTV.mkv")
        self.assertEqual((guess.title, guess.season, guess.episode), ("The Office US", 3, 7))
        self.assertTrue(guess.is_series)

    def test_episode_with_x(self) -> None:
        guess = app.guess_video("Show 2x05.avi")
        self.assertEqual((guess.title, guess.season, guess.episode), ("Show", 2, 5))

    def test_season_pack(self) -> None:
        guess = app.guess_video("Severance.S02.1080p.WEB-DL")
        self.assertEqual((guess.title, guess.season, guess.episode), ("Severance", 2, None))
        self.assertTrue(guess.is_series)

    def test_anime_absolute_episode(self) -> None:
        guess = app.guess_video("[SubsPlease] Frieren - 05 (1080p) [ABCD1234].mkv")
        self.assertEqual((guess.title, guess.season, guess.episode), ("Frieren", None, 5))

    def test_path_and_subtitle_extension(self) -> None:
        guess = app.guess_video("Pack/Movie.2001.srt")
        self.assertEqual((guess.title, guess.year), ("Movie", 2001))
        self.assertFalse(guess.is_series)


class Subtitles(unittest.TestCase):
    def test_rank(self) -> None:
        languages = ("pt-pt", "pt-br", "en")
        subtitles = [
            _subtitle("en", downloads=900),
            _subtitle("pt-BR", downloads=10),
            _subtitle("pt-PT", provider=SubtitleProvider.SUBDL),
            _subtitle("pt-PT", downloads=5, hearing_impaired=True),
            _subtitle("pt-PT", downloads=3),
            _subtitle("fr", hash_match=True),
        ]
        ranked = app.rank_subtitles(subtitles, languages)
        # o hash primeiro, depois a língua, o fornecedor, sem HI e os mais descarregados
        self.assertEqual(ranked[0].language, "fr")
        self.assertEqual(
            [(s.language, s.provider, s.hearing_impaired) for s in ranked[1:4]],
            [
                ("pt-PT", SubtitleProvider.OPENSUBTITLES, False),
                ("pt-PT", SubtitleProvider.OPENSUBTITLES, True),
                ("pt-PT", SubtitleProvider.SUBDL, False),
            ],
        )
        self.assertEqual([s.language for s in ranked[4:]], ["pt-BR", "en"])

    def test_opensubtitles_from_json(self) -> None:
        subtitle = Subtitle.from_json(
            {
                "attributes": {
                    "language": "pt-PT",
                    "release": "Movie.2024.WEB",
                    "download_count": 42,
                    "moviehash_match": True,
                    "hearing_impaired": False,
                    "files": [{"file_id": 777}],
                    "feature_details": {"movie_name": "Movie"},
                }
            }
        )
        assert subtitle is not None
        self.assertEqual((subtitle.file_id, subtitle.downloads, subtitle.title), ("777", 42, "Movie"))
        self.assertTrue(subtitle.hash_match)
        self.assertIsNone(Subtitle.from_json({"attributes": {"files": []}}))
        self.assertIsNone(Subtitle.from_json({"attributes": "x"}))

    def test_subdl_from_json(self) -> None:
        subtitle = Subtitle.from_subdl(
            {"url": "/subtitle/123-456.zip", "language": "br_pt", "release_name": "Rel", "hi": True}
        )
        assert subtitle is not None
        self.assertEqual((subtitle.language, subtitle.release), ("pt-BR", "Rel"))
        self.assertTrue(subtitle.hearing_impaired)
        # só aceita caminhos do próprio SubDL
        self.assertIsNone(Subtitle.from_subdl({"url": "https://evil.example/x.zip"}))
        self.assertIsNone(Subtitle.from_subdl({"url": "/subtitle/../../etc.zip/x"}))

    def test_sync_summary(self) -> None:
        self.assertEqual(
            app.sync_summary("offset seconds: -31.62\nframerate scale factor: 1.042"),
            "atraso -31.6 s, velocidade x1.042",
        )
        self.assertEqual(app.sync_summary("framerate scale factor: 1.000"), "já estava certa")

    def test_sync_failure(self) -> None:
        self.assertIn("boom", app.sync_failure("ok\nValueError exception: boom\n"))
        self.assertIn("não conseguiu", app.sync_failure("nada"))

    def test_pick_episode_from_pack(self) -> None:
        archive = _zip(
            {
                "Show.S01E01.srt": b"one",
                "Show.S01E02.srt": b"two-but-longer",
                "Show.S01E12.srt": b"twelve-is-the-longest",
                "readme.txt": b"x" * 100,
            }
        )
        body, name = app.pick_from_zip(archive, VideoGuess("Show", None, 1, 2))
        self.assertEqual((body, name), (b"two-but-longer", "Show.S01E02.srt"))

    def test_pick_biggest_for_a_movie(self) -> None:
        archive = _zip({"a/Movie.srt": b"short", "Movie.HI.srt": b"much longer text"})
        body, name = app.pick_from_zip(archive, VideoGuess("Movie", 2020, None, None))
        self.assertEqual((body, name), (b"much longer text", "Movie.HI.srt"))

    def test_pick_fails(self) -> None:
        with self.assertRaises(AppError):
            app.pick_from_zip(b"not a zip", VideoGuess("Movie", None, None, None))
        archive = _zip({"Show.S01E01.srt": b"1", "Show.S01E03.srt": b"3"})
        with self.assertRaises(AppError):
            app.pick_from_zip(archive, VideoGuess("Show", None, 1, 2))

    def test_subtitle_path(self) -> None:
        video = Path("/v/Movie (2020)/Movie (2020).mkv")
        self.assertEqual(
            app.subtitle_path(video, "pt-PT", "x.ass"), Path("/v/Movie (2020)/Movie (2020).pt-PT.ass")
        )
        self.assertEqual(app.subtitle_path(video, "en", "x.exe").suffix, ".srt")
        self.assertEqual(app.subtitle_path(video, "en", "noext").suffix, ".srt")

    def test_extracted_name(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / "Movie.mkv"
            track = EmbeddedTrack(
                stream=3,
                codec="subrip",
                language="eng",
                title="",
                text=True,
                forced=False,
                hearing_impaired=False,
            )
            first = app.extracted_name(video, track)
            self.assertEqual(first.name, "Movie.en.srt")
            first.touch()
            self.assertEqual(app.extracted_name(video, track).name, "Movie.en.3.srt")
            (Path(folder) / "Movie.en.3.srt").touch()
            with self.assertRaises(AppError):
                app.extracted_name(video, track)
            forced = EmbeddedTrack(
                stream=4,
                codec="ass",
                language="xyz",
                title="",
                text=True,
                forced=True,
                hearing_impaired=False,
            )
            self.assertEqual(app.extracted_name(video, forced).name, "Movie.und.forced.ass")


class Placement(unittest.TestCase):
    library = LibraryConfig(movies=Path("/lib/Filmes"), series=Path("/lib/Séries"))

    def _files(self, *items: tuple[str, int]) -> list[TorrentFile]:
        return [
            TorrentFile(index=i, name=name, size=size, progress=1.0) for i, (name, size) in enumerate(items)
        ]

    def _renames(self, placement: app.Placement) -> dict[str, str]:
        return {rename.old: rename.new for rename in placement.renames}

    def test_movie_folder(self) -> None:
        placement = app.plan_placement(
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
        placement = app.plan_placement(
            "the.thing.1982.mkv", self._files(("the.thing.1982.mkv", 2 * GB)), self.library
        )
        self.assertEqual(placement.title, "The Thing (1982)")
        self.assertEqual(
            self._renames(placement), {"the.thing.1982.mkv": "The Thing (1982)/The Thing (1982).mkv"}
        )

    def test_season_pack(self) -> None:
        placement = app.plan_placement(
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
        placement = app.plan_placement(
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
            app.plan_placement("Album", self._files(("Album/01.flac", 30_000_000)), self.library)
        with self.assertRaises(NotPlaced):
            app.plan_placement(
                "Trilogy.1080p",
                self._files(("Trilogy/One.2001.mkv", 2 * GB), ("Trilogy/Two.2002.mkv", 2 * GB)),
                self.library,
            )
        with self.assertRaises(NotPlaced):
            app.plan_placement("Show.S01.1080p", self._files(("Show.S01/Extras.mkv", 2 * GB)), self.library)


class Helpers(unittest.TestCase):
    def test_clean_name(self) -> None:
        self.assertEqual(app.clean_name('AC/DC: "Live"? '), "AC DC Live")
        self.assertEqual(app.clean_name("the thing"), "The Thing")
        self.assertEqual(app.clean_name("Already Fine..."), "Already Fine")

    def test_travels_with_video(self) -> None:
        self.assertTrue(app.travels_with_video("Movie.pt-PT.srt"))
        self.assertTrue(app.travels_with_video("Movie.pt-PT.srt.orig"))
        self.assertFalse(app.travels_with_video("Movie.nfo"))
        self.assertFalse(app.travels_with_video("Movie.orig"))

    def test_glob_escape(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            for name in ("Show [1080p].srt", "Show 1.srt"):
                (Path(folder) / name).touch()
            found = sorted(p.name for p in Path(folder).glob(app.glob_escape("Show [1080p]") + ".*"))
            self.assertEqual(found, ["Show [1080p].srt"])

    def test_torrent_from_json(self) -> None:
        torrent = app.Torrent.from_json(
            {"hash": "ab", "name": "n", "progress": 0.5, "dlspeed": 10, "eta": "9"}
        )
        # a fronteira é estrita: o que não vem com o tipo certo fica a zero
        self.assertEqual(
            (torrent.hash, torrent.progress, torrent.download_speed, torrent.eta), ("ab", 0.5, 10, 0)
        )
        item = TorrentFile.from_json({"index": 2, "name": "a/b.mkv", "size": 5, "progress": 1})
        self.assertEqual(item, TorrentFile(index=2, name="a/b.mkv", size=5, progress=1.0))


if __name__ == "__main__":
    unittest.main()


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
            library = app.scan_library(movies, series)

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
            library = app.scan_library(Path(folder) / "Filmes", series)
        self.assertEqual(len(library.series), 1)
        self.assertEqual(library.series[0].title, "Show")
        self.assertEqual(len(library.series[0].seasons[0].episodes), 2)

    def test_library_target_stays_inside(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = app.Config(
                qbit=app.QbitConfig(),
                subtitles=app.SubtitlesConfig(),
                library=LibraryConfig(movies=root / "Filmes", series=root / "Séries"),
            )
            instance = app.App(config)
            video = self._touch(root / "Filmes" / "A" / "A.mkv")
            outside = self._touch(root / "fora.mkv")
            # no Windows sem modo de programador não se criam symlinks: testa-se o resto
            with contextlib.suppress(OSError):
                (root / "Filmes" / "link.mkv").symlink_to(outside)
            linked = (root / "Filmes" / "link.mkv").is_symlink()
            self._touch(root / "Filmes" / "A" / "notas.txt")

            self.assertTrue(instance.library_target(str(video)).complete)
            for bad, status in [
                (str(outside), 403),
                *([(str(root / "Filmes" / "link.mkv"), 403)] if linked else []),
                (str(root / "Filmes" / ".." / "fora.mkv"), 403),
                ("Filmes/A/A.mkv", 400),
                (str(root / "Filmes" / "A" / "notas.txt"), 400),
                (str(root / "Filmes" / "nada.mkv"), 404),
            ]:
                with self.subTest(bad=bad), self.assertRaises(AppError) as caught:
                    instance.library_target(bad)
                self.assertEqual(caught.exception.status, status)
            # a pasta abre-se, mas só dentro da biblioteca
            with self.assertRaises(AppError):
                instance.open_library(str(root))


MOVIE_DETAILS = {
    "id": 693134,
    "title": "Duna: Parte Dois",
    "release_date": "2024-02-27",
    "overview": "",
    "vote_average": 8.234,
    "vote_count": 6000,
    "runtime": 167,
    "genres": [{"id": 878, "name": "Ficção científica"}, {"id": 12, "name": "Aventura"}],
    "poster_path": "/czembW0Rk1Ke7lCJGahbOhdCuhV.jpg",
}
JPEG = b"\xff\xd8\xff\xe0fake"


class FakeTmdb:
    """Responde aos URLs do TMDB e conta os pedidos."""

    def __init__(self, search: list[dict[str, object]], poster: bytes = JPEG) -> None:
        self.search = search
        self.poster = poster
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        if url.startswith(app.TMDB_IMAGES):
            return self.poster
        if "/search/" in url:
            # com o ano não encontra (o ano do release às vezes está errado), sem o ano encontra
            return json.dumps({"results": [] if "year=" in url else self.search}).encode()
        if "language=en-US" in url:
            return json.dumps({**MOVIE_DETAILS, "overview": "Paul joins the Fremen."}).encode()
        return json.dumps(MOVIE_DETAILS).encode()


class TmdbLookup(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.cache = Path(self.dir.name)
        self.now = 1_000_000.0

    def tearDown(self) -> None:
        self.dir.cleanup()

    def tmdb(self, fake: FakeTmdb, key: str = "abc") -> app.Tmdb:
        return app.Tmdb(app.TmdbConfig(api_key=key), self.cache, fake, lambda: self.now)

    def test_from_tmdb_series(self) -> None:
        info = app.MediaInfo.from_tmdb(
            MediaKind.SERIES,
            {
                "id": 95396,
                "name": "Severance",
                "first_air_date": "2022-02-17",
                "episode_run_time": [50],
                "poster_path": "../../etc/passwd",
            },
        )
        self.assertEqual((info.title, info.year, info.runtime), ("Severance", 2022, 50))
        self.assertEqual(info.poster, "")  # caminho que não é do TMDB não passa
        self.assertEqual(info.url, "https://www.themoviedb.org/tv/95396")
        with self.assertRaises(AppError):
            app.MediaInfo.from_tmdb(MediaKind.MOVIE, {"title": "sem id"})

    def test_lookup_caches_info_and_poster(self) -> None:
        fake = FakeTmdb([{"id": 693134}])
        tmdb = self.tmdb(fake)
        info = tmdb.lookup(MediaKind.MOVIE, "Dune Part Two", 2023)
        assert info is not None
        self.assertEqual(info.title, "Duna: Parte Dois")
        self.assertEqual(info.overview, "Paul joins the Fremen.")  # sinopse em inglês quando falta a pt-PT
        self.assertEqual(info.rating, 8.2)
        self.assertEqual(info.genres, ["Ficção científica", "Aventura"])
        self.assertEqual(tmdb.poster_file(MediaKind.MOVIE, 693134).read_bytes(), JPEG)
        asked = len(fake.urls)
        self.assertEqual(tmdb.lookup(MediaKind.MOVIE, "dune  part two", 2023), info)
        self.assertEqual(len(fake.urls), asked)  # da cache
        self.now += app.TMDB_FRESH + 1
        tmdb.lookup(MediaKind.MOVIE, "Dune Part Two", 2023)
        self.assertGreater(len(fake.urls), asked)  # passou da validade

    def test_misses_are_cached_for_less_time(self) -> None:
        fake = FakeTmdb([])
        tmdb = self.tmdb(fake)
        self.assertIsNone(tmdb.lookup(MediaKind.SERIES, "Nada Disto", None))
        asked = len(fake.urls)
        self.assertIsNone(tmdb.lookup(MediaKind.SERIES, "Nada Disto", None))
        self.assertEqual(len(fake.urls), asked)
        self.now += app.TMDB_MISS + 1
        tmdb.lookup(MediaKind.SERIES, "Nada Disto", None)
        self.assertGreater(len(fake.urls), asked)

    def test_bad_poster_is_dropped(self) -> None:
        tmdb = self.tmdb(FakeTmdb([{"id": 693134}], poster=b"<html>"))
        info = tmdb.lookup(MediaKind.MOVIE, "Dune Part Two", None)
        assert info is not None
        self.assertEqual(info.poster, "")
        self.assertFalse(tmdb.poster_file(MediaKind.MOVIE, 693134).exists())

    def test_without_key_asks_nothing(self) -> None:
        fake = FakeTmdb([{"id": 1}])
        self.assertIsNone(self.tmdb(fake, key="").lookup(MediaKind.MOVIE, "Dune", None))
        self.assertEqual(fake.urls, [])
        self.assertEqual(list(self.cache.iterdir()), [])


SEVERANCE = {
    "id": 95396,
    "name": "Ruptura",
    "first_air_date": "2022-02-17",
    "seasons": [
        {"season_number": 0, "name": "Especiais", "episode_count": 3, "air_date": ""},
        {"season_number": 2, "name": "Temporada 2", "episode_count": 10, "air_date": "2025-01-17"},
        {"season_number": 1, "name": "Temporada 1", "episode_count": 9, "air_date": "2022-02-17"},
    ],
}


class FakeLists:
    """O TMDB das listas: títulos em pt-PT ou em inglês conforme a língua pedida."""

    def __init__(self) -> None:
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        english = "language=en-US" in url
        if "/season/2" in url:
            episodes = [
                {"episode_number": 2, "name": "Dois", "air_date": "2025-01-24", "runtime": 50},
                {"episode_number": 1, "name": "Um", "air_date": "2025-01-17", "runtime": 55},
                {"episode_number": 0, "name": "lixo"},
            ]
            return json.dumps({"episodes": episodes}).encode()
        if "/tv/95396" in url and "/recommendations" not in url:
            return json.dumps({**SEVERANCE, "name": "Severance" if english else "Ruptura"}).encode()
        results = [
            {"id": 95396, "name": "Severance" if english else "Ruptura", "first_air_date": "2022-02-17"},
            {"id": 1, "name": "Only Here"},
            {"id": 2, "name": "Godzilla Minus Zero" if english else "ゴジラ-0.0"},
            {"name": "sem id"},
        ]
        return json.dumps({"results": results}).encode()


class TmdbLists(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.now = 1_000_000.0
        self.fake = FakeLists()
        self.tmdb = app.Tmdb(app.TmdbConfig(api_key="abc"), self.root / "cache", self.fake, lambda: self.now)

    def tearDown(self) -> None:
        self.dir.cleanup()

    def test_chart_routes(self) -> None:
        self.assertEqual(app.Chart.TRENDING.route(MediaKind.SERIES), "trending/tv/week")
        self.assertEqual(app.Chart.CURRENT.route(MediaKind.MOVIE), "movie/now_playing")
        self.assertEqual(app.Chart.CURRENT.route(MediaKind.SERIES), "tv/on_the_air")
        self.assertEqual(app.Chart.TOP_RATED.route(MediaKind.MOVIE), "movie/top_rated")

    def test_discover_fills_english_and_caches(self) -> None:
        items = self.tmdb.discover(app.Chart.POPULAR, MediaKind.SERIES, 99)
        self.assertEqual(
            [(i.title, i.english) for i in items],
            [
                ("Ruptura", "Severance"),
                ("Only Here", "Only Here"),
                ("Godzilla Minus Zero", "Godzilla Minus Zero"),
            ],
        )
        self.assertTrue(all("page=50" in url for url in self.fake.urls))
        asked = len(self.fake.urls)
        self.tmdb.discover(app.Chart.POPULAR, MediaKind.SERIES, 50)
        self.assertEqual(len(self.fake.urls), asked)  # da cache
        self.now += app.TMDB_LIST_FRESH + 1
        self.tmdb.discover(app.Chart.POPULAR, MediaKind.SERIES, 50)
        self.assertGreater(len(self.fake.urls), asked)

    def test_find_and_similar(self) -> None:
        self.assertEqual(self.tmdb.find(MediaKind.SERIES, "  "), [])
        self.assertEqual(self.fake.urls, [])
        self.assertEqual(len(self.tmdb.find(MediaKind.SERIES, "ruptura")), 3)
        self.assertIn("/search/tv?", self.fake.urls[0])
        self.tmdb.similar(MediaKind.MOVIE, 7)
        self.assertIn("/movie/7/recommendations?", self.fake.urls[-1])

    def test_series_and_season(self) -> None:
        series = self.tmdb.series(95396)
        self.assertEqual((series.info.title, series.info.english), ("Ruptura", "Severance"))
        self.assertEqual([season.number for season in series.seasons], [1, 2])  # sem os especiais
        episodes = self.tmdb.season(95396, 2)
        self.assertEqual([(e.number, e.name, e.runtime) for e in episodes], [(1, "Um", 55), (2, "Dois", 50)])

    def test_without_key_lists_nothing(self) -> None:
        tmdb = app.Tmdb(app.TmdbConfig(), self.root / "cache", self.fake, lambda: self.now)
        self.assertEqual(tmdb.discover(app.Chart.TRENDING, MediaKind.MOVIE, 1), [])
        self.assertEqual(self.fake.urls, [])

    def test_owned_and_have(self) -> None:
        movies, series = self.root / "Filmes", self.root / "Séries"
        for path in [
            movies / "Only Here (2020)" / "Only Here (2020).mkv",
            series / "Severance" / "Temporada 2" / "Severance - S02E01.mkv",
            series / "Severance" / "Temporada 2" / "Severance - S02E03.mkv",
            series / "Severance US" / "Temporada 1" / "Severance US - S01E09.mkv",
            series / "Other" / "Temporada 1" / "Other - S01E01.mkv",
        ]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")
        config = app.Config(
            qbit=app.QbitConfig(),
            subtitles=app.SubtitlesConfig(),
            library=LibraryConfig(movies=movies, series=series),
        )
        instance = app.App(config)
        instance.tmdb = self.tmdb
        items = self.tmdb.discover(app.Chart.POPULAR, MediaKind.SERIES, 1)
        # a série conta pelo título em inglês; "Only Here" é filme, não série
        self.assertEqual(
            [pick.owned for pick in instance.picks(MediaKind.SERIES, items)], [True, False, False]
        )
        self.assertEqual(
            [pick.owned for pick in instance.picks(MediaKind.MOVIE, items)], [False, True, False]
        )
        view = instance.series_view(95396)
        have = sorted((h.season, h.episodes) for h in view.have)
        self.assertEqual(have, [(1, [9]), (2, [1, 3])])


def _os_item(file_id: int, title: str, *, parent: str = "", hash_match: bool = False) -> dict[str, object]:
    details: dict[str, object] = {"title": title, "movie_name": f"2026 - {title}"}
    if parent:
        details["parent_title"] = parent
    return {
        "attributes": {
            "language": "en",
            "release": title,
            "files": [{"file_id": file_id}],
            "moviehash_match": hash_match,
            "feature_details": details,
        }
    }


class FakeOpenSubtitles(app.OpenSubtitles):
    """Responde ao /features e ao /subtitles sem rede e guarda os URLs pedidos."""

    def __init__(self, features: list[dict[str, object]], subtitles: list[dict[str, object]]) -> None:
        super().__init__(app.SubtitlesConfig(api_key="k"))
        self.features = features
        self.subtitles = subtitles
        self.urls: list[str] = []

    def _request(
        self, url: str, payload: dict[str, object] | None = None, auth: bool = False
    ) -> dict[str, object]:
        self.urls.append(url)
        return {"data": self.features if "/features?" in url else self.subtitles}


class SubtitleWork(unittest.TestCase):
    def test_title_key(self) -> None:
        self.assertEqual(app.title_key("The Lord of the Rings: Return"), "lord of the rings return")
        self.assertEqual(app.title_key("Amélie & Co."), "amelie and co")
        self.assertTrue(app.same_work("Spider-Man: No Way Home", "Spider Man No Way Home"))
        self.assertFalse(app.same_work("", "Movie"))
        self.assertFalse(app.same_work("BTS: The Return", "Return To Silent Hill"))

    def test_work_from_json(self) -> None:
        episode = Subtitle.from_json(_os_item(1, "rX", parent="The Gifted"))
        movie = Subtitle.from_json(_os_item(2, "Return to Silent Hill"))
        assert episode is not None and movie is not None
        self.assertEqual((episode.work, movie.work), ("The Gifted", "Return to Silent Hill"))

    def test_movie_by_feature_with_year_off_by_one(self) -> None:
        # a base tem o filme em 2025, o ficheiro diz 2026: pede pelo id, não por texto+ano
        fake = FakeOpenSubtitles(
            [
                {"attributes": {"feature_id": "9", "year": "2025", "title": "return to silent hill"}},
                {"attributes": {"feature_id": "8", "year": "2026", "title": "silent hill review"}},
            ],
            [_os_item(1, "Return to Silent Hill")],
        )
        found = fake.search(VideoGuess("Return To Silent Hill", 2026, None, None), None)
        self.assertEqual([s.file_id for s in found], ["1"])
        self.assertIn("id=9", fake.urls[-1])
        self.assertNotIn("query=", fake.urls[-1])

    def test_fuzzy_results_and_hash_collisions_are_dropped(self) -> None:
        fake = FakeOpenSubtitles(
            [],
            [
                _os_item(1, "rX", parent="The Gifted", hash_match=True),
                _os_item(2, "BTS: THE RETURN"),
                _os_item(3, "Return to Silent Hill"),
            ],
        )
        found = fake.search(VideoGuess("Return To Silent Hill", 2026, None, None), "abc")
        self.assertEqual([s.file_id for s in found], ["3"])
        self.assertIn("query=return+to+silent+hill", fake.urls[-1])
        self.assertIn("year=2026", fake.urls[-1])

    def test_same_name_movies_without_year_fall_back_to_text(self) -> None:
        fake = FakeOpenSubtitles(
            [
                {"attributes": {"feature_id": "1", "year": "1982", "title": "the thing"}},
                {"attributes": {"feature_id": "2", "year": "2011", "title": "the thing"}},
            ],
            [],
        )
        fake.search(VideoGuess("The Thing", None, None, None), None)
        self.assertIn("query=the+thing", fake.urls[-1])

    def test_series_search_by_text_filtered_by_show(self) -> None:
        fake = FakeOpenSubtitles(
            [], [_os_item(1, "Hello", parent="Severance"), _os_item(2, "Other", parent="Severance Pay")]
        )
        found = fake.search(VideoGuess("Severance", None, 2, 3), None)
        self.assertEqual([s.file_id for s in found], ["1"])
        self.assertEqual(len(fake.urls), 1)
        self.assertIn("type=episode", fake.urls[0])


def _result(
    resolution: Resolution,
    *,
    seeders: int = 50,
    size: int = 4 * GB,
    tags: tuple[ReleaseTag, ...] = (),
) -> SearchResult:
    return replace(
        _hit(f"{resolution.value}-{seeders}", seeders, "a" * 40), resolution=resolution, size=size, tags=tags
    )


class BestPick(unittest.TestCase):
    prefs = app.SearchConfig()

    def test_never_recommends_cam_dead_or_odd_sizes(self) -> None:
        for result in [
            _result(Resolution.FULL_HD, tags=(ReleaseTag.CAM,)),
            _result(Resolution.FULL_HD, seeders=2),
            _result(Resolution.FULL_HD, size=50 * 1024**2),
            _result(Resolution.FULL_HD, size=40 * GB),
        ]:
            with self.subTest(result=result):
                self.assertEqual(len(app.rate_release(result, self.prefs).rejections), 1)

    def test_rejects_discs_and_3d(self) -> None:
        good = _result(Resolution.FULL_HD)
        for title, rejected in (
            ("Filme.2025.COMPLETE.UHD.BLURAY-GRP", True),
            ("Filme.2025.1080p.3D.H-SBS.x264", True),
            ("Filme.2025.1080p.BluRay.x264", False),
            ("Serie.S01.COMPLETE.1080p.WEB", False),
        ):
            with self.subTest(title=title):
                rating = app.rate_release(replace(good, title=title), self.prefs)
                self.assertEqual(bool(rating.rejections), rejected)

    def test_the_factors_add_up_to_the_score(self) -> None:
        rating = app.rate_release(
            _result(Resolution.UHD, tags=(ReleaseTag.X265, ReleaseTag.DOLBY_VISION)), self.prefs
        )
        self.assertEqual([f.points for f in rating.factors[:3]], [15.0, 15.0, -25.0])
        self.assertIn("acima da pedida", rating.factors[0].label)
        self.assertAlmostEqual(rating.score, sum(f.points for f in rating.factors))

    def test_prefers_the_asked_resolution_and_tags(self) -> None:
        def score(result: SearchResult) -> float:
            return app.rate_release(result, self.prefs).score

        full_hd = _result(Resolution.FULL_HD)
        self.assertGreater(score(full_hd), score(_result(Resolution.HD)))
        self.assertGreater(score(full_hd), score(_result(Resolution.UHD)))
        self.assertGreater(score(full_hd), score(_result(Resolution.UNKNOWN)))
        self.assertGreater(score(_result(Resolution.FULL_HD, tags=(ReleaseTag.X265,))), score(full_hd))
        self.assertLess(score(_result(Resolution.FULL_HD, tags=(ReleaseTag.REMUX,))), score(full_hd))
        # mais seeders ajuda, mas não passa à frente da resolução certa
        self.assertGreater(score(_result(Resolution.FULL_HD, seeders=500)), score(full_hd))
        self.assertGreater(
            score(_result(Resolution.FULL_HD, seeders=30)), score(_result(Resolution.HD, seeders=5000))
        )

    def test_search_config_from_toml(self) -> None:
        table = {"resolution": "720p", "prefer": ["av1", "HDR"]}
        self.assertEqual(app._resolution(table, "resolution", Resolution.FULL_HD), Resolution.HD)
        self.assertEqual(app._tags(table, "prefer", ()), (ReleaseTag.AV1, ReleaseTag.HDR))
        self.assertEqual(app._tags(table, "avoid", (ReleaseTag.CAM,)), (ReleaseTag.CAM,))
        with self.assertRaises(ValueError):
            app._tags({"prefer": ["h264"]}, "prefer", ())
        with self.assertRaises(ValueError):
            app._resolution({"resolution": "4k"}, "resolution", Resolution.FULL_HD)


def _mpv(
    path: str, at: float, position: float, duration: float = 1000.0, eof: bool = False
) -> app.WatchEvent:
    return app.WatchEvent(
        source=app.WatchSource.MPV, path=path, at=at, position=position, duration=duration, eof=eof
    )


class Watched(unittest.TestCase):
    def test_fold(self) -> None:
        states = app.fold_watch([_mpv("/a.mkv", 1, 300)])
        self.assertEqual(states["/a.mkv"], app.WatchState(watched=False, position=300, duration=1000, at=1))
        # perto do fim (créditos) conta como visto e volta ao início
        states = app.fold_watch([_mpv("/a.mkv", 1, 300), _mpv("/a.mkv", 2, 950)])
        self.assertEqual(states["/a.mkv"], app.WatchState(watched=True, position=0, duration=1000, at=2))
        # rever a meio guarda a posição e continua visto
        states = app.fold_watch([_mpv("/a.mkv", 1, 10, eof=True), _mpv("/a.mkv", 2, 120)])
        self.assertTrue(states["/a.mkv"].watched)
        self.assertEqual(states["/a.mkv"].position, 120)
        # à mão: visto/por ver, sempre do início
        unmark = app.WatchEvent(source=app.WatchSource.MANUAL, path="/a.mkv", at=3, watched=False)
        states = app.fold_watch([_mpv("/a.mkv", 1, 120), unmark])
        self.assertEqual((states["/a.mkv"].watched, states["/a.mkv"].position), (False, 0))
        # a arrumação muda o vídeo de sítio e o estado vai com ele
        moved = app.WatchEvent(source=app.WatchSource.MOVED, path="/b.mkv", at=4, moved_from="/a.mkv")
        states = app.fold_watch([_mpv("/a.mkv", 1, 120), moved])
        self.assertNotIn("/a.mkv", states)
        self.assertEqual(states["/b.mkv"].position, 120)

    def test_log_ignores_broken_lines(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            log = app.WatchLog(Path(folder) / "sub" / "watch.jsonl")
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
        self.assertEqual(app.WatchEvent.from_json(_mpv("/a.mkv", 1, 2).to_json()), _mpv("/a.mkv", 1, 2))

    def test_library_carries_the_state(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            movies = Path(folder) / "Filmes"
            video = movies / "Dune (2021)" / "Dune (2021).mkv"
            video.parent.mkdir(parents=True)
            video.write_bytes(b"x")
            state = app.WatchState(watched=True, at=5)
            library = app.scan_library(movies, Path(folder) / "Séries", {str(video.resolve()): state})
        self.assertEqual(library.movies[0].videos[0].watch, state)

    def test_marking_writes_the_resolved_path(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = app.Config(
                qbit=app.QbitConfig(),
                subtitles=app.SubtitlesConfig(),
                library=LibraryConfig(movies=root / "Filmes", series=root / "Séries"),
            )
            instance = app.App(config)
            instance.watch = app.WatchLog(root / "watch.jsonl")
            video = root / "Filmes" / "A" / "A.mkv"
            video.parent.mkdir(parents=True)
            video.write_bytes(b"x")
            instance.mark_watched(instance.library_target(str(root / "Filmes" / "." / "A" / "A.mkv")), True)
            self.assertTrue(instance.library().movies[0].videos[0].watch.watched)


def _track(
    language: str, *, title: str = "", text: bool = True, forced: bool = False, hi: bool = False
) -> EmbeddedTrack:
    return EmbeddedTrack(
        stream=1,
        codec="subrip",
        language=language,
        title=title,
        text=text,
        forced=forced,
        hearing_impaired=hi,
    )


class AutoSubtitles(unittest.TestCase):
    languages = ("pt-pt", "pt-br", "en")

    def test_track_language(self) -> None:
        self.assertEqual(app.track_language(_track("por")), "pt-pt")
        self.assertEqual(app.track_language(_track("por", title="Portuguese (Brazilian)")), "pt-br")
        self.assertEqual(app.track_language(_track("pob")), "pt-br")
        self.assertEqual(app.track_language(_track("eng")), "en")
        self.assertEqual(app.track_language(_track("und")), "")

    def test_order_hash_then_inside_then_online(self) -> None:
        hashed = _subtitle("pt-PT", hash_match=True)
        online = _subtitle("pt-PT", downloads=900)
        inside = _track("por")

        def choose(subs: list[Subtitle], tracks: list[EmbeddedTrack]) -> app.AutoChoice | None:
            return app.choose_auto_subtitle(subs, tracks, self.languages)

        self.assertEqual(
            choose([online, hashed], [inside]), app.AutoChoice(app.AutoSource.HASHED, "pt-pt", hashed)
        )
        self.assertEqual(
            choose([online], [inside]), app.AutoChoice(app.AutoSource.EMBEDDED, "pt-pt", track=inside)
        )
        self.assertEqual(choose([online], []), app.AutoChoice(app.AutoSource.SYNCED, "pt-pt", online))
        # forçadas (só letreiros) e imagem não contam; a língua preferida ganha a uma com hash noutra
        brazil = _subtitle("pt-BR", hash_match=True)
        bad_tracks = [_track("por", forced=True), _track("por", text=False)]
        self.assertEqual(choose([brazil], bad_tracks), app.AutoChoice(app.AutoSource.HASHED, "pt-br", brazil))
        self.assertEqual(choose([brazil, online], []).source, app.AutoSource.SYNCED)  # type: ignore[union-attr]
        # sem SDH quando há escolha
        plain = _track("eng")
        self.assertEqual(
            choose([], [_track("eng", hi=True), plain]),
            app.AutoChoice(app.AutoSource.EMBEDDED, "en", track=plain),
        )
        self.assertIsNone(choose([_subtitle("fr")], [_track("fre")]))

    def test_has_subtitle_in(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / "Filme.mkv"
            video.write_bytes(b"x")
            self.assertFalse(app.has_subtitle_in(video, "pt-pt"))
            (Path(folder) / "Filme.pt-BR.srt").write_text("1")
            self.assertFalse(app.has_subtitle_in(video, "pt-pt"))
            self.assertTrue(app.has_subtitle_in(video, "pt-br"))
            (Path(folder) / "Filme.pt.srt").write_text("1")
            self.assertTrue(app.has_subtitle_in(video, "pt-pt"))
        self.assertEqual(app.language_tag("pt-pt"), "pt-PT")
        self.assertEqual(app.language_tag("en"), "en")
