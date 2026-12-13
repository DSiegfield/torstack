"""O cliente da API do qBittorrent."""

from __future__ import annotations

import enum
import http.cookiejar
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from http import HTTPStatus
from pathlib import Path
from typing import Any

from torstack.config import QbitConfig
from torstack.health import Connection, Transfer
from torstack.net import AppError, as_float, as_int, as_str, fetch, json_list, json_object

# parados à mão ou pela triagem: não vão ocupar mais disco enquanto ninguém os arrancar
STOPPED_STATES = frozenset({"stoppedDL", "pausedDL"})
# estados do qBittorrent com o torrent completo e parado no sítio (nem a verificar nem a mover)
SETTLED_STATES = frozenset({"uploading", "stalledUP", "queuedUP", "stoppedUP", "pausedUP", "forcedUP"})
# etiquetas no qBittorrent: a triagem sobrevive a desligar a app a meio
TAG_CHECKING = "torstack-verificar"
TAG_BLOCKED = "torstack-bloqueado"
TAG_WARNED = "torstack-aviso"
TAG_ALLOWED = "torstack-confiado"
JACKETT_LOCAL_PREFIXES = ("http://127.0.0.1:9117/", "http://localhost:9117/")


def jackett_link_for_qbit(link: str, jackett_url: str) -> str:
    """Os links do proxy do Jackett apontam para 127.0.0.1, que no container do qBittorrent é ele próprio."""
    if not jackett_url:
        return link
    for prefix in JACKETT_LOCAL_PREFIXES:
        if link.startswith(prefix):
            return f"{jackett_url.rstrip('/')}/{link[len(prefix) :]}"
    return link


class TorrentAction(enum.Enum):
    STOP = "stop"
    START = "start"
    DELETE = "delete"


@dataclass(frozen=True)
class Torrent:
    hash: str
    name: str
    progress: float
    state: str
    size: int
    download_speed: int
    upload_speed: int
    eta: int
    seeders: int
    save_path: str
    content_path: str
    peers: int = 0
    # segundos desde 1970; completion_on fica a 0 (ou negativo) enquanto não acaba
    added_on: int = 0
    completion_on: int = 0
    tags: tuple[str, ...] = ()
    amount_left: int = 0  # bytes por descarregar (só os ficheiros escolhidos)

    @classmethod
    def from_json(cls, item: dict[str, Any]) -> Torrent:
        return cls(
            hash=as_str(item.get("hash")),
            name=as_str(item.get("name")),
            progress=as_float(item.get("progress")),
            state=as_str(item.get("state")),
            size=as_int(item.get("size")),
            download_speed=as_int(item.get("dlspeed")),
            upload_speed=as_int(item.get("upspeed")),
            eta=as_int(item.get("eta")),
            seeders=as_int(item.get("num_seeds")),
            save_path=as_str(item.get("save_path")),
            content_path=as_str(item.get("content_path")),
            peers=as_int(item.get("num_leechs")),
            added_on=as_int(item.get("added_on")),
            completion_on=as_int(item.get("completion_on")),
            tags=tuple(tag.strip() for tag in as_str(item.get("tags")).split(",") if tag.strip()),
            amount_left=as_int(item.get("amount_left")),
        )


@dataclass(frozen=True)
class TorrentFile:
    index: int
    name: str
    size: int
    progress: float
    # falso = o qBittorrent não o descarrega (prioridade 0)
    wanted: bool = True

    @classmethod
    def from_json(cls, item: dict[str, Any]) -> TorrentFile:
        return cls(
            index=as_int(item.get("index")),
            name=as_str(item.get("name")),
            size=as_int(item.get("size")),
            progress=as_float(item.get("progress")),
            wanted=item.get("priority") != 0,
        )


class Qbit:
    def __init__(self, config: QbitConfig) -> None:
        self._config = config
        self._lock = threading.Lock()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def _login(self) -> None:
        body = urllib.parse.urlencode({"username": self._config.username, "password": self._config.password})
        request = urllib.request.Request(f"{self._config.url}/api/v2/auth/login", data=body.encode())
        request.add_header("Referer", self._config.url)
        try:
            reply = fetch(request, self._opener)
        except urllib.error.HTTPError as error:
            raise AppError(HTTPStatus.BAD_GATEWAY, f"o qBittorrent recusou o login ({error.code})") from error
        if reply.strip() == b"Fails.":
            raise AppError(HTTPStatus.BAD_GATEWAY, "user/password do qBittorrent errados (ver app.toml)")

    def _call(self, path: str, form: dict[str, str] | None = None) -> bytes:
        url = f"{self._config.url}/api/v2/{path}"
        with self._lock:
            for attempt in (1, 2):
                data = urllib.parse.urlencode(form).encode() if form is not None else None
                request = urllib.request.Request(url, data=data)
                request.add_header("Referer", self._config.url)
                try:
                    return fetch(request, self._opener)
                except urllib.error.HTTPError as error:
                    if error.code in (401, 403) and attempt == 1:
                        self._login()
                        continue
                    raise AppError(HTTPStatus.BAD_GATEWAY, f"qBittorrent: {path} deu {error.code}") from error
        raise AssertionError("inalcançável")

    def _here(self, torrent: Torrent) -> Torrent:
        paths = self._config.paths
        if not paths.active:
            return torrent
        return replace(
            torrent,
            save_path=paths.to_host(torrent.save_path),
            content_path=paths.to_host(torrent.content_path),
        )

    def add(self, link: str) -> None:
        """Entra parado e etiquetado: só arranca depois de o Guard ver a lista de ficheiros."""
        link = jackett_link_for_qbit(link, self._config.jackett_url)
        form = {"urls": link, "stopped": "true", "stopCondition": "MetadataReceived", "tags": TAG_CHECKING}
        reply = self._call("torrents/add", form)
        if reply.strip() == b"Fails.":
            raise AppError(HTTPStatus.BAD_GATEWAY, "o qBittorrent não aceitou este torrent")

    def torrents(self) -> list[Torrent]:
        return [
            self._here(Torrent.from_json(item))
            for item in json_list(self._call("torrents/info?sort=added_on&reverse=true"))
        ]

    def torrent(self, torrent_hash: str) -> Torrent:
        query = urllib.parse.urlencode({"hashes": torrent_hash})
        found = json_list(self._call(f"torrents/info?{query}"))
        if not found:
            raise AppError(HTTPStatus.NOT_FOUND, "torrent não encontrado")
        return self._here(Torrent.from_json(found[0]))

    def files(self, torrent_hash: str) -> list[TorrentFile]:
        query = urllib.parse.urlencode({"hash": torrent_hash})
        return [TorrentFile.from_json(item) for item in json_list(self._call(f"torrents/files?{query}"))]

    def act(self, torrent_hash: str, action: TorrentAction, *, delete_files: bool = False) -> None:
        form = {"hashes": torrent_hash}
        if action is TorrentAction.DELETE:
            form["deleteFiles"] = "true" if delete_files else "false"
        self._call(f"torrents/{action.value}", form)

    def transfer(self) -> Transfer:
        info = json_object(self._call("transfer/info"))
        return Transfer(
            connection=Connection(as_str(info.get("connection_status"))),
            dht_nodes=as_int(info.get("dht_nodes")),
        )

    def default_save_path(self) -> Path:
        return Path(self._config.paths.to_host(self._call("app/defaultSavePath").decode().strip()))

    def rename_file(self, torrent_hash: str, old_path: str, new_path: str) -> None:
        self._call("torrents/renameFile", {"hash": torrent_hash, "oldPath": old_path, "newPath": new_path})

    def set_location(self, torrent_hash: str, location: Path) -> None:
        where = self._config.paths.to_container(location)
        self._call("torrents/setLocation", {"hashes": torrent_hash, "location": where})

    def add_tag(self, torrent_hash: str, tag: str) -> None:
        self._call("torrents/addTags", {"hashes": torrent_hash, "tags": tag})

    def remove_tag(self, torrent_hash: str, tag: str) -> None:
        self._call("torrents/removeTags", {"hashes": torrent_hash, "tags": tag})

    def want_files(self, torrent_hash: str, indexes: tuple[int, ...], wanted: bool) -> None:
        ids = "|".join(str(index) for index in indexes)
        self._call("torrents/filePrio", {"hash": torrent_hash, "id": ids, "priority": "1" if wanted else "0"})

    def exclude_names(self, patterns: tuple[str, ...]) -> None:
        """Liga os "Excluded file names" do qBittorrent, sem perder os que já lá estavam."""
        preferences = json_object(self._call("app/preferences"))
        # desligada, a lista antiga não valia: não a ressuscitar
        enabled = preferences.get("excluded_file_names_enabled") is True
        current = as_str(preferences.get("excluded_file_names")).splitlines() if enabled else []
        names = list(dict.fromkeys([*(line.strip() for line in current if line.strip()), *patterns]))
        if names != current:
            self.set_preferences(
                {"excluded_file_names_enabled": True, "excluded_file_names": "\n".join(names)}
            )

    def set_preferences(self, preferences: dict[str, object]) -> None:
        self._call("app/setPreferences", {"json": json.dumps(preferences)})
