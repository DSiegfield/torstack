"""As séries: procurar, escolher a temporada e descarregar."""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter

from torstack.web.visit import VisitDep

router = APIRouter(prefix="/series")
DONE = HTTPStatus.NO_CONTENT  # a resposta vem pelo stream da página


@router.post("/find", status_code=DONE)
def find(visit: VisitDep) -> None:
    visit.page.series.find(visit.signals.seriesQ, visit.signals.season)


@router.post("/open/{tmdb_id}", status_code=DONE)
def open_series(tmdb_id: int, visit: VisitDep) -> None:
    visit.page.series.open(tmdb_id)


@router.post("/season/{number}", status_code=DONE)
def open_season(number: int, visit: VisitDep) -> None:
    visit.page.series.open_season(number)


@router.post("/options/{episode}", status_code=DONE)
def toggle_options(episode: int, visit: VisitDep) -> None:
    visit.page.series.toggle_options(episode)


@router.post("/{session}/missing", status_code=DONE)
def add_missing(session: int, visit: VisitDep) -> None:
    visit.page.series.add_missing(session)


@router.post("/{session}/retry/{name}", status_code=DONE)
def try_paused(session: int, name: str, visit: VisitDep) -> None:
    visit.page.series.try_paused(session, name)


@router.post("/{session}/episode/{episode}", status_code=DONE)
def search_episode(session: int, episode: int, visit: VisitDep) -> None:
    visit.page.series.search_episode(session, episode)


@router.post("/{session}/{number}/add", status_code=DONE)
def add(session: int, number: int, visit: VisitDep) -> None:
    visit.page.series.add(session, number)
