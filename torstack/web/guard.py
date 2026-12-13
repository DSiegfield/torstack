"""Quem pode falar com a app: só esta página, neste computador."""

from __future__ import annotations

import urllib.parse
from http import HTTPStatus

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

BODY_MAX = 16384


def refusal(method: str, headers: Headers, allowed: frozenset[str]) -> tuple[HTTPStatus, str] | None:
    """Porque é que um pedido é recusado (None = pode passar)."""
    # contra DNS rebinding
    if headers.get("host") not in allowed:
        return HTTPStatus.FORBIDDEN, "host não permitido"
    if method in ("GET", "HEAD"):
        return None
    # contra pedidos de outros sites: o cabeçalho do Datastar obriga a um preflight, que nunca se aceita
    origin = headers.get("origin")
    if origin is not None and urllib.parse.urlsplit(origin).netloc not in allowed:
        return HTTPStatus.FORBIDDEN, "origem não permitida"
    if headers.get("datastar-request") != "true":
        return HTTPStatus.FORBIDDEN, "este pedido não veio da página"
    length = headers.get("content-length", "")
    if not length.isdigit():
        return HTTPStatus.LENGTH_REQUIRED, "falta o tamanho do pedido"
    if int(length) > BODY_MAX:
        return HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "pedido grande demais"
    return None


class Guard:
    """ASGI simples: o BaseHTTPMiddleware do Starlette atrapalha os streams que não acabam."""

    def __init__(self, app: ASGIApp, allowed: frozenset[str]) -> None:
        self._app = app
        self._allowed = allowed

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("Cache-Control", "no-cache")
                headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
            await send(message)

        refused = refusal(scope["method"], Headers(scope=scope), self._allowed)
        if refused:
            status, why = refused
            await PlainTextResponse(why, status)(scope, receive, with_headers)
            return
        await self._app(scope, receive, with_headers)
