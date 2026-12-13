"""A página, o stream dela, as vistas e os posters."""

from __future__ import annotations

import enum
import secrets
from http import HTTPStatus

from datastar_py.fastapi import DatastarResponse
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import ValidationError

from torstack.app import App
from torstack.names import MediaKind
from torstack.net import AppError
from torstack.web.panels.library import SORTS
from torstack.web.panels.search import CATEGORIES
from torstack.web.render import render
from torstack.web.signals import Signals, first_signals
from torstack.web.visit import VisitDep, pages_of

router = APIRouter()


class View(enum.Enum):
    """As vistas, pela ordem dos separadores."""

    DOWNLOADS = "downloads"
    LIBRARY = "library"
    SERIES = "series"
    DISCOVER = "discover"

    @property
    def label(self) -> str:
        return LABELS[self]


LABELS = {
    View.DOWNLOADS: "Pesquisa e downloads",
    View.LIBRARY: "Biblioteca",
    View.SERIES: "Séries",
    View.DISCOVER: "Descobrir",
}
# o que fica no endereço depois do #
HASHES = {"biblioteca": View.LIBRARY, "series": View.SERIES, "descobrir": View.DISCOVER}


def _app(request: Request) -> App:
    app = request.app.state.app
    assert isinstance(app, App)
    return app


@router.get("/")
def index(request: Request) -> HTMLResponse:
    app = _app(request)
    nonce = secrets.token_urlsafe(16)
    html = render(
        "base.html",
        nonce=nonce,
        signals=first_signals(secrets.token_hex(16), app.prefs.value),
        views=list(View),
        hashes={name: view.value for name, view in HASHES.items()},
        categories=CATEGORIES,
        sorts=SORTS,
        tmdb=app.library.tmdb.configured,
    )
    policy = (
        f"default-src 'self'; script-src 'self' 'nonce-{nonce}'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; frame-ancestors 'none'"
    )
    return HTMLResponse(html, headers={"Content-Security-Policy": policy, "Cache-Control": "no-store"})


@router.get("/events")
async def events(request: Request, datastar: str = "") -> Response:
    try:
        signals = Signals.model_validate_json(datastar)
    except ValidationError as error:
        raise AppError(HTTPStatus.BAD_REQUEST, "página desconhecida") from error
    page = pages_of(request).get(signals.page)
    return DatastarResponse(page.live.stream(page.draw))


@router.post("/view/{view}", status_code=HTTPStatus.NO_CONTENT)
def show_view(view: View, visit: VisitDep) -> None:
    if view is View.LIBRARY:
        visit.page.library.open()
    elif view is View.DISCOVER:
        visit.page.discover.open()


@router.get("/poster/{kind}/{tmdb_id}/{name}")
def poster(request: Request, kind: MediaKind, tmdb_id: int, name: str) -> Response:
    image = _app(request).library.poster(kind, tmdb_id, f"/{name}")
    media_type = "image/png" if image.startswith(b"\x89PNG") else "image/jpeg"
    return Response(image, media_type=media_type, headers={"Cache-Control": "private, max-age=604800"})
