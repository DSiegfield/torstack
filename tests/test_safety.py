"""Testes da triagem dos torrents, dos ficheiros disfarçados e do antivírus."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import torstack_app as app
import torstack_safety as safety
from torstack_app import AppError, SafetyChoice, Torrent, TorrentAction, TorrentFile
from torstack_platform import Platform
from torstack_safety import SafetyLevel, ScanResult, ScanState, Verdict

MB = 1024**2


def _files(*items: tuple[str, int]) -> list[TorrentFile]:
    return [TorrentFile(index=i, name=name, size=size, progress=0.0) for i, (name, size) in enumerate(items)]


class Triage(unittest.TestCase):
    def _check(self, name: str, *items: tuple[str, int]) -> Verdict:
        return app.check_files(name, _files(*items))

    def test_normal_movie_is_green(self) -> None:
        verdict = self._check(
            "Sintel.2010.1080p.WEB.H264-GRP",
            ("S/sintel.mkv", 900 * MB),
            ("S/sintel.srt", 40_000),
            ("S/poster.jpg", MB),
            ("S/grp.nfo", 3000),
        )
        self.assertEqual(verdict, Verdict())

    def test_agent_tesla_campaign(self) -> None:
        verdict = self._check(
            "One Battle After Another 2025 1080p",
            ("F/CD.lnk", 2000),
            ("F/Film.m2ts", 900 * MB),
            ("F/Cover.jpg", 3 * MB),
        )
        self.assertIs(verdict.level, SafetyLevel.RED)
        self.assertEqual(verdict.bad, (0,))
        self.assertIn("CD.lnk", verdict.reasons[0])
        self.assertFalse(verdict.can_skip)

    def test_red_names(self) -> None:
        for bad in ("a.mkv.lnk", "a.EXE", "a.exe .", "a.zip", "a.r00", "a.iso", "a‮vkm.mp4", "x/setup.Js"):
            with self.subTest(bad=bad):
                verdict = self._check("Filme.2025.1080p", ("Filme.mkv", 900 * MB), (bad, 10))
                self.assertIs(verdict.level, SafetyLevel.RED)
                self.assertEqual(verdict.bad, (1,))
                self.assertTrue(verdict.can_skip)
                self.assertNotIn("‮", verdict.reasons[0])

    def test_archives_are_fine_outside_video(self) -> None:
        self.assertIs(self._check("Livros de culinária", ("l.zip", MB)).level, SafetyLevel.GREEN)
        self.assertIs(self._check("Livros de culinária", ("l.exe", MB)).level, SafetyLevel.RED)

    def test_warnings(self) -> None:
        for name, items in (
            ("Filme.2025.2160p", (("f.mkv", 90 * MB),)),
            ("Filme.2025.1080p", (("f.txt", 10),)),
            ("Filme.2025.1080p", (("f.mkv", 900 * MB), ("c.jpg", 50 * MB))),
            ("Filme.2025.1080p", (("f.mkv", 900 * MB), ("c.srt", 50 * MB))),
        ):
            with self.subTest(items=items):
                self.assertIs(self._check(name, *items).level, SafetyLevel.YELLOW)


class Content(unittest.TestCase):
    def test_disguise(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            for name, head, fake in (
                ("Cover.jpg", b"PK\x03\x04....", True),
                ("Filme.m2ts", b"7z\xbc\xaf\x27\x1c..", True),
                ("Filme.mkv", b"MZ......", True),
                ("Filme2.mkv", b"\x1a\x45\xdf\xa3....", False),
                ("foto.jpg", b"\xff\xd8\xff\xe0....", False),
                ("musica.zip", b"PK\x03\x04....", False),
                ("vazio.srt", b"", False),
            ):
                with self.subTest(name=name):
                    path = Path(folder) / name
                    path.write_bytes(head)
                    self.assertEqual(bool(safety.disguise(path)), fake)

    def _scan(self, platform: Platform, code: int, out: str) -> ScanResult:
        done = subprocess.CompletedProcess([], code, stdout=out, stderr="")
        with (
            mock.patch.object(Platform, "current", return_value=platform),
            mock.patch.object(safety, "_scanner", return_value="av"),
            mock.patch.object(safety, "run", return_value=done),
        ):
            return safety.scan(Path("x"))

    def test_defender(self) -> None:
        clean = self._scan(Platform.WINDOWS, 0, "Scanning x found no threats.")
        self.assertIs(clean.state, ScanState.CLEAN)
        found = self._scan(
            Platform.WINDOWS,
            2,
            "Scanning x found 1 threats.\r\n<===LIST OF DETECTED THREATS==>\r\n"
            "Threat                  : Trojan:Win32/X\r\nResources : 1 total\r\n",
        )
        self.assertEqual(found, ScanResult(ScanState.THREAT, "Trojan:Win32/X"))
        # o mesmo código 2 quando nem chegou a analisar
        failed = self._scan(Platform.WINDOWS, 2, "CmdTool: Failed with hr = 0x80508023.")
        self.assertIs(failed.state, ScanState.FAILED)

    def test_clamscan(self) -> None:
        found = self._scan(Platform.LINUX, 1, "/x/a.exe: Win.Test-1 FOUND\n")
        self.assertEqual(found, ScanResult(ScanState.THREAT, "Win.Test-1"))
        self.assertIs(self._scan(Platform.LINUX, 2, "erro").state, ScanState.FAILED)


class Flow(unittest.TestCase):
    def setUp(self) -> None:
        config = app.Config(
            qbit=app.QbitConfig(), subtitles=app.SubtitlesConfig(), library=app.LibraryConfig(notify=False)
        )
        self.app = app.App(config)
        self.qbit = mock.create_autospec(app.Qbit, instance=True)
        self.app.qbit = self.qbit
        self.torrent = Torrent.from_json(
            {"hash": "h", "name": "Filme.2025.1080p", "state": "stoppedDL", "tags": app.TAG_CHECKING}
        )
        self.qbit.torrent.return_value = self.torrent

    def _blocked(self, progress: float = 0.0) -> None:
        self.qbit.torrent.return_value = Torrent.from_json(
            {"hash": "h", "name": "Filme.2025.1080p", "progress": progress, "tags": f"x, {app.TAG_BLOCKED}"}
        )

    def test_uses_the_name_that_came_with_the_metadata(self) -> None:
        self.qbit.files.return_value = _files(("Filme.zip", 900 * MB))
        self.app.review(Torrent.from_json({"hash": "h", "name": "003b4184", "state": "metaDL"}))
        self.qbit.act.assert_called_once_with("h", TorrentAction.STOP)

    def test_waits_for_metadata(self) -> None:
        self.qbit.files.return_value = []
        self.app.review(self.torrent)
        self.qbit.act.assert_called_once_with("h", TorrentAction.START)
        self.qbit.remove_tag.assert_not_called()

    def test_green_starts(self) -> None:
        self.qbit.files.return_value = _files(("f.mkv", 900 * MB))
        self.app.review(self.torrent)
        self.qbit.act.assert_called_once_with("h", TorrentAction.START)
        self.qbit.remove_tag.assert_called_once_with("h", app.TAG_CHECKING)

    def test_red_never_starts_and_skip(self) -> None:
        self.qbit.files.return_value = _files(("f.mkv", 900 * MB), ("CD.lnk", 10))
        self.app.review(self.torrent)
        self.qbit.act.assert_called_once_with("h", TorrentAction.STOP)
        self.qbit.add_tag.assert_called_once_with("h", app.TAG_BLOCKED)
        self._blocked()
        self.app.verdicts.clear()  # como depois de reiniciar a app
        self.app.resolve_block("h", SafetyChoice.SKIP)
        self.qbit.want_files.assert_called_once_with("h", (1,), wanted=False)
        self.qbit.act.assert_called_with("h", TorrentAction.START)

    def test_choices_only_for_blocked(self) -> None:
        self.qbit.torrent.return_value = self.torrent
        with self.assertRaises(AppError):
            self.app.resolve_block("h", SafetyChoice.DISCARD)
        self.qbit.act.assert_not_called()
        self._blocked()
        self.app.resolve_block("h", SafetyChoice.DISCARD)
        self.qbit.act.assert_called_once_with("h", TorrentAction.DELETE, delete_files=True)

    def test_content_blocks_before_organising(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "f.mkv").write_bytes(b"\x1a\x45\xdf\xa3")
            self.qbit.files.return_value = _files(("f.mkv", 900 * MB))
            torrent = Torrent.from_json(
                {"hash": "h", "name": "Filme.2025.1080p", "save_path": folder, "progress": 1}
            )
            threat = ScanResult(ScanState.THREAT, "Trojan:X")
            with (
                mock.patch.object(app, "scan", return_value=threat),
                mock.patch.object(self.app, "organise") as organise,
            ):
                self.app.finished(torrent)
            organise.assert_not_called()
            self.qbit.add_tag.assert_called_once_with("h", app.TAG_BLOCKED)
            # um antivírus que falha não prende o download
            with mock.patch.object(app, "scan", return_value=ScanResult(ScanState.FAILED, "não há")):
                self.assertIs(self.app.check_content(torrent).level, SafetyLevel.GREEN)
            (Path(folder) / "f.mkv").unlink()
            self.assertIs(self.app.check_content(torrent).level, SafetyLevel.RED)

    def test_excluded_names_keep_the_users(self) -> None:
        qbit = app.Qbit(app.QbitConfig())
        reply = b'{"excluded_file_names_enabled": true, "excluded_file_names": "*.url\\n*.exe"}'
        with (
            mock.patch.object(qbit, "_call", return_value=reply),
            mock.patch.object(qbit, "set_preferences") as save,
        ):
            qbit.exclude_names(("*.exe", "*.lnk"))
            self.assertEqual(save.call_args.args[0]["excluded_file_names"], "*.url\n*.exe\n*.lnk")
            save.reset_mock()
            qbit.exclude_names(("*.exe",))
            save.assert_not_called()


class GroupPrefix(unittest.TestCase):
    def test_without_group(self) -> None:
        torrent = "Sintel.2010.1080p.WEB.H264-CLASSiCALHD"
        self.assertEqual(
            app.without_group("S/classicalhd-sintel.2010.1080p.mkv", torrent), "S/sintel.2010.1080p.mkv"
        )
        for name in ("Spider-Man.2002.mkv", "sintel.mkv", "classicalhd-.mkv"):
            self.assertEqual(app.without_group(name, torrent), name)
        # o "-" faz parte do título, não é um grupo
        self.assertEqual(app.without_group("Spider-Man.2002.mkv", "Spider-Man 2002"), "Spider-Man.2002.mkv")

    def test_placement_title(self) -> None:
        placement = app.plan_placement(
            "Sintel.2010.1080p.WEB.H264-CLASSiCALHD",
            _files(("classicalhd-sintel.2010.1080p.web.h264.mkv", 900 * MB)),
            app.LibraryConfig(),
        )
        self.assertEqual(placement.title, "Sintel (2010)")


if __name__ == "__main__":
    unittest.main()
