"""Abre vídeos no mpv e pastas no explorador."""

from __future__ import annotations

from http import HTTPStatus
from pathlib import Path

from torstack import platform
from torstack.library.watch import WatchLog
from torstack.names import SUBTITLE_EXTENSIONS
from torstack.net import AppError
from torstack.platform import LaunchError, program
from torstack.videos import VideoTarget, glob_escape

# o mpv corre este script: ao fechar um vídeo escreve onde ficou (vistos e "Continuar a ver")
MPV_SCRIPT = Path(__file__).with_name("torstack-watch.lua")


def launch(argv: list[str]) -> None:
    """Abre um programa gráfico que continua vivo depois de a app parar."""
    try:
        platform.launch(argv)
    except LaunchError as error:
        raise AppError(HTTPStatus.INTERNAL_SERVER_ERROR, str(error)) from error


class Player:
    def __init__(self, languages: tuple[str, ...], watch: WatchLog) -> None:
        self.languages = languages
        self.watch = watch

    def play(self, target: VideoTarget) -> str:
        if program("mpv") is None:
            raise AppError(HTTPStatus.NOT_FOUND, "o mpv não está instalado")
        if not target.complete:
            raise AppError(HTTPStatus.CONFLICT, "o vídeo ainda não acabou de descarregar")
        argv = [program("mpv") or "mpv", "--force-window=immediate", "--save-position-on-quit"]
        if MPV_SCRIPT.is_file():
            self.watch.path.parent.mkdir(parents=True, exist_ok=True)
            argv += [f"--script={MPV_SCRIPT}", f"--script-opts=torstack-log={self.watch.path}"]
        video = target.path.resolve()  # a chave do watch.jsonl é o caminho real
        state = self.watch.states().get(str(video))
        if state and state.position == 0:
            # visto até ao fim (ou marcado à mão): começa do início, não do que o mpv tenha guardado
            argv.append("--no-resume-playback")
        if subtitle := self.preferred_subtitle(target.path):
            argv.append(f"--sub-file={subtitle}")
        launch([*argv, "--", str(video)])
        return target.path.name

    def preferred_subtitle(self, video: Path) -> Path | None:
        """A legenda ao lado do vídeo na ordem das línguas (Filme.pt-pt.srt antes de Filme.en.srt)."""
        found = [
            p
            for p in video.parent.glob(f"{glob_escape(video.stem)}.*")
            if p.suffix.lower() in SUBTITLE_EXTENSIONS
        ]
        order = {language: rank for rank, language in enumerate(self.languages)}

        def rank(path: Path) -> int:
            language = path.name[len(video.stem) + 1 : -len(path.suffix)].lower()
            return order.get(language, len(order))

        return min(found, key=lambda p: (rank(p), p.name)) if found else None

    def show_folder(self, folder: Path) -> None:
        if not folder.is_dir():
            raise AppError(HTTPStatus.NOT_FOUND, "a pasta ainda não existe")
        try:
            platform.open_folder(folder)
        except LaunchError as error:
            raise AppError(HTTPStatus.INTERNAL_SERVER_ERROR, str(error)) from error
