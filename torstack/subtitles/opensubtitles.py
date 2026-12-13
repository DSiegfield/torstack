"""O cliente do OpenSubtitles."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from http import HTTPStatus
from typing import Any

from torstack.config import CONFIG_PATH, SubtitlesConfig
from torstack.names import VideoGuess, same_work
from torstack.net import USER_AGENT, AppError, as_digits, as_int, as_str, fetch, json_object
from torstack.subtitles.models import Subtitle

OPENSUBTITLES_API = "https://api.opensubtitles.com/api/v1"


class OpenSubtitles:
    def __init__(self, config: SubtitlesConfig) -> None:
        self._config = config
        self._lock = threading.Lock()
        self._token = ""
        self._base = OPENSUBTITLES_API

    def _request(self, url: str, payload: dict[str, Any] | None = None, auth: bool = False) -> dict[str, Any]:
        if not self._config.configured:
            raise AppError(
                HTTPStatus.PRECONDITION_FAILED, f"falta configurar o OpenSubtitles em {CONFIG_PATH}"
            )
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(url, data=data)
        request.add_header("Api-Key", self._config.api_key)
        request.add_header("User-Agent", USER_AGENT)
        request.add_header("Accept", "application/json")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if auth:
            request.add_header("Authorization", f"Bearer {self._token}")
        try:
            return json_object(fetch(request))
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")[:300]
            if error.code == 406 or ("download" in url and error.code == 429):
                raise AppError(
                    HTTPStatus.TOO_MANY_REQUESTS, "acabaram os downloads de legendas de hoje"
                ) from error
            raise AppError(HTTPStatus.BAD_GATEWAY, f"OpenSubtitles deu {error.code}: {detail}") from error

    def _login(self) -> None:
        reply = self._request(
            f"{OPENSUBTITLES_API}/login",
            {"username": self._config.username, "password": self._config.password},
        )
        self._token = as_str(reply.get("token"))
        base = as_str(reply.get("base_url"))
        self._base = f"https://{base}/api/v1" if base else OPENSUBTITLES_API
        if not self._token:
            raise AppError(HTTPStatus.BAD_GATEWAY, "o OpenSubtitles não devolveu token (user/password?)")

    def _get(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        # a API pede parâmetros ordenados e em minúsculas (senão redireciona)
        return self._request(f"{OPENSUBTITLES_API}/{path}?{urllib.parse.urlencode(sorted(params.items()))}")

    def _movie(self, guess: VideoGuess) -> int | None:
        """O id do filme com este título (o ano do ficheiro pode diferir 1 do da base)."""
        reply = self._get("features", {"query": guess.title.lower(), "type": "movie"})
        found: list[tuple[int, int]] = []
        for item in reply.get("data", []):
            attributes = item.get("attributes") if isinstance(item, dict) else None
            if not isinstance(attributes, dict) or not same_work(
                as_str(attributes.get("title")), guess.title
            ):
                continue
            # o /features devolve números como texto
            feature = as_digits(attributes.get("feature_id"))
            year = as_digits(attributes.get("year"))
            gap = abs(year - guess.year) if guess.year is not None and year else 0
            if feature and gap <= 1:
                found.append((gap, feature))
        found.sort()
        # sem ano, dois filmes com o mesmo nome (remakes) não se distinguem
        if not found or (len(found) > 1 and found[0][0] == found[1][0]):
            return None
        return found[0][1]

    def search(self, guess: VideoGuess, file_hash: str | None) -> list[Subtitle]:
        params: dict[str, str] = {"languages": ",".join(sorted(self._config.languages))}
        if file_hash:
            params["moviehash"] = file_hash
        if guess.season is not None and guess.episode is not None:
            params["season_number"] = str(guess.season)
            params["episode_number"] = str(guess.episode)
            params["type"] = "episode"
        # séries têm muitas vezes o mesmo nome e os ficheiros não trazem o ano: por texto + filtro
        movie = None if guess.is_series else self._movie(guess)
        if movie is not None:
            params["id"] = str(movie)
        else:
            # a pesquisa por texto é difusa ("return", "to"…): o filtro abaixo tira o que não é da obra
            params["query"] = guess.title.lower()
            if not guess.is_series and guess.year is not None:
                params["year"] = str(guess.year)
        reply = self._get("subtitles", params)
        found = [Subtitle.from_json(item) for item in reply.get("data", []) if isinstance(item, dict)]
        # nem o hash salva uma legenda de outra obra (há hashes iguais em ficheiros diferentes)
        return [s for s in found if s is not None and same_work(s.work, guess.title)]

    def download(self, file_id: int) -> tuple[bytes, str, int]:
        if file_id <= 0:
            raise AppError(HTTPStatus.BAD_REQUEST, "file_id inválido")
        with self._lock:
            if not self._config.has_account:
                reply = self._request(f"{self._base}/download", {"file_id": file_id})
            else:
                if not self._token:
                    self._login()
                try:
                    reply = self._request(f"{self._base}/download", {"file_id": file_id}, auth=True)
                except AppError as error:
                    if error.status is not HTTPStatus.BAD_GATEWAY:
                        raise
                    self._login()
                    reply = self._request(f"{self._base}/download", {"file_id": file_id}, auth=True)
        link = as_str(reply.get("link"))
        if not link:
            raise AppError(
                HTTPStatus.BAD_GATEWAY, as_str(reply.get("message")) or "o OpenSubtitles não deu link"
            )
        body = fetch(urllib.request.Request(link, headers={"User-Agent": USER_AGENT}))
        return body, as_str(reply.get("file_name")), as_int(reply.get("remaining"))
