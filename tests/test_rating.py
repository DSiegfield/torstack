"""Testes: a nota da melhor escolha."""

from __future__ import annotations

import unittest
from dataclasses import replace

from torstack.config import SearchConfig, _resolution, _tags
from torstack.names import GB, ReleaseTag, Resolution
from torstack.search.models import SearchResult
from torstack.search.rating import rate_release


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
    prefs = SearchConfig()

    def test_never_recommends_cam_dead_or_odd_sizes(self) -> None:
        for result in [
            _result(Resolution.FULL_HD, tags=(ReleaseTag.CAM,)),
            _result(Resolution.FULL_HD, seeders=2),
            _result(Resolution.FULL_HD, size=50 * 1024**2),
            _result(Resolution.FULL_HD, size=40 * GB),
        ]:
            with self.subTest(result=result):
                self.assertEqual(len(rate_release(result, self.prefs).rejections), 1)

    def test_rejects_discs_and_3d(self) -> None:
        good = _result(Resolution.FULL_HD)
        for title, rejected in (
            ("Filme.2025.COMPLETE.UHD.BLURAY-GRP", True),
            ("Filme.2025.1080p.3D.H-SBS.x264", True),
            ("Filme.2025.1080p.BluRay.x264", False),
            ("Serie.S01.COMPLETE.1080p.WEB", False),
        ):
            with self.subTest(title=title):
                rating = rate_release(replace(good, title=title), self.prefs)
                self.assertEqual(bool(rating.rejections), rejected)

    def test_the_factors_add_up_to_the_score(self) -> None:
        rating = rate_release(
            _result(Resolution.UHD, tags=(ReleaseTag.X265, ReleaseTag.DOLBY_VISION)), self.prefs
        )
        self.assertEqual([f.points for f in rating.factors[:3]], [15.0, 15.0, -25.0])
        self.assertIn("acima da pedida", rating.factors[0].label)
        self.assertAlmostEqual(rating.score, sum(f.points for f in rating.factors))

    def test_prefers_the_asked_resolution_and_tags(self) -> None:
        def score(result: SearchResult) -> float:
            return rate_release(result, self.prefs).score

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
        self.assertEqual(_resolution(table, "resolution", Resolution.FULL_HD), Resolution.HD)
        self.assertEqual(_tags(table, "prefer", ()), (ReleaseTag.AV1, ReleaseTag.HDR))
        self.assertEqual(_tags(table, "avoid", (ReleaseTag.CAM,)), (ReleaseTag.CAM,))
        with self.assertRaises(ValueError):
            _tags({"prefer": ["h264"]}, "prefer", ())
        with self.assertRaises(ValueError):
            _resolution({"resolution": "4k"}, "resolution", Resolution.FULL_HD)
