"""O diálogo das legendas e o de escolher o que ver."""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter

from torstack.web.visit import VisitDep

router = APIRouter()
DONE = HTTPStatus.NO_CONTENT  # a resposta vem pelo stream da página


@router.post("/play/{number}", status_code=DONE)
def play(number: int, visit: VisitDep) -> None:
    visit.page.play.choose(number)


@router.post("/subtitles/select", status_code=DONE)
def select(visit: VisitDep) -> None:
    if visit.signals.subsVideo.isdigit():
        visit.page.subtitles.select(int(visit.signals.subsVideo))


@router.post("/subtitles/search", status_code=DONE)
def search(visit: VisitDep) -> None:
    visit.page.subtitles.search()


@router.post("/subtitles/use/{number}", status_code=DONE)
def use(number: int, visit: VisitDep) -> None:
    visit.page.subtitles.use(number)


@router.post("/subtitles/extract/{stream}", status_code=DONE)
def extract(stream: int, visit: VisitDep) -> None:
    visit.page.subtitles.extract(stream)


@router.post("/subtitles/sync/{number}", status_code=DONE)
def sync(number: int, visit: VisitDep) -> None:
    visit.page.subtitles.sync(number)


@router.post("/subtitles/closed", status_code=DONE)
def closed(visit: VisitDep) -> None:
    if visit.page.subtitles.from_library:
        visit.page.library.refresh()
