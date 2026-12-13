"""Números e datas em texto, como a página os mostra."""

from __future__ import annotations

import hashlib
import math
import time
import urllib.parse
from datetime import date, datetime

DAY = 86400


def size(count: int) -> str:
    if not count:
        return "—"
    value, unit = float(count), 0
    units = ("B", "KB", "MB", "GB", "TB")
    while value >= 1024 and unit < len(units) - 1:
        value /= 1024
        unit += 1
    return f"{value:.{1 if value < 10 and unit else 0}f} {units[unit]}"


def ago(published: str) -> str:
    """Há quanto tempo saiu um torrent ("3 d", "2 m", "1 a")."""
    try:
        at = datetime.fromisoformat(published).timestamp()
    except (ValueError, OSError, OverflowError):
        return "—"
    if at < DAY:
        return "—"
    days = math.floor((time.time() - at) / DAY)
    if days < 1:
        return "hoje"
    if days < 30:
        return f"{days} d"
    return f"{days // 30} m" if days < 365 else f"{days // 365} a"


def eta(seconds: int) -> str:
    """O que falta a um download; vazio se não se sabe."""
    if seconds <= 0 or seconds >= 100 * DAY:
        return ""
    if seconds < 60:
        return f"{seconds} s"
    if seconds < 3600:
        return f"{round(seconds / 60)} min"
    return f"{seconds // 3600} h {round(seconds % 3600 / 60)} min"


def clock(seconds: float) -> str:
    """Uma posição ou duração de vídeo: "42 min", "1 h 05"."""
    minutes = max(1, round(seconds / 60))
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60:02d}"


def since(at: float) -> str:
    minutes = max(1, round((time.time() - at) / 60))
    if minutes < 60:
        return f"{minutes} min"
    return f"{round(minutes / 60)} h" if minutes < 48 * 60 else f"{round(minutes / 1440)} dias"


def hour(at: float) -> str:
    when = datetime.fromtimestamp(at)
    text = f"{when:%H:%M}"
    return text if when.date() == date.today() else f"amanhã às {text}"


def day(at: float) -> str:
    return f"{datetime.fromtimestamp(at):%d/%m/%Y}"


def iso_day(value: str) -> str:
    """ "2026-01-31" → "31/01/2026"."""
    try:
        return f"{date.fromisoformat(value):%d/%m/%Y}"
    except ValueError:
        return value


def today() -> str:
    return date.today().isoformat()


def points(value: float) -> str:
    number = f"{round(abs(value), 3):g}".replace(".", ",")
    return f"{'−' if value < 0 else '+'}{number}"  # noqa: RUF001 (o sinal de menos a sério)


def whole(value: float) -> int:
    return math.floor(value + 0.5)


def percent(part: float) -> float:
    """Uma parte (0 a 1) em percentagem, sem arredondar para cima: 99,96 % ainda não é 100 %."""
    return math.floor(part * 1000) / 10


def plural(count: int, one: str, many: str) -> str:
    return "" if count == 0 else f"{count} {one if count == 1 else many}"


def joined(*parts: str) -> str:
    """As partes que existem, separadas por " · "."""
    return " · ".join(part for part in parts if part)


def short_id(text: str) -> str:
    """Um id curto e sempre igual para um caminho: os caminhos nunca vão para dentro da página."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def segment(text: str) -> str:
    """Um texto qualquer dentro de um URL (também escapa aspas e cifrões)."""
    return urllib.parse.quote(text, safe="")
