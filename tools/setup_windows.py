"""Prepara o torstack com os serviços em Docker (idempotente; corre pelo `torstack setup`).

1. Cria as pastas em TORSTACK_ROOT (Downloads, Filmes, Séries, config, app).
2. Escreve app\\app.toml com os valores do Docker, se ainda não existir.
3. Com os containers no ar: password do qBittorrent (admin/adminadmin) e pasta de downloads,
   Byparr e timeout de 120 s no Jackett, e os indexers que havia no Linux.

Só biblioteca padrão. Uso: python tools/setup_windows.py [--root D:/Torstack] [--only-files]
"""

from __future__ import annotations

import argparse
import http.client
import http.cookiejar
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

QBIT = "http://127.0.0.1:8080"
JACKETT = "http://127.0.0.1:9117"
USERNAME = "admin"
PASSWORD = "adminadmin"
# os do Linux: os rápidos sem Cloudflare (TPB, YTS, Nyaa, Knaben) e os que passam pelo Byparr (1337x, EZTV)
INDEXERS = ("thepiratebay", "yts", "nyaasi", "knaben", "1337x", "eztv")
# a 1.ª resolução do Byparr leva 35 a 77 s; o Jackett espera isto + 5 s
FLARESOLVERR_TIMEOUT_MS = 120_000
TEMP_PASSWORD = re.compile(r"temporary password is provided for this session:\s*(\S+)")
NO_WINDOW = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))

APP_TOML = """# Gerado pelo tools/setup_windows.py: os serviços correm em Docker (docker/compose.yml).
# Ver app.example.toml para o resto das opções.

[qbittorrent]
url = "http://127.0.0.1:8080"
username = "admin"
password = "adminadmin"
# o qBittorrent (no container) vai buscar os .torrent do Jackett pela rede do Docker
jackett_url = "http://jackett:9117"

[paths]
# o qBittorrent vê {root} como /data
container = "/data"
host = '{root}'

[jackett]
url = "http://127.0.0.1:9117"
config_dir = '{root}/config/jackett/Jackett'

[opensubtitles]
api_key = ""
username = ""
password = ""
languages = ["pt-pt", "pt-br", "en"]

[subdl]
api_key = ""

[tmdb]
api_key = ""
language = "pt-PT"

[library]
enabled = true
movies = '{root}/Filmes'
series = '{root}/Séries'
notify = true
auto_subtitles = true
max_ratio = 2.0
max_seeding_minutes = 10080
"""


class SetupError(Exception):
    pass


def say(text: str) -> None:
    print(f"setup: {text}", flush=True)


def make_files(root: Path) -> None:
    for name in ("Downloads", "Filmes", "Séries", "config/jackett", "config/qbittorrent", "app/cache"):
        (root / name).mkdir(parents=True, exist_ok=True)
    toml = root / "app" / "app.toml"
    if toml.exists():
        say(f"{toml} já existe (não mexo)")
        return
    toml.write_text(APP_TOML.format(root=root.as_posix()), encoding="utf-8", newline="\n")
    say(f"escrevi {toml} (faltam as chaves de legendas e TMDB)")


def wait_port(url: str, name: str, seconds: float = 120) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(url, timeout=3).close()
            return
        except urllib.error.HTTPError:
            return  # responde (mesmo que com 401/403/redirect): está no ar
        except (urllib.error.URLError, OSError):
            time.sleep(2)
    raise SetupError(f"o {name} não respondeu em {url} ({seconds:.0f} s)")


class Client:
    def __init__(self, base: str) -> None:
        self.base = base
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def call(self, path: str, form: dict[str, str] | None = None, body: Any = None) -> bytes:
        data: bytes | None = None
        headers = {"Referer": self.base}
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(f"{self.base}{path}", data=data, headers=headers)
        # logo a seguir ao `compose up` o Jackett aceita ligações e fecha-as até acabar de arrancar
        for attempt in range(1, 7):
            try:
                with self.opener.open(request, timeout=60) as reply:
                    raw: bytes = reply.read()
                return raw
            except urllib.error.HTTPError:
                raise
            except (urllib.error.URLError, http.client.RemoteDisconnected, ConnectionError):
                if attempt == 6:
                    raise
                time.sleep(5)
        raise AssertionError("inalcançável")


# ---------- qBittorrent ----------


def qbit_temp_password() -> str:
    logs = subprocess.run(
        ["docker", "logs", "torstack-qbittorrent"],
        capture_output=True,
        text=True,
        check=False,
        creationflags=NO_WINDOW,
    )
    found = TEMP_PASSWORD.findall(logs.stdout + logs.stderr)
    if not found:
        raise SetupError("não encontrei a password temporária do qBittorrent no `docker logs`")
    return str(found[-1])


def qbit_login(client: Client, password: str) -> bool:
    try:
        reply = client.call("/api/v2/auth/login", form={"username": USERNAME, "password": password})
    except urllib.error.HTTPError:
        return False
    # o 4.x responde "Ok."/"Fails."; o 5.x responde 204 (certo) ou 401 (errado)
    return reply.strip() != b"Fails."


def setup_qbit() -> None:
    wait_port(QBIT, "qBittorrent")
    client = Client(QBIT)
    if qbit_login(client, PASSWORD):
        say("qBittorrent: login admin/adminadmin ok")
    elif qbit_login(client, qbit_temp_password()):
        say("qBittorrent: entrei com a password temporária")
    else:
        raise SetupError(
            "o qBittorrent recusou as duas passwords (ban de IP? `docker restart torstack-qbittorrent`)"
        )
    preferences = {
        "web_ui_username": USERNAME,
        "web_ui_password": PASSWORD,
        "save_path": "/data/Downloads",
        "temp_path_enabled": False,
        "listen_port": 6881,
        "upnp": False,
        "random_port": False,
    }
    client.call("/api/v2/app/setPreferences", form={"json": json.dumps(preferences)})
    say("qBittorrent: password, /data/Downloads e porta 6881")


# ---------- Jackett ----------


def setup_jackett() -> None:
    wait_port(JACKETT, "Jackett", seconds=180)
    client = Client(JACKETT)
    client.call("/UI/Dashboard")  # cookie da sessão (sem password de admin, fica logo dentro)
    config = json.loads(client.call("/api/v2.0/server/config"))
    if not isinstance(config, dict):
        raise SetupError("o Jackett devolveu uma config inesperada")
    config["flaresolverrurl"] = "http://byparr:8191"
    config["flaresolverr_maxtimeout"] = FLARESOLVERR_TIMEOUT_MS
    client.call("/api/v2.0/server/config", body=config)
    say("Jackett: FlareSolverr = Byparr, timeout 120 s")
    configured = json.loads(client.call("/api/v2.0/indexers?configured=true"))
    have = {item.get("id") for item in configured if isinstance(item, dict)}
    for indexer in INDEXERS:
        if indexer in have:
            say(f"Jackett: {indexer} já está")
            continue
        try:
            fields = json.loads(client.call(f"/api/v2.0/indexers/{indexer}/config"))
            client.call(f"/api/v2.0/indexers/{indexer}/config", body=fields)
            say(f"Jackett: {indexer} adicionado")
        except urllib.error.HTTPError as error:
            # o 1337x/EZTV testam o site ao gravar: se a Cloudflare ganhar, fica para a UI do Jackett
            detail = error.read().decode(errors="replace")[:200]
            say(f"Jackett: {indexer} falhou ({error.code}: {detail}); adicionar em {JACKETT}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path("D:/Torstack"))
    parser.add_argument("--only-files", action="store_true", help="só pastas e app.toml (sem os containers)")
    args = parser.parse_args()
    root: Path = args.root
    make_files(root)
    if args.only_files:
        return 0
    try:
        setup_qbit()
        setup_jackett()
    except (SetupError, urllib.error.URLError, OSError, ValueError) as error:
        say(f"ERRO: {error}")
        return 1
    say("pronto")
    return 0


if __name__ == "__main__":
    sys.exit(main())
