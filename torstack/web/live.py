"""O que liga o servidor às páginas abertas: cada ligação ouve as regiões que mudaram."""

from __future__ import annotations

import asyncio
import enum
import threading
from collections.abc import AsyncIterator, Callable, Mapping

from datastar_py.fastapi import ServerSentEventGenerator as Sse
from datastar_py.sse import DatastarEvent
from starlette.concurrency import run_in_threadpool

# junta as mudanças que chegam quase ao mesmo tempo (várias fontes, várias capas)
SETTLE = 0.05


class Region(enum.Enum):
    """Um bocado da página que o servidor volta a desenhar sozinho; o valor é a pasta/ficheiro do template."""

    PILLS = "status/pills.html"
    DOWNLOADS = "downloads/panel.html"
    SEARCH = "search/panel.html"
    SERIES = "series/panel.html"
    LIBRARY = "library/panel.html"
    DISCOVER = "discover/panel.html"
    INFO = "dialogs/info.html"
    SUBTITLES = "dialogs/subtitles.html"
    PLAY = "dialogs/play.html"


# os que mudam sem ninguém avisar (o qBittorrent e os outros serviços)
REFRESH = {Region.PILLS: 10.0, Region.DOWNLOADS: 2.0}

type Draw = Callable[[Region], str]


class _Connection:
    """Um stream aberto. Os serviços correm em threads: só se lhe toca pelo loop."""

    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.out: asyncio.Queue[DatastarEvent] = asyncio.Queue()
        self.changed = {region: asyncio.Event() for region in Region}

    def notify(self, region: Region) -> None:
        self.loop.call_soon_threadsafe(self.changed[region].set)

    def send(self, event: DatastarEvent) -> None:
        self.loop.call_soon_threadsafe(self.out.put_nowait, event)


class Live:
    def __init__(self) -> None:
        self._connections: set[_Connection] = set()
        self._lock = threading.Lock()

    def _all(self) -> list[_Connection]:
        with self._lock:
            return list(self._connections)

    def changed(self, *regions: Region) -> None:
        for connection in self._all():
            for region in regions:
                connection.notify(region)

    def send(self, event: DatastarEvent) -> None:
        for connection in self._all():
            connection.send(event)

    def signals(self, values: Mapping[str, str | int | bool]) -> None:
        self.send(Sse.patch_signals(dict(values)))

    async def stream(self, draw: Draw) -> AsyncIterator[DatastarEvent]:
        """Os eventos de uma ligação. Cada região tem a sua tarefa: um serviço lento não atrasa as outras."""
        connection = _Connection()
        with self._lock:
            self._connections.add(connection)
        tasks = [asyncio.create_task(self._watch(connection, region, draw)) for region in Region]
        try:
            while True:
                yield await connection.out.get()
        finally:
            with self._lock:
                self._connections.discard(connection)
            for task in tasks:
                task.cancel()

    @staticmethod
    async def _watch(connection: _Connection, region: Region, draw: Draw) -> None:
        changed, last = connection.changed[region], ""
        while True:
            changed.clear()
            try:
                html = await run_in_threadpool(draw, region)
            except Exception as error:  # um template ou serviço com erro não pode calar o resto da página
                print(f"página: {region.name}: {error!r}", flush=True)
                html = last
            if html != last:
                last = html
                connection.out.put_nowait(Sse.patch_elements(html))
            try:
                await asyncio.wait_for(changed.wait(), REFRESH.get(region))
            except TimeoutError:
                continue
            await asyncio.sleep(SETTLE)
