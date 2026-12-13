"""O que se viu e onde se parou (watch.jsonl)."""

from __future__ import annotations

import enum
import json
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from torstack.net import as_float, as_str

# visto: chegou ao fim, ou passou desta parte (o genérico final não conta)
WATCHED_SHARE = 0.92


class WatchSource(enum.Enum):
    MPV = "mpv"  # o torstack-watch.lua, quando o vídeo fecha
    MANUAL = "manual"  # "Marcar visto" / "Marcar por ver"
    MOVED = "moved"  # a arrumação mudou o vídeo de sítio: o estado vai com ele


@dataclass(frozen=True)
class WatchEvent:
    """Uma linha do watch.jsonl (só se acrescenta; o estado é a soma das linhas)."""

    source: WatchSource
    path: str
    at: float
    position: float = 0.0
    duration: float = 0.0
    eof: bool = False
    watched: bool = False
    moved_from: str = ""

    @classmethod
    def from_json(cls, item: dict[str, Any]) -> WatchEvent | None:
        try:
            source = WatchSource(as_str(item.get("source")))
        except ValueError:
            return None
        path = as_str(item.get("path"))
        if not path:
            return None
        return cls(
            source=source,
            path=path,
            at=as_float(item.get("at")),
            position=max(0.0, as_float(item.get("position"))),
            duration=max(0.0, as_float(item.get("duration"))),
            eof=item.get("eof") is True,
            watched=item.get("watched") is True,
            moved_from=as_str(item.get("moved_from")),
        )

    def to_json(self) -> dict[str, object]:
        data: dict[str, object] = asdict(self)
        data["source"] = self.source.value
        return data


@dataclass(frozen=True)
class WatchState:
    watched: bool = False
    # onde ficou (0 = do início); um visto que se volta a ver a meio guarda a posição e continua visto
    position: float = 0.0
    duration: float = 0.0
    at: float = 0.0


def fold_watch(events: list[WatchEvent]) -> dict[str, WatchState]:
    """O estado de cada vídeo, pela ordem das linhas."""
    states: dict[str, WatchState] = {}
    for event in events:
        before = states.get(event.path, WatchState())
        match event.source:
            case WatchSource.MOVED:
                if moved := states.pop(event.moved_from, None):
                    states[event.path] = moved
            case WatchSource.MANUAL:
                states[event.path] = WatchState(watched=event.watched, duration=before.duration, at=event.at)
            case WatchSource.MPV:
                duration = event.duration or before.duration
                ended = event.eof or (duration > 0 and event.position >= duration * WATCHED_SHARE)
                states[event.path] = WatchState(
                    watched=before.watched or ended,
                    position=0.0 if ended else event.position,
                    duration=duration,
                    at=event.at,
                )
    return states


class WatchLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()

    def append(self, event: WatchEvent) -> None:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event.to_json(), ensure_ascii=False) + "\n")

    def states(self) -> dict[str, WatchState]:
        try:
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        except FileNotFoundError:
            return {}
        events: list[WatchEvent] = []
        for line in lines:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue  # uma linha cortada (o mpv morreu a meio) não estraga as outras
            if isinstance(item, dict) and (event := WatchEvent.from_json(item)):
                events.append(event)
        return fold_watch(events)
