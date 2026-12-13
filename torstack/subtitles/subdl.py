"""O cliente do SubDL, a segunda fonte de legendas."""

from __future__ import annotations

import io
import re
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from http import HTTPStatus
from pathlib import PurePosixPath
from typing import Any

from torstack.config import SubtitlesConfig
from torstack.names import SUBTITLE_EXTENSIONS, VideoGuess
from torstack.net import USER_AGENT, AppError, as_str, fetch, json_object
from torstack.subtitles.models import SUBDL_LINK, Subtitle

SUBDL_API = "https://api.subdl.com/api/v1/subtitles"
SUBDL_DOWNLOADS = "https://dl.subdl.com"
# as nossas línguas → códigos do SubDL (e de volta, para o nome do ficheiro)
SUBDL_LANGUAGES = {
    "pt-pt": "PT",
    "pt-br": "BR_PT",
    "en": "EN",
    "es": "ES",
    "fr": "FR",
    "de": "DE",
    "it": "IT",
}
# o zip vem de fora: nada de legendas com mais do que isto descomprimido
SUBTITLE_MAX_BYTES = 5 * 1024 * 1024


class SubDL:
    """Segunda fonte de legendas (subdl.com). A pesquisa pede chave; o zip descarrega-se sem ela."""

    def __init__(self, config: SubtitlesConfig) -> None:
        self._config = config

    @property
    def configured(self) -> bool:
        return bool(self._config.subdl_key)

    def search(self, guess: VideoGuess) -> list[Subtitle]:
        if not self.configured:
            return []
        codes = [SUBDL_LANGUAGES[lang] for lang in self._config.languages if lang in SUBDL_LANGUAGES]
        params: dict[str, str] = {
            "api_key": self._config.subdl_key,
            "film_name": guess.title,
            "languages": ",".join(codes) or "EN",
            "subs_per_page": "30",
            "releases": "1",
        }
        if guess.season is not None and guess.episode is not None:
            params |= {
                "type": "tv",
                "season_number": str(guess.season),
                "episode_number": str(guess.episode),
            }
        else:
            params["type"] = "movie"
            if guess.year is not None:
                params["year"] = str(guess.year)
        request = urllib.request.Request(
            f"{SUBDL_API}?{urllib.parse.urlencode(params)}", headers={"User-Agent": USER_AGENT}
        )
        try:
            reply = json_object(fetch(request))
        except urllib.error.HTTPError as error:
            reply = _subdl_error(error)
        if reply.get("status") is False:
            reason = as_str(reply.get("error"))
            if reason in ("daily_limit", "api_download_limit_exceeded", "rate_limit"):
                raise AppError(HTTPStatus.TOO_MANY_REQUESTS, "SubDL: acabaram as pesquisas de hoje")
            if reason == "not_authorized":
                raise AppError(HTTPStatus.PRECONDITION_FAILED, "SubDL: a chave não foi aceite")
            raise AppError(HTTPStatus.BAD_GATEWAY, f"SubDL: {reason or 'recusou a pesquisa'}")
        found = [Subtitle.from_subdl(item) for item in reply.get("subtitles", []) if isinstance(item, dict)]
        return [subtitle for subtitle in found if subtitle is not None]

    def download(self, link: str, guess: VideoGuess) -> tuple[bytes, str]:
        if not SUBDL_LINK.fullmatch(link):
            raise AppError(HTTPStatus.BAD_REQUEST, "link do SubDL inválido")
        request = urllib.request.Request(f"{SUBDL_DOWNLOADS}{link}", headers={"User-Agent": USER_AGENT})
        try:
            archive = fetch(request)
        except urllib.error.HTTPError as error:
            raise AppError(HTTPStatus.BAD_GATEWAY, f"SubDL deu {error.code} no download") from error
        return pick_from_zip(archive, guess)


def _subdl_error(error: urllib.error.HTTPError) -> dict[str, Any]:
    """O SubDL responde com JSON também nos erros ({"status": false, "error": ...})."""
    try:
        return json_object(error.read())
    except (ValueError, AppError):
        raise AppError(HTTPStatus.BAD_GATEWAY, f"SubDL deu {error.code}") from error


def pick_from_zip(archive: bytes, guess: VideoGuess) -> tuple[bytes, str]:
    """A legenda certa de um zip do SubDL: o episódio pedido num pack, senão a maior."""
    try:
        bundle = zipfile.ZipFile(io.BytesIO(archive))
    except zipfile.BadZipFile as error:
        raise AppError(HTTPStatus.BAD_GATEWAY, "o SubDL não devolveu um zip") from error
    with bundle:
        members = [
            info
            for info in bundle.infolist()
            if not info.is_dir()
            and PurePosixPath(info.filename).suffix.lower() in SUBTITLE_EXTENSIONS
            and info.file_size <= SUBTITLE_MAX_BYTES
        ]
        if guess.season is not None and guess.episode is not None:
            episode = re.compile(
                rf"(?<!\d)(s0*{guess.season}\W?e0*{guess.episode}|0*{guess.season}x0*{guess.episode})(?!\d)",
                re.IGNORECASE,
            )
            matching = [info for info in members if episode.search(PurePosixPath(info.filename).name)]
            members = matching or (members if len(members) == 1 else [])
        if not members:
            raise AppError(HTTPStatus.NOT_FOUND, "o zip do SubDL não tem a legenda deste vídeo")
        chosen = max(members, key=lambda info: info.file_size)
        body = bundle.read(chosen)
    if len(body) > SUBTITLE_MAX_BYTES:
        raise AppError(HTTPStatus.BAD_GATEWAY, "legenda grande demais")
    return body, PurePosixPath(chosen.filename).name
