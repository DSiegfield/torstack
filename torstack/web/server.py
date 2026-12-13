"""A aplicação FastAPI: junta as rotas, a guarda e os erros."""

from __future__ import annotations

from http import HTTPStatus
from pathlib import Path

from datastar_py.fastapi import DatastarResponse
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from torstack.app import App
from torstack.net import AppError
from torstack.web.guard import Guard
from torstack.web.page import Pages
from torstack.web.panels.context import toast_event
from torstack.web.routes import dialogs, discover, home, library, search, series, torrents

HOST, PORT = "127.0.0.1", 8099
STATIC = Path(__file__).with_name("static")


def _refuse(request: Request, status: int, message: str) -> Response:
    """Um erro: num botão da página é um aviso; nos outros pedidos (posters), o estado HTTP."""
    if request.method == "POST":
        return DatastarResponse(toast_event(message, bad=True))
    return PlainTextResponse(message, status)


async def _app_error(request: Request, error: Exception) -> Response:
    assert isinstance(error, AppError)
    return _refuse(request, error.status, error.message)


async def _invalid(request: Request, error: Exception) -> Response:
    print(f"pedido inválido: {request.url.path}: {error}", flush=True)
    return _refuse(request, HTTPStatus.BAD_REQUEST, "pedido inválido")


async def _system_error(request: Request, error: Exception) -> Response:
    print(f"erro: {request.url.path}: {error!r}", flush=True)
    return _refuse(request, HTTPStatus.INTERNAL_SERVER_ERROR, str(error))


def create_app(app: App, port: int = PORT) -> FastAPI:
    # sem /docs: carrega de um CDN e não faz falta
    web = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    web.state.app = app
    web.state.pages = Pages(app)
    web.add_middleware(Guard, allowed=frozenset({f"127.0.0.1:{port}", f"localhost:{port}"}))
    web.add_exception_handler(AppError, _app_error)
    web.add_exception_handler(RequestValidationError, _invalid)
    for kind in (OSError, ValueError):
        web.add_exception_handler(kind, _system_error)
    web.mount("/static", StaticFiles(directory=STATIC))
    for module in (home, search, torrents, dialogs, library, series, discover):
        web.include_router(module.router)
    return web
