"""Testes: fontes e nomes de legendas."""

from __future__ import annotations

import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from torstack.config import SubtitlesConfig
from torstack.names import VideoGuess, same_work, title_key
from torstack.net import AppError
from torstack.subtitles.embedded import extracted_name
from torstack.subtitles.models import EmbeddedTrack, Subtitle, SubtitleProvider, rank_subtitles, subtitle_path
from torstack.subtitles.opensubtitles import OpenSubtitles
from torstack.subtitles.subdl import pick_from_zip
from torstack.subtitles.sync import sync_failure, sync_summary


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
        ranked = rank_subtitles(subtitles, languages)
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
            sync_summary("offset seconds: -31.62\nframerate scale factor: 1.042"),
            "atraso -31.6 s, velocidade x1.042",
        )
        self.assertEqual(sync_summary("framerate scale factor: 1.000"), "já estava certa")

    def test_sync_failure(self) -> None:
        self.assertIn("boom", sync_failure("ok\nValueError exception: boom\n"))
        self.assertIn("não conseguiu", sync_failure("nada"))

    def test_pick_episode_from_pack(self) -> None:
        archive = _zip(
            {
                "Show.S01E01.srt": b"one",
                "Show.S01E02.srt": b"two-but-longer",
                "Show.S01E12.srt": b"twelve-is-the-longest",
                "readme.txt": b"x" * 100,
            }
        )
        body, name = pick_from_zip(archive, VideoGuess("Show", None, 1, 2))
        self.assertEqual((body, name), (b"two-but-longer", "Show.S01E02.srt"))

    def test_pick_biggest_for_a_movie(self) -> None:
        archive = _zip({"a/Movie.srt": b"short", "Movie.HI.srt": b"much longer text"})
        body, name = pick_from_zip(archive, VideoGuess("Movie", 2020, None, None))
        self.assertEqual((body, name), (b"much longer text", "Movie.HI.srt"))

    def test_pick_fails(self) -> None:
        with self.assertRaises(AppError):
            pick_from_zip(b"not a zip", VideoGuess("Movie", None, None, None))
        archive = _zip({"Show.S01E01.srt": b"1", "Show.S01E03.srt": b"3"})
        with self.assertRaises(AppError):
            pick_from_zip(archive, VideoGuess("Show", None, 1, 2))

    def test_subtitle_path(self) -> None:
        video = Path("/v/Movie (2020)/Movie (2020).mkv")
        self.assertEqual(
            subtitle_path(video, "pt-PT", "x.ass"), Path("/v/Movie (2020)/Movie (2020).pt-PT.ass")
        )
        self.assertEqual(subtitle_path(video, "en", "x.exe").suffix, ".srt")
        self.assertEqual(subtitle_path(video, "en", "noext").suffix, ".srt")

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
            first = extracted_name(video, track)
            self.assertEqual(first.name, "Movie.en.srt")
            first.touch()
            self.assertEqual(extracted_name(video, track).name, "Movie.en.3.srt")
            (Path(folder) / "Movie.en.3.srt").touch()
            with self.assertRaises(AppError):
                extracted_name(video, track)
            forced = EmbeddedTrack(
                stream=4,
                codec="ass",
                language="xyz",
                title="",
                text=True,
                forced=True,
                hearing_impaired=False,
            )
            self.assertEqual(extracted_name(video, forced).name, "Movie.und.forced.ass")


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


class FakeOpenSubtitles(OpenSubtitles):
    """Responde ao /features e ao /subtitles sem rede e guarda os URLs pedidos."""

    def __init__(self, features: list[dict[str, object]], subtitles: list[dict[str, object]]) -> None:
        super().__init__(SubtitlesConfig(api_key="k"))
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
        self.assertEqual(title_key("The Lord of the Rings: Return"), "lord of the rings return")
        self.assertEqual(title_key("Amélie & Co."), "amelie and co")
        self.assertTrue(same_work("Spider-Man: No Way Home", "Spider Man No Way Home"))
        self.assertFalse(same_work("", "Movie"))
        self.assertFalse(same_work("BTS: The Return", "Return To Silent Hill"))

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
