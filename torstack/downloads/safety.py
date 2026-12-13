"""Segurança dos downloads: triagem da lista de ficheiros, disfarces e antivírus.

Os torrents falsos de filmes trazem atalhos (.lnk), extensões duplas e arquivos com palavra-passe em vez de
vídeo. A lista de ficheiros vê-se antes de descarregar; o conteúdo, depois de acabar e antes de arrumar.
Só biblioteca padrão.
"""

from __future__ import annotations

import enum
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol

from torstack.downloads.qbittorrent import TorrentFile
from torstack.names import JUNK, MIN_VIDEO, VIDEO_EXTENSIONS, Resolution, guess_video, is_video, resolution_of
from torstack.platform import Platform, program, run

MB = 1024**2

# correm código com dois cliques: nunca fazem parte de um filme
EXECUTABLES = frozenset(
    {
        ".appx", ".apk", ".application", ".bat", ".chm", ".cmd", ".com", ".cpl", ".desktop", ".dll", ".exe",
        ".hta", ".jar", ".js", ".jse", ".lnk", ".msc", ".msi", ".msix", ".pif", ".ps1", ".psm1", ".reg",
        ".scf", ".scr", ".sh", ".vbe", ".vbs", ".wsf", ".wsh",
    }
)  # fmt: skip
# escondem o que trazem: suspeitos num filme ou série, normais em música, livros e software
ARCHIVES = frozenset({".7z", ".ace", ".arj", ".cab", ".gz", ".img", ".iso", ".rar", ".tar", ".vhd", ".zip"})
_RAR_PART = re.compile(r"\.r\d\d$")
IMAGES = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"})
TEXTS = frozenset({".srt", ".ass", ".ssa", ".vtt", ".nfo", ".txt"})
IMAGE_MAX = 20 * MB
TEXT_MAX = 5 * MB
# caracteres que invertem o texto: um .exe pode aparecer no ecrã como "Filmeexe.mkv"
_BIDI = re.compile("[\u202a-\u202e\u2066-\u2069]")
SHOWN = 3

# os primeiros bytes de programas, atalhos e arquivos
_MAGIC = (
    (b"MZ", "um programa"),
    (b"L\x00\x00\x00\x01\x14\x02\x00", "um atalho"),
    (b"PK\x03\x04", "um arquivo zip"),
    (b"Rar!\x1a\x07", "um arquivo rar"),
    (b"7z\xbc\xaf\x27\x1c", "um arquivo 7z"),
    (b"MSCF", "um arquivo cab"),
)

SCAN_TIMEOUT = 15 * 60


class SafetyLevel(enum.Enum):
    GREEN = "green"
    YELLOW = "yellow"  # avisa, mas descarrega
    RED = "red"  # fica parado até o utilizador decidir


class ListedFile(Protocol):
    @property
    def index(self) -> int: ...
    @property
    def name(self) -> str: ...
    @property
    def size(self) -> int: ...


@dataclass(frozen=True)
class Verdict:
    level: SafetyLevel = SafetyLevel.GREEN
    reasons: tuple[str, ...] = ()
    # os ficheiros a saltar, e se sobra vídeo depois disso
    bad: tuple[int, ...] = ()
    can_skip: bool = False


def _suffix(name: str) -> str:
    # o Windows ignora pontos e espaços no fim: "x.exe ." abre como x.exe
    return PurePosixPath(PurePosixPath(name).name.rstrip(" .")).suffix.lower()


def is_archive(name: str) -> bool:
    suffix = _suffix(name)
    return suffix in ARCHIVES or _RAR_PART.search(suffix) is not None


def _names(files: list[ListedFile]) -> str:
    shown = ", ".join(_BIDI.sub("", PurePosixPath(item.name).name) for item in files[:SHOWN])
    return shown + (f" e mais {len(files) - SHOWN}" if len(files) > SHOWN else "")


def triage(
    files: Sequence[ListedFile], *, claims_video: bool, videos: frozenset[str], min_video: int = 0
) -> Verdict:
    """Classifica a lista de ficheiros.

    `claims_video`: o nome do torrent diz ser um filme ou uma série; `videos`: as extensões de vídeo;
    `min_video`: abaixo disto, o maior vídeo é pequeno demais para a resolução anunciada.
    """
    programs = [f for f in files if _suffix(f.name) in EXECUTABLES]
    hidden = [f for f in files if _BIDI.search(f.name)]
    archives = [f for f in files if claims_video and is_archive(f.name)]
    bad = {f.index for f in (*programs, *hidden, *archives)}
    good_videos = [f for f in files if _suffix(f.name) in videos and f.index not in bad]
    if bad:
        reasons = []
        if programs:
            reasons.append(f"traz programas ou atalhos: {_names(programs)}")
        if hidden:
            reasons.append(f"esconde a extensão verdadeira: {_names(hidden)}")
        if archives:
            reasons.append(f"diz ser vídeo mas traz arquivos: {_names(archives)}")
        return Verdict(SafetyLevel.RED, tuple(reasons), tuple(sorted(bad)), bool(good_videos))
    warnings = []
    if claims_video and not good_videos:
        warnings.append("diz ser vídeo mas não traz nenhum")
    elif good_videos and max(f.size for f in good_videos) < min_video:
        warnings.append("o vídeo é pequeno demais para a resolução anunciada")
    if large := [f for f in files if _suffix(f.name) in IMAGES and f.size > IMAGE_MAX]:
        warnings.append(f"imagem grande demais: {_names(large)}")
    if large := [f for f in files if _suffix(f.name) in TEXTS and f.size > TEXT_MAX]:
        warnings.append(f"legenda ou texto grande demais: {_names(large)}")
    return Verdict(SafetyLevel.YELLOW if warnings else SafetyLevel.GREEN, tuple(warnings))


_MEDIA = frozenset(
    {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv", ".ts", ".m2ts", ".webm", ".mp3", ".flac", ".m4a", ".sub"}
)
# ERROR_VIRUS_INFECTED e ERROR_VIRUS_DELETED
_VIRUS_ERRORS = (225, 226)


def disguise(path: Path) -> str:
    """O que o ficheiro é na verdade ("um programa"), se a extensão disser outra coisa; senão vazio."""
    if _suffix(path.name) not in IMAGES | TEXTS | _MEDIA:
        return ""
    try:
        with path.open("rb") as handle:
            head = handle.read(8)
    except OSError as error:
        # a proteção em tempo real do Defender não deixa sequer abrir
        return "um vírus, segundo o Defender" if getattr(error, "winerror", 0) in _VIRUS_ERRORS else ""
    return next((what for magic, what in _MAGIC if head.startswith(magic)), "")


class ScanState(enum.Enum):
    CLEAN = "clean"
    THREAT = "threat"
    FAILED = "failed"  # não há antivírus, ou não conseguiu analisar


@dataclass(frozen=True)
class ScanResult:
    state: ScanState
    message: str = ""


_DEFENDER_FOUND = re.compile(r"found (?!no )\w+ threat|LIST OF DETECTED THREATS", re.IGNORECASE)
_DEFENDER_NAME = re.compile(r"^Threat\s*:\s*(\S.*?)\s*$", re.MULTILINE)
_CLAM_NAME = re.compile(r": (\S+) FOUND$", re.MULTILINE)


def _scanner() -> str | None:
    if Platform.current() is Platform.WINDOWS:
        # o Program Files a sério, e não o que a variável de ambiente disser
        defender = Path(r"C:\Program Files\Windows Defender\MpCmdRun.exe")
        return str(defender) if defender.is_file() else None
    return program("clamscan")


def scan(path: Path) -> ScanResult:
    """Passa o antivírus do sistema (Defender no Windows, ClamAV no Linux) por um ficheiro ou pasta."""
    scanner = _scanner()
    if scanner is None:
        return ScanResult(ScanState.FAILED, "não há antivírus")
    windows = Platform.current() is Platform.WINDOWS
    # DisableRemediation: só diz o que encontrou; quem decide o que se apaga é o utilizador
    argv = (
        [scanner, "-Scan", "-ScanType", "3", "-File", str(path), "-DisableRemediation"]
        if windows
        else [scanner, "--recursive", "--infected", "--no-summary", "--", str(path)]
    )
    try:
        done = run(
            argv, low_priority=True, capture_output=True, text=True, errors="replace",
            timeout=SCAN_TIMEOUT, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError) as error:
        return ScanResult(ScanState.FAILED, f"o antivírus falhou: {error}")
    output = f"{done.stdout}\n{done.stderr}"
    if done.returncode == 0:
        return ScanResult(ScanState.CLEAN)
    # o Defender devolve 2 tanto para ameaças como para erros; o clamscan, 1 para ameaças e 2 para erros
    if _DEFENDER_FOUND.search(output) if windows else done.returncode == 1:
        names = (_DEFENDER_NAME if windows else _CLAM_NAME).findall(output)
        return ScanResult(ScanState.THREAT, ", ".join(dict.fromkeys(names)) or "ameaça sem nome")
    return ScanResult(ScanState.FAILED, f"o antivírus não conseguiu analisar (código {done.returncode})")


def check_files(torrent_name: str, files: list[TorrentFile]) -> Verdict:
    guess = guess_video(torrent_name)
    resolution = resolution_of(torrent_name)
    claims = (
        resolution is not Resolution.UNKNOWN
        or guess.is_series
        or guess.year is not None
        or JUNK.search(torrent_name) is not None
        or any(is_video(item.name) for item in files)
    )
    return triage(files, claims_video=claims, videos=VIDEO_EXTENSIONS, min_video=MIN_VIDEO.get(resolution, 0))
