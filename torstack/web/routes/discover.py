"""Descobrir: escolher a lista e o que fazer com um título."""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter

from torstack.library.media import Chart
from torstack.names import MediaKind
from torstack.search.models import Category
from torstack.web.visit import VisitDep

router = APIRouter(prefix="/discover")
DONE = HTTPStatus.NO_CONTENT  # a resposta vem pelo stream da página


@router.post("/kind/{kind}", status_code=DONE)
def choose_kind(kind: MediaKind, visit: VisitDep) -> None:
    visit.page.discover.choose(kind=kind)


@router.post("/chart/{chart}", status_code=DONE)
def choose_chart(chart: Chart, visit: VisitDep) -> None:
    visit.page.discover.choose(chart=chart)


@router.post("/more", status_code=DONE)
def load_more(visit: VisitDep) -> None:
    visit.page.discover.load_more()


@router.post("/back", status_code=DONE)
def back(visit: VisitDep) -> None:
    visit.page.discover.load(1)


@router.post("/pick/{tmdb_id}", status_code=DONE)
def open_pick(tmdb_id: int, visit: VisitDep) -> None:
    visit.page.info.open_pick(visit.page.discover.pick(tmdb_id))


@router.post("/pick/{tmdb_id}/similar", status_code=DONE)
def similar(tmdb_id: int, visit: VisitDep) -> None:
    visit.page.discover.load_similar(visit.page.discover.pick(tmdb_id).info)


@router.post("/pick/{tmdb_id}/search", status_code=DONE)
def search_pick(tmdb_id: int, visit: VisitDep) -> None:
    """Uma série abre na vista Séries; um filme vai para a pesquisa."""
    info = visit.page.discover.pick(tmdb_id).info
    if info.kind is MediaKind.SERIES:
        visit.page.series.open(info.tmdb_id)
        return
    query = f"{info.english or info.title} {info.year or ''}".strip()
    visit.page.search.start_from(query, Category.MOVIES)
