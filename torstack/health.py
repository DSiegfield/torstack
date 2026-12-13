"""Saúde dos serviços: o que está mesmo a funcionar, se os downloads cabem no disco e que fontes falham.

As fontes (indexers do Jackett) que falham seguidas ficam em pausa cada vez mais tempo, como no Sonarr:
cada falha sobe um degrau de PAUSES, cada sucesso desce um e acaba logo com a pausa.
"""

from __future__ import annotations

import enum
import math
import os
import shutil
import socket
import sqlite3
import statistics
import threading
import urllib.parse
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

MINUTE = 60.0
HOUR = 60 * MINUTE
DAY = 24 * HOUR
GB = 1024**3
# a 1.ª falha não conta: acontece a todas
PAUSES = (0.0, 5 * MINUTE, 15 * MINUTE, HOUR, 3 * HOUR, 6 * HOUR, 12 * HOUR, DAY)
KEEP = 30 * DAY
# com menos do que isto livre (depois dos downloads em curso) avisa
DISK_RESERVE = 5 * GB
CONNECT_TIMEOUT = 0.5
REPLY_TIMEOUT = 2.0


class Light(enum.Enum):
    UP = "up"
    WARN = "warn"
    DOWN = "down"


class Connection(enum.Enum):
    """`connection_status` do qBittorrent."""

    CONNECTED = "connected"
    FIREWALLED = "firewalled"
    DISCONNECTED = "disconnected"


@dataclass(frozen=True)
class Transfer:
    """O que o qBittorrent diz da ligação dele (transfer/info)."""

    connection: Connection
    dht_nodes: int


@dataclass(frozen=True)
class Pill:
    name: str
    light: Light
    note: str = ""  # à vista, ao lado do nome
    detail: str = ""  # a explicação, ao passar o rato


# ---------- serviços ----------


def answers(url: str) -> bool:
    """Se há mesmo um servidor HTTP: com o Docker a porta abre antes de o programa lá dentro arrancar."""
    parts = urllib.parse.urlsplit(url)
    host, port = parts.hostname or "127.0.0.1", parts.port or (443 if parts.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=CONNECT_TIMEOUT) as connection:
            if parts.scheme == "https":
                return True
            connection.settimeout(REPLY_TIMEOUT)
            connection.sendall(f"HEAD / HTTP/1.0\r\nHost: {parts.netloc}\r\n\r\n".encode())
            try:
                alive = bool(connection.recv(4096))
                while connection.recv(4096):  # até ao fim: cortar a meio dá erros no log do serviço
                    pass
                return alive
            except TimeoutError:
                return True  # ocupado (o Byparr a resolver um desafio), mas está lá
    except OSError:
        return False


def service_pill(name: str, up: bool) -> Pill:
    return Pill(name, Light.UP) if up else Pill(name, Light.DOWN, "parado", "Não está a responder")


def qbit_pill(name: str, transfer: Transfer) -> Pill:
    nodes = f"{transfer.dht_nodes} nós DHT"
    match transfer.connection:
        case Connection.CONNECTED:
            return Pill(name, Light.UP, detail=f"Ligado, com a porta aberta · {nodes}")
        case Connection.FIREWALLED:
            detail = f"Ninguém de fora consegue ligar-se: descarrega na mesma, mas com menos peers · {nodes}"
            return Pill(name, Light.WARN, "porta fechada", detail)
        case Connection.DISCONNECTED:
            return Pill(name, Light.DOWN, "sem ligação", f"O qBittorrent está sem rede · {nodes}")


# ---------- disco ----------


@dataclass(frozen=True)
class Download:
    """O que falta a um download em curso, e para onde vai."""

    folder: Path
    left: int


def _existing(folder: Path) -> Path:
    """A pasta, ou a primeira acima dela que já exista."""
    return next((path for path in (folder, *folder.parents) if path.exists()), folder)


def disk_pill(free: int, needed: int) -> Pill:
    name = "Disco"
    detail = f"{_gb(free)} livres"
    if needed:
        detail += f" · faltam descarregar {_gb(needed)}"
    if needed > free:
        return Pill(name, Light.DOWN, f"não cabe: faltam {_gb(needed - free)}", detail)
    if free - needed < DISK_RESERVE:
        return Pill(name, Light.WARN, f"quase cheio: sobram {_gb(free - needed)}", detail)
    return Pill(name, Light.UP, f"{_gb(free)} livres", detail)


def measure_disk(folder: Path, downloads: Iterable[Download]) -> Pill:
    """O disco da pasta dos downloads, com os que vão para lá."""
    here = _existing(folder)
    device = os.stat(here).st_dev
    needed = sum(item.left for item in downloads if os.stat(_existing(item.folder)).st_dev == device)
    return disk_pill(shutil.disk_usage(here).free, needed)


def _gb(size: int) -> str:
    value = size / GB
    return f"{math.floor(value)} GB" if value >= 10 else f"{value:.1f} GB".replace(".", ",")


# ---------- fontes ----------


@dataclass(frozen=True)
class Check:
    """Uma pesquisa numa fonte; `error` vazio = correu bem."""

    at: float
    seconds: float
    error: str = ""


@dataclass(frozen=True)
class IndexerHealth:
    """Horas em segundos desde 1970; 0 = nunca (ou não se aplica)."""

    name: str
    paused_until: float = 0.0
    failing_since: float = 0.0
    last_ok: float = 0.0
    error: str = ""
    # as últimas 24 h
    tries: int = 0
    successes: int = 0
    typical_seconds: float = 0.0


def indexer_health(name: str, checks: Iterable[Check], now: float) -> IndexerHealth:
    """O estado de uma fonte a partir do histórico, do mais antigo para o mais recente."""
    level = 0
    until = since = last_ok = 0.0
    error = ""
    recent: list[Check] = []
    for check in checks:
        if check.at > now - DAY:
            recent.append(check)
        if not check.error:
            level = max(0, level - 1)
            until = since = 0.0
            last_ok, error = check.at, ""
            continue
        error = check.error
        since = since or check.at
        # falhar durante a pausa ("testar já", pedidos em paralelo) não a aumenta
        if check.at >= until:
            until = check.at + PAUSES[min(level, len(PAUSES) - 1)]
            level += 1
    good = [check.seconds for check in recent if not check.error]
    return IndexerHealth(
        name=name,
        paused_until=until if until > now else 0.0,
        failing_since=since,
        last_ok=last_ok,
        error=error,
        tries=len(recent),
        successes=len(good),
        typical_seconds=round(statistics.median(good), 1) if good else 0.0,
    )


class HealthLog:
    """O histórico das pesquisas por fonte, num SQLite pequeno (sobrevive a desligar a app)."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    def _open(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        base = sqlite3.connect(self._path)
        try:
            base.execute(
                "CREATE TABLE IF NOT EXISTS checks"
                " (indexer TEXT NOT NULL, at REAL NOT NULL, seconds REAL NOT NULL, error TEXT NOT NULL)"
            )
        except sqlite3.Error:
            base.close()  # ficheiro estragado: não o deixar preso
            raise
        return base

    def add(self, indexer: str, check: Check) -> None:
        with self._lock, closing(self._open()) as base, base:
            base.execute(
                "INSERT INTO checks VALUES (?, ?, ?, ?)", (indexer, check.at, check.seconds, check.error)
            )
            base.execute("DELETE FROM checks WHERE at < ?", (check.at - KEEP,))

    def health(self, indexers: Iterable[str], now: float) -> list[IndexerHealth]:
        with self._lock, closing(self._open()) as base:
            rows = base.execute("SELECT indexer, at, seconds, error FROM checks ORDER BY at").fetchall()
        history: dict[str, list[Check]] = {}
        for indexer, at, seconds, error in rows:
            history.setdefault(str(indexer), []).append(Check(float(at), float(seconds), str(error)))
        return [indexer_health(name, history.get(name, []), now) for name in indexers]
