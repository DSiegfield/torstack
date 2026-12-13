"""Pedidos HTTP de saída, o erro que a página mostra e os leitores de JSON."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from http import HTTPStatus
from typing import Any

USER_AGENT = "torstack v0.1"
TIMEOUT = 60


class AppError(Exception):
    def __init__(self, status: HTTPStatus, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def fetch(
    request: urllib.request.Request,
    opener: urllib.request.OpenerDirector | None = None,
    timeout: float = TIMEOUT,
) -> bytes:
    try:
        if opener is None:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body: bytes = response.read()
        else:
            with opener.open(request, timeout=timeout) as response:
                body = response.read()
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
        host = urllib.parse.urlsplit(request.full_url).netloc
        raise AppError(HTTPStatus.BAD_GATEWAY, f"{host} não está a responder ({error})") from error
    return body


def json_object(raw: bytes) -> dict[str, Any]:
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise AppError(HTTPStatus.BAD_GATEWAY, "resposta inesperada (não é um objeto JSON)")
    return value


def json_list(raw: bytes) -> list[dict[str, Any]]:
    value = json.loads(raw)
    if not isinstance(value, list):
        raise AppError(HTTPStatus.BAD_GATEWAY, "resposta inesperada (não é uma lista JSON)")
    return [item for item in value if isinstance(item, dict)]


def as_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def as_digits(value: object) -> int:
    """Um inteiro que a API pode mandar como número ou como texto."""
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return as_int(value)


def as_float(value: object) -> float:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0.0


def as_str(value: object) -> str:
    return value if isinstance(value, str) else ""
