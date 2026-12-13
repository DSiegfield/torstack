"""Testes: o que se tira dos nomes."""

from __future__ import annotations

import base64
import unittest

from torstack.names import GB, ReleaseTag, Resolution, VideoGuess, guess_video, release_tags, resolution_of
from torstack.search.models import SearchResult, infohash_of


class ReleaseNames(unittest.TestCase):
    def test_resolution(self) -> None:
        self.assertEqual(resolution_of("Dune.Part.Two.2024.2160p.WEB-DL"), Resolution.UHD)
        self.assertEqual(resolution_of("Movie 4K HDR"), Resolution.UHD)
        self.assertEqual(resolution_of("Show.S01E02.1080p.WEB"), Resolution.FULL_HD)
        self.assertEqual(resolution_of("Show.S01E02.720p"), Resolution.HD)
        self.assertEqual(resolution_of("Old.Movie.DVDRip.XviD"), Resolution.SD)
        self.assertEqual(resolution_of("Something"), Resolution.UNKNOWN)

    def test_resolution_needs_a_whole_word(self) -> None:
        # "4k" dentro de outra palavra não conta
        self.assertEqual(resolution_of("The.4kids.Show"), Resolution.UNKNOWN)

    def test_tags(self) -> None:
        tags = release_tags("Movie.2023.2160p.UHD.BluRay.REMUX.HDR10.DV.HEVC")
        self.assertEqual(
            set(tags), {ReleaseTag.X265, ReleaseTag.HDR, ReleaseTag.DOLBY_VISION, ReleaseTag.REMUX}
        )
        self.assertEqual(release_tags("Movie.2024.HDCAM.x264"), (ReleaseTag.CAM,))
        self.assertEqual(release_tags("Movie.2024.1080p.AV1"), (ReleaseTag.AV1,))
        self.assertEqual(release_tags("Camera.Obscura.2024"), ())

    def test_infohash_declared_wins(self) -> None:
        declared = "ABCDEF0123456789ABCDEF0123456789ABCDEF01"
        self.assertEqual(infohash_of(declared, ""), declared.lower())

    def test_infohash_from_magnet_hex_and_base32(self) -> None:
        hexa = "0123456789abcdef0123456789abcdef01234567"
        self.assertEqual(infohash_of("", f"magnet:?xt=urn:btih:{hexa.upper()}&dn=x"), hexa)
        b32 = base64.b32encode(bytes.fromhex(hexa)).decode().lower()
        self.assertEqual(infohash_of("", f"magnet:?xt=urn:btih:{b32}"), hexa)
        self.assertEqual(infohash_of("nope", "http://example/file.torrent"), "")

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
            guess_video("Dune.Part.Two.2024.2160p.WEB-DL.mkv"),
            VideoGuess(title="Dune Part Two", year=2024, season=None, episode=None),
        )

    def test_year_in_title_keeps_the_last_one(self) -> None:
        guess = guess_video("Blade.Runner.2049.2017.1080p.mkv")
        self.assertEqual((guess.title, guess.year), ("Blade Runner 2049", 2017))

    def test_episode(self) -> None:
        guess = guess_video("The.Office.US.S03E07.720p.HDTV.mkv")
        self.assertEqual((guess.title, guess.season, guess.episode), ("The Office US", 3, 7))
        self.assertTrue(guess.is_series)

    def test_episode_with_x(self) -> None:
        guess = guess_video("Show 2x05.avi")
        self.assertEqual((guess.title, guess.season, guess.episode), ("Show", 2, 5))

    def test_season_pack(self) -> None:
        guess = guess_video("Severance.S02.1080p.WEB-DL")
        self.assertEqual((guess.title, guess.season, guess.episode), ("Severance", 2, None))
        self.assertTrue(guess.is_series)

    def test_anime_absolute_episode(self) -> None:
        guess = guess_video("[SubsPlease] Frieren - 05 (1080p) [ABCD1234].mkv")
        self.assertEqual((guess.title, guess.season, guess.episode), ("Frieren", None, 5))

    def test_path_and_subtitle_extension(self) -> None:
        guess = guess_video("Pack/Movie.2001.srt")
        self.assertEqual((guess.title, guess.year), ("Movie", 2001))
        self.assertFalse(guess.is_series)
