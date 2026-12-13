"""Testes: a escolha automática de legendas."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from torstack.subtitles.auto import (
    AutoChoice,
    AutoSource,
    choose_auto_subtitle,
    has_subtitle_in,
    language_tag,
    track_language,
)
from torstack.subtitles.models import EmbeddedTrack, Subtitle, SubtitleProvider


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
        self.assertEqual(track_language(_track("por")), "pt-pt")
        self.assertEqual(track_language(_track("por", title="Portuguese (Brazilian)")), "pt-br")
        self.assertEqual(track_language(_track("pob")), "pt-br")
        self.assertEqual(track_language(_track("eng")), "en")
        self.assertEqual(track_language(_track("und")), "")

    def test_order_hash_then_inside_then_online(self) -> None:
        hashed = _subtitle("pt-PT", hash_match=True)
        online = _subtitle("pt-PT", downloads=900)
        inside = _track("por")

        def choose(subs: list[Subtitle], tracks: list[EmbeddedTrack]) -> AutoChoice | None:
            return choose_auto_subtitle(subs, tracks, self.languages)

        self.assertEqual(choose([online, hashed], [inside]), AutoChoice(AutoSource.HASHED, "pt-pt", hashed))
        self.assertEqual(choose([online], [inside]), AutoChoice(AutoSource.EMBEDDED, "pt-pt", track=inside))
        self.assertEqual(choose([online], []), AutoChoice(AutoSource.SYNCED, "pt-pt", online))
        # forçadas (só letreiros) e imagem não contam; a língua preferida ganha a uma com hash noutra
        brazil = _subtitle("pt-BR", hash_match=True)
        bad_tracks = [_track("por", forced=True), _track("por", text=False)]
        self.assertEqual(choose([brazil], bad_tracks), AutoChoice(AutoSource.HASHED, "pt-br", brazil))
        self.assertEqual(choose([brazil, online], []).source, AutoSource.SYNCED)  # type: ignore[union-attr]
        # sem SDH quando há escolha
        plain = _track("eng")
        self.assertEqual(
            choose([], [_track("eng", hi=True), plain]),
            AutoChoice(AutoSource.EMBEDDED, "en", track=plain),
        )
        self.assertIsNone(choose([_subtitle("fr")], [_track("fre")]))

    def test_has_subtitle_in(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / "Filme.mkv"
            video.write_bytes(b"x")
            self.assertFalse(has_subtitle_in(video, "pt-pt"))
            (Path(folder) / "Filme.pt-BR.srt").write_text("1")
            self.assertFalse(has_subtitle_in(video, "pt-pt"))
            self.assertTrue(has_subtitle_in(video, "pt-br"))
            (Path(folder) / "Filme.pt.srt").write_text("1")
            self.assertTrue(has_subtitle_in(video, "pt-pt"))
        self.assertEqual(language_tag("pt-pt"), "pt-PT")
        self.assertEqual(language_tag("en"), "en")
