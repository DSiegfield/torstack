"""A página antiga em cima dos serviços novos. Sai quando a última vista passar."""

import argparse
import contextlib
import enum
import json
import sys
import urllib.parse
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from torstack.app import App
from torstack.config import Config
from torstack.downloads.qbittorrent import TAG_BLOCKED, TAG_CHECKING, TorrentAction
from torstack.downloads.service import SafetyChoice
from torstack.library.media import Chart
from torstack.names import MediaKind
from torstack.net import AppError, as_int, as_str
from torstack.search.models import Category
from torstack.subtitles.models import SubtitleProvider
from torstack.videos import VideoTarget

HOST, PORT = "127.0.0.1", 8099
ALLOWED_HOSTS = frozenset({f"127.0.0.1:{PORT}", f"localhost:{PORT}"})


def _plain(value: object) -> object:
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"não sei mandar {type(value).__name__} em JSON")


class Handler(BaseHTTPRequestHandler):
    app: App
    server_version = "torstack"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send(self, status: HTTPStatus, body: bytes, content_type: str, cache: str = "no-store") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def _json(self, value: object, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(value, ensure_ascii=False, default=_plain).encode()
        self._send(status, body, "application/json; charset=utf-8")

    def _guard(self) -> None:
        # contra DNS rebinding e pedidos de outras origens
        if self.headers.get("Host") not in ALLOWED_HOSTS:
            raise AppError(HTTPStatus.FORBIDDEN, "host não permitido")
        origin = self.headers.get("Origin")
        if self.command == "POST":
            if origin is not None and urllib.parse.urlsplit(origin).netloc not in ALLOWED_HOSTS:
                raise AppError(HTTPStatus.FORBIDDEN, "origem não permitida")
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                raise AppError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "esperava JSON")

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length > 16384:
            raise AppError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "pedido grande demais")
        value = json.loads(self.rfile.read(length) or b"{}")
        if not isinstance(value, dict):
            raise AppError(HTTPStatus.BAD_REQUEST, "esperava um objeto JSON")
        return value

    def _handle(self) -> None:
        try:
            self._guard()
            url = urllib.parse.urlsplit(self.path)
            params = {key: values[0] for key, values in urllib.parse.parse_qs(url.query).items()}
            self._route(url.path, params)
        except AppError as error:
            self._json({"error": error.message}, error.status)
        except (ValueError, KeyError, json.JSONDecodeError) as error:
            self._json({"error": f"pedido inválido: {error}"}, HTTPStatus.BAD_REQUEST)

    def _target(self, values: dict[str, Any]) -> VideoTarget:
        """O vídeo de um pedido: da biblioteca ({path}) ou de um torrent ({hash, index})."""
        if "path" in values:
            return self.app.library.target(as_str(values["path"]))
        index = values.get("index")
        return self.app.downloads.target(
            as_str(values.get("hash")), int(index) if isinstance(index, str) else as_int(index)
        )

    def _route(self, path: str, params: dict[str, str]) -> None:
        app = self.app
        match (self.command, path):
            case ("GET", "/"):
                self._send(
                    HTTPStatus.OK,
                    (Path(__file__).parents[1] / "index.html").read_bytes(),
                    "text/html; charset=utf-8",
                )
            case ("GET", "/api/status"):
                self._json(
                    {
                        "pills": [asdict(p) for p in app.status.pills()[:-1]],
                        "subtitles": app.config.subtitles.any_provider,
                        "tmdb": bool(app.config.tmdb.api_key),
                    }
                )
            case ("GET", "/api/search"):
                query = params.get("q", "").strip()
                if not query:
                    raise AppError(HTTPStatus.BAD_REQUEST, "pesquisa vazia")
                category = Category[params.get("cat", "ALL")]
                self._json(asdict(app.search.search(query, category, params.get("indexer", ""))))
            case ("GET", "/api/indexers"):
                self._json([asdict(indexer) for indexer in app.search.indexers()])
            case ("POST", "/api/add"):
                link = as_str(self._body().get("link"))
                app.downloads.add(link)
                self._json({"ok": True})
            case ("GET", "/api/torrents"):
                notes = dict(app.downloads.auto.notes)
                self._json(
                    [
                        {
                            **asdict(torrent),
                            "note": notes.get(torrent.hash, ""),
                            "checking": TAG_CHECKING in torrent.tags,
                            "safety": asdict(app.downloads.inspector.verdict_of(torrent)),
                        }
                        for torrent in app.downloads.qbit.torrents()
                    ]
                )
            case ("POST", "/api/torrent"):
                body = self._body()
                action = TorrentAction(as_str(body.get("action")))
                torrent_hash = as_str(body.get("hash"))
                if action is TorrentAction.START and (
                    {TAG_BLOCKED, TAG_CHECKING} & set(app.downloads.qbit.torrent(torrent_hash).tags)
                ):
                    raise AppError(HTTPStatus.CONFLICT, "este torrent ainda não passou na verificação")
                app.downloads.qbit.act(torrent_hash, action)
                self._json({"ok": True})
            case ("POST", "/api/safety"):
                body = self._body()
                app.downloads.resolve_block(
                    as_str(body.get("hash")), SafetyChoice(as_str(body.get("choice")))
                )
                self._json({"ok": True})
            case ("GET", "/api/videos"):
                self._json([asdict(video) for video in app.downloads.videos(params["hash"])])
            case ("GET", "/api/subtitles"):
                self._json(asdict(app.subtitles.find(self._target(dict(params)))))
            case ("POST", "/api/subtitles"):
                body = self._body()
                try:
                    provider = SubtitleProvider(as_str(body.get("provider")) or "opensubtitles")
                except ValueError as error:
                    raise AppError(HTTPStatus.BAD_REQUEST, "fonte de legendas inválida") from error
                saved = app.subtitles.save(
                    self._target(body),
                    provider,
                    str(body.get("file_id", "")),
                    as_str(body.get("language")),
                )
                self._json(asdict(saved))
            case ("GET", "/api/embedded"):
                self._json([asdict(track) for track in app.subtitles.embedded(self._target(dict(params)))])
            case ("POST", "/api/embedded"):
                body = self._body()
                saved_path = app.subtitles.extract(self._target(body), as_int(body.get("stream")))
                self._json({"ok": True, "name": saved_path.name})
            case ("POST", "/api/subsync"):
                body = self._body()
                job = app.subtitles.syncer.start(self._target(body), as_str(body.get("subtitle")))
                self._json(asdict(job))
            case ("GET", "/api/subsync"):
                self._json([asdict(job) for job in app.subtitles.syncer.jobs_for(self._target(dict(params)))])
            case ("POST", "/api/play"):
                body = self._body()
                if "path" in body:
                    name = app.player.play(app.library.target(as_str(body["path"])))
                else:
                    index = body.get("index")
                    name = app.player.play(
                        app.downloads.playable(
                            as_str(body.get("hash")), None if index is None else as_int(index)
                        )
                    )
                self._json({"ok": True, "name": name})
            case ("POST", "/api/open"):
                body = self._body()
                if "path" in body:
                    folder = app.library.folder(as_str(body["path"]))
                else:
                    folder = app.downloads.folder(as_str(body.get("hash")))
                app.player.show_folder(folder)
                self._json({"ok": True, "folder": str(folder)})
            case ("GET", "/api/library"):
                self._json(asdict(app.library.contents()))
            case ("POST", "/api/watched"):
                body = self._body()
                app.library.mark_watched(
                    app.library.target(as_str(body.get("path"))), body.get("watched") is True
                )
                self._json({"ok": True})
            case ("GET", "/api/info"):
                kind = params.get("kind")
                info = app.library.info(params.get("name", ""), MediaKind(kind) if kind else None)
                self._json(info.to_json() if info else None)
            case ("GET", "/api/series/search"):
                name = params.get("name", "").strip()
                if not name:
                    raise AppError(HTTPStatus.BAD_REQUEST, "falta o nome da série")
                episode = params.get("episode")
                season = int(params.get("season", "1"))
                wanted = int(episode) if episode else None
                self._json(asdict(app.search.search_season(name, season, wanted, params.get("indexer", ""))))
            case ("GET", "/api/tmdb/find"):
                media = MediaKind(params.get("kind", "series"))
                found = app.library.tmdb.find(media, params.get("q", ""))
                self._json([asdict(pick) for pick in app.library.picks(media, found)])
            case ("GET", "/api/tmdb/discover"):
                media = MediaKind(params.get("kind", "movie"))
                chart = Chart(params.get("chart", "trending"))
                found = app.library.tmdb.discover(chart, media, int(params.get("page", "1")))
                self._json([asdict(pick) for pick in app.library.picks(media, found)])
            case ("GET", "/api/tmdb/similar"):
                media = MediaKind(params.get("kind", "movie"))
                found = app.library.tmdb.similar(media, int(params.get("id", "0")))
                self._json([asdict(pick) for pick in app.library.picks(media, found)])
            case ("GET", "/api/tmdb/series"):
                self._json(asdict(app.library.series_view(int(params.get("id", "0")))))
            case ("GET", "/api/tmdb/season"):
                episodes = app.library.tmdb.season(int(params.get("id", "0")), int(params.get("season", "1")))
                self._json([asdict(episode) for episode in episodes])
            case ("GET", "/api/poster"):
                image = app.library.poster(
                    MediaKind(params.get("kind", "")), int(params.get("id", "0")), params.get("path", "")
                )
                content_type = "image/png" if image.startswith(b"\x89PNG") else "image/jpeg"
                self._send(HTTPStatus.OK, image, content_type, "private, max-age=604800")
            case _:
                raise AppError(HTTPStatus.NOT_FOUND, "não existe")

    def handle(self) -> None:
        # a página fechou-se a meio de um pedido: não é um erro
        with contextlib.suppress(ConnectionError):
            super().handle()

    def do_GET(self) -> None:
        self._handle()

    def do_POST(self) -> None:
        self._handle()


def main() -> None:
    parser = argparse.ArgumentParser(description="torstack: página local em http://localhost:8099")
    parser.add_argument("--log", type=Path, help="escreve o log neste ficheiro (pythonw não tem consola)")
    args = parser.parse_args()
    if args.log is not None:
        args.log.parent.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = args.log.open("a", encoding="utf-8", buffering=1)
    app = App(Config.load())
    Handler.app = app
    app.start_workers()
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
