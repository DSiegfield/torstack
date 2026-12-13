"""Os botões de cada torrent."""

from __future__ import annotations

from http import HTTPStatus

from fastapi import APIRouter

from torstack.downloads.qbittorrent import TorrentAction
from torstack.downloads.service import SafetyChoice
from torstack.web.visit import VisitDep

router = APIRouter(prefix="/torrents")
DONE = HTTPStatus.NO_CONTENT  # a resposta vem pelo stream da página


@router.post("/done-open/{is_open}", status_code=DONE)
def keep_done_open(is_open: bool, visit: VisitDep) -> None:
    visit.page.downloads.keep_done_open(is_open)


@router.post("/{torrent}/act/{action}", status_code=DONE)
def act(torrent: str, action: TorrentAction, visit: VisitDep) -> None:
    visit.page.downloads.act(torrent, action)


@router.post("/{torrent}/safety/{choice}", status_code=DONE)
def resolve_block(torrent: str, choice: SafetyChoice, visit: VisitDep) -> None:
    visit.page.downloads.resolve_block(torrent, choice)


@router.post("/{torrent}/play", status_code=DONE)
def play(torrent: str, visit: VisitDep) -> None:
    visit.page.play.torrent(torrent)


@router.post("/{torrent}/subtitles", status_code=DONE)
def open_subtitles(torrent: str, visit: VisitDep) -> None:
    visit.page.subtitles.open_torrent(torrent)


@router.post("/{torrent}/open", status_code=DONE)
def open_folder(torrent: str, visit: VisitDep) -> None:
    visit.page.play.open_torrent_folder(torrent)
