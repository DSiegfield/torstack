"""Testes: o que muda no Windows."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from torstack import config
from torstack import platform as platform_layer
from torstack.config import Config, PathMap, QbitConfig
from torstack.downloads.qbittorrent import TAG_CHECKING, Qbit, Torrent, jackett_link_for_qbit
from torstack.platform import Platform
from torstack.search.jackett import indexer_names, jackett_api_key

HOST = Path(tempfile.gettempdir()) / "Torstack"


class Paths(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = PathMap(container="/data", host=str(HOST))

    def test_container_to_host(self) -> None:
        self.assertEqual(self.paths.to_host("/data/Downloads"), str(HOST / "Downloads"))
        self.assertEqual(
            self.paths.to_host("/data/Séries/A B/Temporada 1"), str(HOST / "Séries/A B/Temporada 1")
        )
        self.assertEqual(self.paths.to_host("/data"), str(HOST))
        # fora do mount e prefixos parecidos ficam como estão
        self.assertEqual(self.paths.to_host("/database/x"), "/database/x")
        self.assertEqual(self.paths.to_host(""), "")

    def test_host_to_container(self) -> None:
        self.assertEqual(self.paths.to_container(HOST / "Filmes"), "/data/Filmes")
        self.assertEqual(self.paths.to_container(HOST / "Séries" / "Severance"), "/data/Séries/Severance")
        self.assertEqual(self.paths.to_container(HOST), "/data")
        outside = Path(tempfile.gettempdir()) / "outro"
        self.assertEqual(self.paths.to_container(outside), str(outside))

    def test_round_trip(self) -> None:
        for raw in ("/data/Downloads/Filme (2020)", "/data/Séries/X/Temporada 2"):
            with self.subTest(raw=raw):
                self.assertEqual(self.paths.to_container(Path(self.paths.to_host(raw))), raw)

    def test_empty_map_changes_nothing(self) -> None:
        empty = PathMap()
        self.assertFalse(empty.active)
        self.assertEqual(empty.to_host("/home/x/Downloads"), "/home/x/Downloads")
        self.assertEqual(empty.to_container(Path("/home/x/Videos")), str(Path("/home/x/Videos")))

    def test_qbit_reports_host_paths(self) -> None:
        qbit = Qbit(QbitConfig(paths=self.paths))
        torrent = Torrent.from_json(
            {"hash": "h", "save_path": "/data/Downloads", "content_path": "/data/Downloads/Filme.mkv"}
        )
        here = qbit._here(torrent)
        self.assertEqual(here.save_path, str(HOST / "Downloads"))
        self.assertEqual(here.content_path, str(HOST / "Downloads" / "Filme.mkv"))
        with mock.patch.object(qbit, "_call", return_value=b"/data/Downloads\n"):
            self.assertEqual(qbit.default_save_path(), HOST / "Downloads")
        with mock.patch.object(qbit, "_call") as call:
            qbit.set_location("h", HOST / "Filmes")
        call.assert_called_once_with("torrents/setLocation", {"hashes": "h", "location": "/data/Filmes"})


class JackettLinks(unittest.TestCase):
    def test_proxy_link_goes_through_docker_network(self) -> None:
        link = "http://127.0.0.1:9117/dl/1337x/?jackett_apikey=k&path=abc&file=x"
        self.assertEqual(
            jackett_link_for_qbit(link, "http://jackett:9117"),
            "http://jackett:9117/dl/1337x/?jackett_apikey=k&path=abc&file=x",
        )
        self.assertEqual(
            jackett_link_for_qbit("http://localhost:9117/dl/a", "http://jackett:9117/"),
            "http://jackett:9117/dl/a",
        )

    def test_magnets_and_native_setup_unchanged(self) -> None:
        magnet = "magnet:?xt=urn:btih:abc"
        self.assertEqual(jackett_link_for_qbit(magnet, "http://jackett:9117"), magnet)
        link = "http://127.0.0.1:9117/dl/a"
        self.assertEqual(jackett_link_for_qbit(link, ""), link)

    def test_qbit_add_rewrites(self) -> None:
        qbit = Qbit(QbitConfig(jackett_url="http://jackett:9117"))
        with mock.patch.object(qbit, "_call", return_value=b"Ok.") as call:
            qbit.add("http://127.0.0.1:9117/dl/a")
        path, form = call.call_args.args
        self.assertEqual((path, form["urls"]), ("torrents/add", "http://jackett:9117/dl/a"))
        # nada arranca antes da triagem
        self.assertEqual((form["stopped"], form["tags"]), ("true", TAG_CHECKING))


class ConfigFile(unittest.TestCase):
    def test_windows_sections(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "app.toml"
            jackett = Path(folder) / "jackett"
            path.write_text(
                "[qbittorrent]\n"
                'jackett_url = "http://jackett:9117"\n'
                "[paths]\n"
                'container = "/data"\n'
                f"host = '{HOST}'\n"
                "[jackett]\n"
                f"config_dir = '{jackett}'\n",
                encoding="utf-8",
            )
            with mock.patch.object(config, "CONFIG_PATH", path):
                loaded = Config.load()
        self.assertEqual(loaded.qbit.jackett_url, "http://jackett:9117")
        self.assertEqual(loaded.qbit.paths, PathMap(container="/data", host=str(HOST)))
        self.assertEqual(loaded.jackett_dir, jackett)

    def test_defaults_are_the_linux_ones(self) -> None:
        with mock.patch.object(config, "CONFIG_PATH", Path(tempfile.gettempdir()) / "nao-existe.toml"):
            loaded = Config.load()
        self.assertFalse(loaded.qbit.paths.active)
        self.assertEqual(loaded.qbit.jackett_url, "")
        self.assertEqual(loaded.jackett_dir, Path.home() / ".config/Jackett")

    def test_jackett_folder(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "Indexers").mkdir()
            (root / "Indexers" / "yts.json").write_text("[]", encoding="utf-8")
            (root / "Indexers" / "1337x.json").write_text("[]", encoding="utf-8")
            (root / "ServerConfig.json").write_text('{"APIKey": "abc"}', encoding="utf-8")
            self.assertEqual(indexer_names(root), ["1337x", "yts"])
            self.assertEqual(jackett_api_key(root), "abc")


class PlatformLayer(unittest.TestCase):
    def test_linux_run_uses_nice(self) -> None:
        with (
            mock.patch.object(Platform, "current", return_value=Platform.LINUX),
            mock.patch("shutil.which", return_value="/usr/bin/nice"),
            mock.patch("subprocess.run") as run,
        ):
            platform_layer.run(["ffmpeg", "-i", "x"], low_priority=True, timeout=5)
        run.assert_called_once_with(["nice", "-n", "10", "ffmpeg", "-i", "x"], timeout=5)

    def test_windows_run_hides_console(self) -> None:
        with (
            mock.patch.object(Platform, "current", return_value=Platform.WINDOWS),
            mock.patch("subprocess.run") as run,
        ):
            platform_layer.run(["ffmpeg"], low_priority=True)
        flags = run.call_args.kwargs["creationflags"]
        self.assertEqual(run.call_args.args[0], ["ffmpeg"])
        self.assertEqual(
            flags,
            int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
            + int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)),
        )

    def test_linux_launch_goes_through_systemd(self) -> None:
        with (
            mock.patch.object(Platform, "current", return_value=Platform.LINUX),
            mock.patch("subprocess.run") as run,
        ):
            platform_layer.launch(["mpv", "x.mkv"])
        self.assertEqual(run.call_args.args[0][:2], ["systemd-run", "--user"])
        self.assertEqual(run.call_args.args[0][-2:], ["mpv", "x.mkv"])

    def test_windows_launch_detaches(self) -> None:
        with (
            mock.patch.object(Platform, "current", return_value=Platform.WINDOWS),
            mock.patch("subprocess.Popen") as popen,
        ):
            platform_layer.launch(["mpv.exe", "x.mkv"])
        self.assertEqual(popen.call_args.args[0], ["mpv.exe", "x.mkv"])
        self.assertIn("creationflags", popen.call_args.kwargs)

    def test_launch_failure_is_reported(self) -> None:
        with (
            mock.patch.object(Platform, "current", return_value=Platform.WINDOWS),
            mock.patch("subprocess.Popen", side_effect=OSError("não há")),
            self.assertRaises(platform_layer.LaunchError),
        ):
            platform_layer.launch(["mpv.exe"])

    def test_windows_toast_keeps_text_out_of_the_script(self) -> None:
        title, body = "Download acabado", "Filme'; Remove-Item C:\\ #"
        with (
            mock.patch.object(Platform, "current", return_value=Platform.WINDOWS),
            mock.patch("subprocess.run") as run,
        ):
            platform_layer.notify(title, body)
        argv = run.call_args.args[0]
        self.assertNotIn(body, " ".join(argv))
        self.assertEqual(run.call_args.kwargs["env"]["TORSTACK_BODY"], body)
        self.assertEqual(run.call_args.kwargs["env"]["TORSTACK_TITLE"], title)
