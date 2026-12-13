"""O que cada rota recebe: a página que fez o pedido e os sinais dela."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request

from torstack.web.page import Page, Pages
from torstack.web.signals import Signals


@dataclass(frozen=True)
class Visit:
    page: Page
    signals: Signals


def pages_of(request: Request) -> Pages:
    pages = request.app.state.pages
    assert isinstance(pages, Pages)
    return pages


def _visit(request: Request, signals: Signals) -> Visit:
    return Visit(pages_of(request).get(signals.page), signals)


VisitDep = Annotated[Visit, Depends(_visit)]
