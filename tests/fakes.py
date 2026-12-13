"""Serviços simulados (Jackett, qBittorrent, Byparr, TMDB, OpenSubtitles) e uma biblioteca de exemplo.

Servem o tests/browser.py: a app inteira, num browser, sem tocar na stack verdadeira nem abrir programas.
"""

from __future__ import annotations

import json
import os
import struct
import subprocess
import threading
import time
import urllib.parse
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

JACKETT, QBIT, BYPARR, MEDIA = 19117, 18080, 18191, 18300
GB = 1024**3
KB = 1024
# um nome de torrent que tenta sair do sítio: HTML, aspas, Datastar e Jinja
EVIL = "Sintel.2010.1080p.<img src=x onerror=\"document.title='PWNED'\">'); @get('/x') ${1} {{ 7*7 }} x265"

Reply = bytes | str | dict[str, Any] | list[Any]


def result(
    title: str, gigabytes: float, seeders: int, mark: str, category: str = "Movies/HD"
) -> dict[str, Any]:
    return {
        "Title": title,
        "Tracker": "T",
        "CategoryDesc": category,
        "Size": int(gigabytes * GB),
        "Seeders": seeders,
        "Peers": seeders // 9,
        "PublishDate": "2026-10-01T00:00:00",
        "Link": f"http://127.0.0.1:9117/dl/{mark}",
        "InfoHash": (mark * 40)[:40],
    }


MOVIES: dict[str, list[dict[str, Any]]] = {
    "yts": [
        result("Sintel (2010) 1080p BluRay x265 YTS", 2.1, 812, "a"),
        result("Sintel (2010) 720p BluRay YTS", 0.9, 300, "b"),
        result(EVIL, 2.4, 12, "7"),
    ],
    "knaben": [
        result("Sintel (2010) 1080p BluRay x265 YTS", 2.1, 700, "a"),
        result("Sintel.2010.2160p.WEB.HDR.x265-GRP", 14, 120, "c"),
        result("Sintel.2010.COMPLETE.UHD.BLURAY-X", 60, 90, "d"),
        result("Sintel.2010.HDCAM.x264", 1.4, 40, "f"),
        result("Sintel.2010.1080p.old", 4, 0, "1"),
    ],
}


def _episode(number: int, extra: str, gigabytes: float, seeders: int, mark: str) -> dict[str, Any]:
    return result(f"Severance.S02E{number:02d}.{extra}", gigabytes, seeders, mark, "TV/HD")


SERIES: dict[str, list[dict[str, Any]]] = {
    "yts": [],
    "knaben": [
        result("Severance.S02.COMPLETE.1080p.WEB.x265-GRP", 18, 220, "2", "TV/HD"),
        result("Severance.S01-S02.2160p.WEB.HDR", 90, 41, "3", "TV/HD"),
        _episode(1, "1080p.WEB.x265-AAA", 1.9, 88, "4"),
        _episode(1, "720p.WEB.x264-BBB", 0.9, 54, "5"),
        _episode(2, "1080p.WEB.x265-AAA", 2.0, 97, "6"),
        _episode(3, "2160p.WEB.HDR-CCC", 7.5, 31, "8"),
    ],
}


def png(red: int, green: int, blue: int) -> bytes:
    """Um poster de 2x3 de uma cor só."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\x00" + bytes((red, green, blue)) * 2 for _ in range(3))
    header = struct.pack(">IIBBBBB", 2, 3, 8, 2, 0, 0, 0)
    body = chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    return b"\x89PNG\r\n\x1a\n" + body


def day(offset: int) -> str:
    return (date.today() + timedelta(days=offset)).isoformat()


def film(tmdb_id: int, name: str, year: int) -> dict[str, Any]:
    return {
        "id": tmdb_id,
        "title": name,
        "name": name,
        "release_date": f"{year}-05-01",
        "first_air_date": f"{year}-05-01",
        "overview": f"Sinopse de {name}: uma história contada em duas linhas para ver como fica o texto.",
        "vote_average": 7.0 + tmdb_id % 20 / 10,
        "vote_count": 1200,
        "runtime": 104,
        "genres": [{"name": "Aventura"}, {"name": "Drama"}],
        "poster_path": f"/p{tmdb_id}.png",
    }


CATALOGUE = {
    "Sintel": film(1, "Sintel", 2010),
    "Tears of Steel": film(2, "Tears of Steel", 2012),
    "Severance": film(3, "Severance", 2022),
    "Big Buck Bunny": film(4, "Big Buck Bunny", 2008),
    "Cosmos Laundromat": film(5, "Cosmos Laundromat", 2015),
    "Severance Pay": film(6, "Severance Pay", 2019),
}


@dataclass
class FakeStack:
    """O estado dos serviços simulados e o que a app pediu para abrir."""

    root: Path
    opened: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    torrents: list[dict[str, Any]] = field(default_factory=list)
    calls: dict[str, int] = field(default_factory=dict)
    qbit_calls: list[str] = field(default_factory=list)
    slow_seconds: float = 2.5

    def __post_init__(self) -> None:
        self.started = time.time()
        downloads = str(self.root / "Downloads")
        now = int(time.time())

        def torrent(mark: str, name: str, progress: float, state: str, **more: Any) -> dict[str, Any]:
            size = 2 * GB
            return {
                "hash": mark * 40,
                "name": name,
                "progress": progress,
                "state": state,
                "size": size,
                "amount_left": int(size * (1 - progress)),
                "save_path": downloads,
                "content_path": f"{downloads}/{name}",
                "num_seeds": 12,
                "num_leechs": 3,
                "added_on": now - 60,
                "completion_on": now - 3600 if progress >= 1 else 0,
                "tags": "",
                **more,
            }

        self.torrents = [
            torrent("a", "Cosmos.Laundromat.2015.1080p", 0.42, "downloading", dlspeed=3_400_000, eta=372),
            torrent("b", "Big.Buck.Bunny.2008.720p", 0.1, "stoppedDL", added_on=now - 90),
            torrent("c", EVIL, 0.0, "stoppedDL", tags="torstack-bloqueado", added_on=now - 100),
            torrent("d", "Tears.of.Steel.2012.1080p", 1.0, "stalledUP", upspeed=90_000),
            torrent("e", "Pack.de.Curtas.2011", 1.0, "stoppedUP", completion_on=now - 9000),
        ]

    # ---------- serviços ----------

    def jackett(self, path: str, query: dict[str, str], _form: dict[str, str]) -> Reply:
        if "/indexers/" not in path:
            return b""
        name = path.split("/indexers/")[1].split("/")[0]
        self.calls[name] = self.calls.get(name, 0) + 1
        if name == "1337x":
            time.sleep(self.slow_seconds)
        if name == "eztv" and self.calls[name] <= 2:
            return {"Results": [], "Indexers": [{"Name": "EZTV", "Error": "Challenge timeout\nx"}]}
        table = SERIES if "severance" in query.get("Query", "").lower() else MOVIES
        return {"Results": table.get(name, []), "Indexers": []}

    def _files(self, torrent_hash: str) -> list[dict[str, Any]]:
        names = {
            "a": ["Cosmos.Laundromat.2015.1080p.mkv"],
            "b": ["Big.Buck.Bunny.2008.720p.mkv"],
            "c": ["Sintel.2010.1080p.mkv", "Setup.exe"],
            "d": ["Tears.of.Steel.2012.1080p/Tears.of.Steel.2012.1080p.mkv"],
            "e": ["Pack.de.Curtas.2011/Curta.A.mkv", "Pack.de.Curtas.2011/Curta.B.mkv"],
        }.get(torrent_hash[:1], [])
        progress = next((t["progress"] for t in self.torrents if t["hash"] == torrent_hash), 0)
        return [
            {"index": index, "name": name, "size": 900 * 1024**2, "progress": progress, "priority": 1}
            for index, name in enumerate(names)
        ]

    def qbit(self, path: str, query: dict[str, str], form: dict[str, str]) -> Reply:
        action = path.removeprefix("/api/v2/")
        chosen = [t for t in self.torrents if t["hash"] == (form.get("hashes") or query.get("hashes"))]
        if action.startswith("torrents/") and form:
            self.qbit_calls.append(action)
        match action:
            case "transfer/info":
                return {"connection_status": "connected", "dht_nodes": 212}
            case "torrents/info":
                return chosen if "hashes" in query else self.torrents
            case "torrents/files":
                return self._files(query["hash"])
            case "torrents/add":
                self.added.append(form["urls"])
            case "torrents/stop":
                chosen[0]["state"] = "stoppedDL"
            case "torrents/start":
                chosen[0]["state"] = "downloading"
            case "torrents/delete":
                self.torrents.remove(chosen[0])
            case "torrents/removeTags":
                chosen[0]["tags"] = ""
            case "app/defaultSavePath":
                return str(self.root / "Downloads")
            case "app/preferences":
                return {}
        return "Ok."

    def byparr(self, _path: str, _query: dict[str, str], _form: dict[str, str]) -> Reply:
        return b""

    def media(self, path: str, query: dict[str, str], _form: dict[str, str]) -> Reply:
        """TMDB (/3, /img), OpenSubtitles (/os) e SubDL (/subdl)."""
        if path.startswith("/img/"):
            number = int(path.split("/p")[1].split(".")[0])
            return png(60 + number * 25 % 160, 70 + number * 47 % 150, 110 + number * 31 % 120)
        if path.startswith("/os/"):
            return self._subtitles(path, query)
        if path.startswith("/subdl"):
            return {"status": False, "error": "daily_limit"}
        parts = path.removeprefix("/3/").split("/")
        if parts[0] == "search":
            wanted = query["query"].lower()
            exact = [item for name, item in CATALOGUE.items() if name.lower() == wanted]
            if "first_air_date_year" in query or "year" in query or wanted != "severance":
                return {"results": exact}
            return {"results": [item for name, item in CATALOGUE.items() if wanted in name.lower()]}
        if "season" in parts:
            return {"episodes": self._episodes(int(parts[3]))}
        if parts[-1].isdigit():
            item = next(item for item in CATALOGUE.values() if item["id"] == int(parts[-1]))
            return item if parts[0] == "movie" else {**item, "seasons": self._seasons()}
        if parts[-1] == "recommendations":
            return {"results": [CATALOGUE["Tears of Steel"], CATALOGUE["Cosmos Laundromat"]]}
        # listas: cada página repete um para ver se não fica a dobrar
        items = list(CATALOGUE.values())
        return {"results": items[:4] if query.get("page") == "1" else items[3:]}

    @staticmethod
    def _seasons() -> list[dict[str, Any]]:
        return [
            {
                "season_number": number,
                "name": f"Temporada {number}",
                "episode_count": count,
                "air_date": air,
            }
            for number, count, air in ((1, 3, "2022-02-18"), (2, 5, day(-20)), (3, 8, day(200)))
        ]

    @staticmethod
    def _episodes(season: int) -> list[dict[str, Any]]:
        first = {1: -1200, 2: -20, 3: 200}[season]
        return [
            {
                "episode_number": number,
                "name": f"Episódio {number} da T{season}",
                "air_date": day(first + 7 * (number - 1)),
                "runtime": 48,
            }
            for number in range(1, 6)
        ]

    @staticmethod
    def _subtitles(path: str, query: dict[str, str]) -> Reply:
        if path.endswith("/features"):
            return {"data": []}
        if path.endswith("/download"):
            link = f"http://127.0.0.1:{MEDIA}/os/file.srt"
            return {"link": link, "file_name": "x.srt", "remaining": 4}
        if path.endswith("/file.srt"):
            return "1\n00:00:01,000 --> 00:00:02,000\nOlá\n"
        title = query.get("query", "sintel").title()

        def item(number: int, language: str, hashed: bool) -> dict[str, Any]:
            return {
                "attributes": {
                    "language": language,
                    "release": f"{title}.1080p.{number}",
                    "download_count": 900 - number,
                    "moviehash_match": hashed,
                    "files": [{"file_id": number}],
                    "feature_details": {"title": title, "movie_name": title, "parent_title": title},
                }
            }

        return {"data": [item(11, "pt-PT", True), item(12, "pt-BR", False), item(13, "en", False)]}

    # ---------- arranque ----------

    def start(self) -> None:
        services = (
            (JACKETT, self.jackett),
            (QBIT, self.qbit),
            (BYPARR, self.byparr),
            (MEDIA, self.media),
        )
        for port, answer in services:
            server = ThreadingHTTPServer(("127.0.0.1", port), _handler(answer))
            threading.Thread(target=server.serve_forever, daemon=True).start()

    def write_home(self) -> Path:
        """A pasta da app (TORSTACK_HOME) e uma biblioteca pequena, com vistos."""
        home = self.root / "app"
        (home / "Indexers").mkdir(parents=True, exist_ok=True)
        for name in ("1337x", "eztv", "knaben", "yts"):
            (home / "Indexers" / f"{name}.json").write_text("[]")
        (home / "ServerConfig.json").write_text('{"APIKey":"k"}')
        config = f"""
[jackett]
url = 'http://127.0.0.1:{JACKETT}'
config_dir = '{home.as_posix()}'
[qbittorrent]
url = 'http://127.0.0.1:{QBIT}'
[library]
movies = '{(self.root / "Filmes").as_posix()}'
series = '{(self.root / "Séries").as_posix()}'
notify = false
auto_subtitles = false
[safety]
antivirus = false
[opensubtitles]
api_key = 'k'
[tmdb]
api_key = 'k'
"""
        (home / "app.toml").write_text(config, encoding="utf-8")
        self._write_library(home)
        return home

    def _video(self, *parts: str) -> Path:
        path = self.root.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x1a\x45\xdf\xa3" + bytes(200 * KB))
        # a mesma data em todos: senão "Mais recentes" depende da velocidade do disco
        os.utime(path, (self.started, self.started))
        return path

    def _write_library(self, home: Path) -> None:
        sintel = self._video("Filmes", "Sintel (2010)", "Sintel (2010).mkv")
        sintel.with_name("Sintel (2010).pt-PT.srt").write_text("1\n", encoding="utf-8")
        self._video("Filmes", "Big Buck Bunny (2008)", "Big Buck Bunny (2008).mkv")
        self._video("Filmes", "Tom & Jerry's <Filme>".replace("<", "(").replace(">", ")"), "Parte 1.mkv")
        self._video("Filmes", "Tom & Jerry's (Filme)", "Parte 2.mkv")
        episodes = [
            self._video(
                "Séries", "Severance", f"Temporada {season}", f"Severance - S{season:02d}E{number:02d}.mkv"
            )
            for season, number in ((1, 1), (1, 2), (1, 3), (2, 1))
        ]
        self._video("Séries", "Anime Solto", "Anime Solto - 05.mkv")
        for name in ("Curta.A.mkv", "Curta.B.mkv"):
            self._video("Downloads", "Pack.de.Curtas.2011", name)
        self._video("Downloads", "Tears.of.Steel.2012.1080p", "Tears.of.Steel.2012.1080p.mkv")
        now = time.time()

        def watched(path: Path, position: float, eof: bool, ago: float) -> str:
            event = {
                "source": "mpv",
                "path": str(path.resolve()),
                "at": now - ago,
                "position": position,
                "duration": 5400,
                "eof": eof,
            }
            return json.dumps(event, ensure_ascii=False) + "\n"

        lines = watched(sintel, 1800, False, 500) + watched(episodes[0], 0, True, 9000)
        (home / "watch.jsonl").write_text(lines, encoding="utf-8")

    # ---------- o sistema ----------

    def quiet(self, platform: Any) -> None:
        """Troca o que abre janelas ou corre programas; chamar antes de importar o resto da app."""
        platform.launch = lambda argv: self.opened.append(f"launch {Path(argv[-1]).name}")
        platform.open_folder = lambda folder: self.opened.append(f"folder {Path(folder).name}")
        platform.notify = lambda title, body: self.opened.append(f"notify {title}")
        platform.program = lambda name: name
        platform.run = self._run

    @staticmethod
    def _run(argv: list[str], **_options: Any) -> subprocess.CompletedProcess[Any]:
        name = Path(argv[0]).stem
        if name == "ffprobe":
            streams = [
                {"index": 2, "codec_name": "subrip", "tags": {"language": "eng", "title": "Full"}},
                {"index": 3, "codec_name": "hdmv_pgs_subtitle", "tags": {"language": "por"}},
            ]
            return subprocess.CompletedProcess(argv, 0, json.dumps({"streams": streams}).encode(), b"")
        time.sleep(1.2)
        Path(argv[-1]).write_text("1\n00:00:01,000 --> 00:00:02,000\nOlá\n", encoding="utf-8")
        output = "offset seconds: 1.500\nframerate scale factor: 1.000"
        return subprocess.CompletedProcess(argv, 0, output, "")


def _handler(
    answer: Callable[[str, dict[str, str], dict[str, str]], Reply],
) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _reply(self) -> None:
            url = urllib.parse.urlsplit(self.path)
            query = dict(urllib.parse.parse_qsl(url.query))
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            form = {}
            if "form-urlencoded" in (self.headers.get("Content-Type") or ""):
                form = dict(urllib.parse.parse_qsl(raw.decode()))
            body = answer(url.path, query, form)
            if isinstance(body, dict | list):
                body = json.dumps(body)
            data = body.encode() if isinstance(body, str) else body
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        do_GET = do_POST = do_HEAD = _reply

    return Handler
