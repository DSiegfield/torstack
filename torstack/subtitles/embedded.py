"""As faixas de legendas que vêm dentro do vídeo (ffprobe e ffmpeg)."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from http import HTTPStatus
from pathlib import Path
from typing import Any

from torstack.net import AppError, as_int, as_str, json_object
from torstack.platform import program, run
from torstack.subtitles.models import EmbeddedTrack

# faixas de legendas de texto (as de imagem, PGS/VobSub, não passam a .srt)
TEXT_SUBTITLE_CODECS = {
    "subrip": ".srt",
    "srt": ".srt",
    "mov_text": ".srt",
    "text": ".srt",
    "ass": ".ass",
    "ssa": ".ass",
    "webvtt": ".vtt",
}
# ISO 639-2 das faixas → o código curto que o mpv e a app usam no nome do ficheiro
TRACK_LANGUAGES = {
    "eng": "en",
    "por": "pt",
    "pob": "pt-BR",
    "spa": "es",
    "fre": "fr",
    "fra": "fr",
    "ger": "de",
    "deu": "de",
    "ita": "it",
}
EXTRACT_TIMEOUT = 10 * 60


def embedded_tracks(video: Path) -> list[EmbeddedTrack]:
    if program("ffprobe") is None:
        raise AppError(HTTPStatus.NOT_FOUND, "o ffprobe (ffmpeg) não está instalado")
    try:
        result = run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "s",
                "-of",
                "json",
                "-show_entries",
                "stream=index,codec_name:stream_tags=language,title:stream_disposition=forced,hearing_impaired",
                str(video),
            ],
            capture_output=True,
            timeout=60,
            check=True,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise AppError(HTTPStatus.BAD_GATEWAY, "o ffprobe não conseguiu ler o vídeo") from error
    tracks = []
    for stream in json_object(result.stdout).get("streams", []):
        if not isinstance(stream, dict):
            continue
        raw_tags, raw_disposition = stream.get("tags"), stream.get("disposition")
        tags: dict[str, Any] = raw_tags if isinstance(raw_tags, dict) else {}
        disposition: dict[str, Any] = raw_disposition if isinstance(raw_disposition, dict) else {}
        codec = as_str(stream.get("codec_name"))
        tracks.append(
            EmbeddedTrack(
                stream=as_int(stream.get("index")),
                codec=codec,
                language=as_str(tags.get("language")),
                title=as_str(tags.get("title")),
                text=codec in TEXT_SUBTITLE_CODECS,
                forced=disposition.get("forced") == 1,
                hearing_impaired=disposition.get("hearing_impaired") == 1,
            )
        )
    return tracks


def extracted_name(video: Path, track: EmbeddedTrack) -> Path:
    """Filme.en.srt; se já existir (outra faixa na mesma língua), Filme.en.<faixa>.srt."""
    language = TRACK_LANGUAGES.get(track.language.lower(), "")
    if not language and re.fullmatch(r"[a-z]{2}", track.language.lower()):
        language = track.language.lower()
    tag = language or "und"
    if track.forced:
        tag += ".forced"
    extension = TEXT_SUBTITLE_CODECS[track.codec]
    for name in (f"{video.stem}.{tag}{extension}", f"{video.stem}.{tag}.{track.stream}{extension}"):
        if not (video.parent / name).exists():
            return video.parent / name
    raise AppError(HTTPStatus.CONFLICT, "essa faixa já foi extraída")


def extract_track(video: Path, track: EmbeddedTrack, destination: Path) -> None:
    """Tira a faixa do vídeo com o ffmpeg (sem API). Escreve num temporário e só depois muda o nome."""
    if not track.text:
        raise AppError(HTTPStatus.BAD_REQUEST, f"a faixa {track.codec} é imagem, não dá para passar a texto")
    if program("ffmpeg") is None:
        raise AppError(HTTPStatus.NOT_FOUND, "o ffmpeg não está instalado")
    with tempfile.TemporaryDirectory(prefix="torstack-extract-") as folder:
        output = Path(folder) / f"out{destination.suffix}"
        try:
            result = run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    str(video),
                    "-map",
                    f"0:{track.stream}",
                    str(output),
                ],
                low_priority=True,
                capture_output=True,
                text=True,
                timeout=EXTRACT_TIMEOUT,
            )
        except subprocess.TimeoutExpired as error:
            raise AppError(HTTPStatus.GATEWAY_TIMEOUT, "o ffmpeg demorou demasiado") from error
        if result.returncode != 0 or not output.exists() or output.stat().st_size == 0:
            detail = result.stderr.strip().splitlines()[-1:] or ["sem texto"]
            raise AppError(HTTPStatus.BAD_GATEWAY, f"o ffmpeg falhou: {detail[0][:200]}")
        if destination.exists():
            raise AppError(HTTPStatus.CONFLICT, "essa legenda já existe")
        shutil.move(output, destination)
