"""O que todos os painéis usam: os serviços, as preferências e a forma de avisar a página."""

from __future__ import annotations

from collections.abc import Callable
from itertools import count

from datastar_py.fastapi import ServerSentEventGenerator as Sse
from datastar_py.sse import DatastarEvent

from torstack.app import App
from torstack.prefs import Prefs
from torstack.web.live import Live, Region
from torstack.web.render import render

_toasts = count(1)


def toast_event(message: str, *, bad: bool = False) -> DatastarEvent:
    # o número é novo em cada aviso: assim a página sabe que é outro e recomeça o tempo
    return Sse.patch_elements(render("status/toast.html", number=next(_toasts), message=message, bad=bad))


class Context:
    def __init__(self, app: App, live: Live) -> None:
        self.app = app
        self.live = live
        self.draw: Callable[[Region], str] = lambda _region: ""

    @property
    def prefs(self) -> Prefs:
        return self.app.prefs.value

    def save(self, prefs: Prefs) -> None:
        self.app.prefs.save(prefs)

    @property
    def tmdb(self) -> bool:
        return self.app.library.tmdb.configured

    def changed(self, *regions: Region) -> None:
        self.live.changed(*regions)

    def toast(self, message: str, *, bad: bool = False) -> None:
        self.live.send(toast_event(message, bad=bad))

    def signals(self, **values: str | int | bool) -> None:
        self.live.signals(values)

    def open_dialog(self, region: Region, signal: str) -> None:
        """Abre um diálogo já com o conteúdo certo: primeiro o HTML, depois o sinal que o mostra."""
        self.live.send(Sse.patch_elements(self.draw(region)))
        self.live.signals({signal: True})
