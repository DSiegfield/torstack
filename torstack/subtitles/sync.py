"""Acertar legendas ao áudio (ffsubsync), uma de cada vez e em segundo plano."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
from http import HTTPStatus
from pathlib import Path

from torstack.names import SUBTITLE_EXTENSIONS
from torstack.net import AppError
from torstack.platform import program, run, tool_bin
from torstack.subtitles.models import SyncJob, SyncState
from torstack.videos import ORIGINAL_SUFFIX, VideoTarget

# o ffsubsync não lê .sub (MicroDVD)
SYNCABLE_EXTENSIONS = frozenset({".srt", ".ass", ".ssa", ".vtt"})
SYNC_TIMEOUT = 15 * 60


def ffsubsync_path() -> str:
    """O serviço não tem ~/.local/bin no PATH; o ffsubsync vem do `uv tool install ffsubsync`."""
    found = program("ffsubsync") or next(
        (str(path) for name in ("ffsubsync", "ffsubsync.exe") if (path := tool_bin() / name).is_file()), ""
    )
    if not found:
        raise AppError(HTTPStatus.NOT_FOUND, "o ffsubsync não está instalado (uv tool install ffsubsync)")
    return str(found)


def sync_summary(output: str) -> str:
    offset = re.search(r"offset seconds:\s*(-?[\d.]+)", output)
    scale = re.search(r"framerate scale factor:\s*([\d.]+)", output)
    parts = []
    if offset:
        parts.append(f"atraso {float(offset.group(1)):+.1f} s")
    if scale and abs(float(scale.group(1)) - 1.0) > 0.0005:
        parts.append(f"velocidade x{float(scale.group(1)):.3f}")
    return ", ".join(parts) or "já estava certa"


def sync_failure(output: str) -> str:
    errors = [
        line.strip() for line in output.splitlines() if re.search(r"error|exception", line, re.IGNORECASE)
    ]
    if errors:
        return f"o ffsubsync falhou: {errors[-1][:200]}"
    return "o ffsubsync não conseguiu ler a legenda (vazia ou num formato estranho?)"


class Syncer:
    def __init__(self) -> None:
        self.jobs: dict[Path, SyncJob] = {}
        self.lock = threading.Lock()
        # o portátil é fraco: um acerto (ou extração) de cada vez
        self.slot = threading.Semaphore(1)

    def start(self, target: VideoTarget, name: str) -> SyncJob:
        """Acerta a legenda ao áudio do vídeo (ffsubsync) em segundo plano; a original fica em .orig."""
        video = target.path
        if not target.complete:
            raise AppError(HTTPStatus.CONFLICT, "o vídeo ainda não acabou de descarregar")
        subtitle = self._beside(video, name)
        program = ffsubsync_path()
        with self.lock:
            current = self.jobs.get(subtitle)
            if current and current.state in (SyncState.QUEUED, SyncState.RUNNING):
                return current
            job = SyncJob(subtitle=name, state=SyncState.QUEUED, message="à espera")
            self.jobs[subtitle] = job
        threading.Thread(target=self.run, args=(program, video, subtitle), daemon=True).start()
        return job

    def _beside(self, video: Path, name: str) -> Path:
        subtitle = video.parent / name
        if (
            Path(name).name != name
            or not name.startswith(video.stem + ".")
            or subtitle.suffix.lower() not in SUBTITLE_EXTENSIONS
            or not subtitle.is_file()
        ):
            raise AppError(HTTPStatus.BAD_REQUEST, "legenda inválida")
        if subtitle.suffix.lower() not in SYNCABLE_EXTENSIONS:
            raise AppError(HTTPStatus.BAD_REQUEST, f"o ffsubsync não acerta legendas {subtitle.suffix}")
        return subtitle

    def set_state(self, subtitle: Path, state: SyncState, message: str) -> None:
        with self.lock:
            self.jobs[subtitle] = SyncJob(subtitle=subtitle.name, state=state, message=message)

    def run(self, program: str, video: Path, subtitle: Path) -> None:
        with self.slot:
            self.set_state(subtitle, SyncState.RUNNING, "a ouvir o áudio")
            original = subtitle.with_name(subtitle.name + ORIGINAL_SUFFIX)
            # volta a acertar sempre a partir da original, nunca de uma já acertada
            source = original if original.exists() else subtitle
            try:
                with tempfile.TemporaryDirectory(prefix="torstack-sync-") as folder:
                    # o ffsubsync escolhe o formato pela extensão (a .orig não tem nenhuma que ele conheça)
                    given = Path(folder) / f"in{subtitle.suffix}"
                    shutil.copyfile(source, given)
                    output = Path(folder) / f"out{subtitle.suffix}"
                    result = run(
                        [program, str(video), "-i", str(given), "-o", str(output)],
                        low_priority=True,
                        timeout=SYNC_TIMEOUT,
                        capture_output=True,
                        text=True,
                        env={**os.environ, "COLUMNS": "300"},
                    )
                    if result.returncode != 0 or not output.exists() or output.stat().st_size == 0:
                        self.set_state(
                            subtitle, SyncState.FAILED, sync_failure(result.stdout + result.stderr)
                        )
                        return
                    if not original.exists():
                        shutil.copy2(subtitle, original)
                    shutil.move(output, subtitle)
            except subprocess.TimeoutExpired:
                self.set_state(subtitle, SyncState.FAILED, "demorou mais de 15 minutos")
                return
            except OSError as error:
                self.set_state(subtitle, SyncState.FAILED, str(error))
                return
            summary = sync_summary(result.stdout + result.stderr)
            print(f"legenda acertada: {subtitle.name} ({summary})", flush=True)
            self.set_state(subtitle, SyncState.DONE, summary)

    def jobs_for(self, target: VideoTarget) -> list[SyncJob]:
        video = target.path
        with self.lock:
            return [
                job
                for path, job in self.jobs.items()
                if path.parent == video.parent and job.subtitle.startswith(video.stem + ".")
            ]

    def job(self, subtitle: Path) -> SyncJob | None:
        with self.lock:
            return self.jobs.get(subtitle)
