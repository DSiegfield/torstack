"""A biblioteca: filtros, e os botões de cada título e de cada vídeo."""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter

from torstack.web.panels.info import season_name
from torstack.web.panels.library import videos_of
from torstack.web.visit import VisitDep

router = APIRouter(prefix="/library")
DONE = HTTPStatus.NO_CONTENT  # a resposta vem pelo stream da página


@router.post("/open", status_code=DONE)
def open_library(visit: VisitDep) -> None:
    visit.page.library.open()


@router.post("/refresh", status_code=DONE)
def refresh(visit: VisitDep) -> None:
    visit.page.library.refresh()


@router.post("/filter", status_code=DONE)
def change_filter(visit: VisitDep) -> None:
    signals = visit.signals
    visit.page.library.filter(signals.libQ, signals.library_sort, signals.libUnseen, signals.libNoSubs)


@router.post("/title/{title_id}", status_code=DONE)
def open_title(title_id: str, visit: VisitDep) -> None:
    visit.page.info.open_title(title_id)


@router.post("/title/{title_id}/play", status_code=DONE)
def play_title(title_id: str, visit: VisitDep) -> None:
    title = visit.page.library.title(title_id)
    visit.page.play.library(videos_of(title), title.title)


@router.post("/title/{title_id}/subtitles", status_code=DONE)
def title_subtitles(title_id: str, visit: VisitDep) -> None:
    title = visit.page.library.title(title_id)
    visit.page.subtitles.open_library(videos_of(title), title.title)


@router.post("/title/{title_id}/folder", status_code=DONE)
def title_folder(title_id: str, visit: VisitDep) -> None:
    visit.page.play.open_library_folder(visit.page.library.title(title_id).folder)


@router.post("/title/{title_id}/watched/{watched}", status_code=DONE)
def mark_title(title_id: str, watched: bool, visit: VisitDep) -> None:
    library = visit.page.library
    library.mark(videos_of(library.title(title_id)), watched)


@router.post("/title/{title_id}/missing", status_code=DONE)
def missing_episodes(title_id: str, visit: VisitDep) -> None:
    """Abre a série na vista Séries, na última temporada que se tem."""
    library = visit.page.library
    title = library.title(title_id)
    latest = max([1, *library.seasons(title)])
    visit.page.series.find(title.title, latest, from_library=True)


@router.post("/title/{title_id}/season/{season}/subtitles", status_code=DONE)
def season_subtitles(title_id: str, season: int, visit: VisitDep) -> None:
    title = visit.page.library.title(title_id)
    visit.page.subtitles.open_library(videos_of(title, season), f"{title.title} · {season_name(season)}")


@router.post("/title/{title_id}/season/{season}/watched/{watched}", status_code=DONE)
def mark_season(title_id: str, season: int, watched: bool, visit: VisitDep) -> None:
    library = visit.page.library
    library.mark(videos_of(library.title(title_id), season), watched)


@router.post("/video/{video_id}/play", status_code=DONE)
def play_video(video_id: str, visit: VisitDep) -> None:
    title, _season, video = visit.page.library.video(video_id)
    visit.page.play.library([video], title.title)


@router.post("/video/{video_id}/watched/{watched}", status_code=DONE)
def mark_video(video_id: str, watched: bool, visit: VisitDep) -> None:
    _title, _season, video = visit.page.library.video(video_id)
    visit.page.library.mark([video], watched)


@router.post("/video/{video_id}/subtitles", status_code=DONE)
def video_subtitles(video_id: str, visit: VisitDep) -> None:
    """As legendas de um episódio, com os outros da temporada na lista."""
    title, season, video = visit.page.library.video(video_id)
    name = f"{title.title} · {season_name(season)}"
    visit.page.subtitles.open_library(videos_of(title, season), name, video.path)
