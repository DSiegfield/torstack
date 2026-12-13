"""Os botões da pesquisa, e os filtros (que também valem nas séries)."""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter

from torstack.search.session import SortKey
from torstack.web.visit import VisitDep

router = APIRouter()
DONE = HTTPStatus.NO_CONTENT  # a resposta vem pelo stream da página


@router.post("/filters", status_code=DONE)
def change_filters(visit: VisitDep) -> None:
    visit.page.search.filter(visit.signals.filters)


@router.post("/search", status_code=DONE)
def start(visit: VisitDep) -> None:
    visit.page.search.start(visit.signals.q, visit.signals.category)


@router.post("/search/category", status_code=DONE)
def choose_category(visit: VisitDep) -> None:
    visit.page.search.choose_category(visit.signals.category)


@router.post("/search/recent/clear", status_code=DONE)
def clear_recent(visit: VisitDep) -> None:
    visit.page.search.clear_recent()


@router.post("/search/recent/{number}", status_code=DONE)
def start_recent(number: int, visit: VisitDep) -> None:
    visit.page.search.start_recent(number)


@router.post("/search/retry/{name}", status_code=DONE)
def retry(name: str, visit: VisitDep) -> None:
    visit.page.search.retry(name)


@router.post("/search/sort/{key}", status_code=DONE)
def sort(key: SortKey, visit: VisitDep) -> None:
    visit.page.search.sort_by(key)


@router.post("/search/{session}/{number}/add", status_code=DONE)
def add(session: int, number: int, visit: VisitDep) -> None:
    visit.page.search.add(session, number)


@router.post("/search/{session}/{number}/info", status_code=DONE)
def info(session: int, number: int, visit: VisitDep) -> None:
    visit.page.info.open_release(visit.page.search.found(session, number).result.title)
