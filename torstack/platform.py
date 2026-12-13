"""O que muda entre o Linux (systemd, notify-send, xdg-open, nice) e o Windows.

Só biblioteca padrão. A app chama estas funções e nunca o sistema diretamente.
"""

from __future__ import annotations

import enum
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

# o PowerShell 5.1 tem um AppUserModelID registado: os toasts aparecem como "Windows PowerShell"
_TOAST_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
# o título e o texto vão por variáveis de ambiente: nada do torrent entra no código do script
_TOAST_SCRIPT = (
    "$ErrorActionPreference='Stop';"
    "[Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]"
    " > $null;"
    "$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
    "[Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
    "$t=$x.GetElementsByTagName('text');"
    "[void]$t.Item(0).AppendChild($x.CreateTextNode($env:TORSTACK_TITLE));"
    "[void]$t.Item(1).AppendChild($x.CreateTextNode($env:TORSTACK_BODY));"
    "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:TORSTACK_APP)"
    ".Show([Windows.UI.Notifications.ToastNotification]::new($x))"
)


class Platform(enum.Enum):
    LINUX = "linux"
    WINDOWS = "windows"

    @classmethod
    def current(cls) -> Platform:
        return cls.WINDOWS if sys.platform == "win32" else cls.LINUX


class LaunchError(Exception):
    """Não deu para abrir o programa (a mensagem diz porquê)."""


def _flags(*names: str) -> int:
    """Soma das constantes de criação de processo do Windows (0 noutros sistemas)."""
    return sum(int(getattr(subprocess, name, 0)) for name in names)


def program(name: str) -> str | None:
    """O executável no PATH. No Windows prefere o .exe (o mpv.com é só o embrulho da consola)."""
    if Platform.current() is Platform.WINDOWS:
        return shutil.which(f"{name}.exe") or shutil.which(name)
    return shutil.which(name)


def tool_bin() -> Path:
    """Onde o `uv tool install` deixa os programas (o serviço não tem esta pasta no PATH)."""
    custom = os.environ.get("UV_TOOL_BIN_DIR")
    return Path(custom) if custom else Path.home() / ".local/bin"


def run(argv: list[str], *, low_priority: bool = False, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
    """subprocess.run sem janela de consola no Windows; `low_priority` = nice 10 / abaixo do normal."""
    if Platform.current() is Platform.WINDOWS:
        names = ["CREATE_NO_WINDOW"] + (["BELOW_NORMAL_PRIORITY_CLASS"] if low_priority else [])
        return subprocess.run(argv, creationflags=_flags(*names), **kwargs)
    if low_priority and shutil.which("nice"):
        argv = ["nice", "-n", "10", *argv]
    return subprocess.run(argv, **kwargs)


def launch(argv: list[str]) -> None:
    """Abre um programa gráfico que continua vivo depois de a app parar."""
    try:
        if Platform.current() is Platform.WINDOWS:
            subprocess.Popen(
                argv,
                creationflags=_flags("DETACHED_PROCESS", "CREATE_NEW_PROCESS_GROUP"),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
            return
        # fora do cgroup do serviço systemd: só morre quando o fecham
        subprocess.run(
            ["systemd-run", "--user", "--collect", "--quiet", "--", *argv],
            timeout=10,
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise LaunchError(f"não consegui abrir {Path(argv[0]).name}: {error}") from error


def open_folder(folder: Path) -> None:
    if Platform.current() is Platform.WINDOWS:
        try:
            os.startfile(folder)  # type: ignore[attr-defined,unused-ignore]
        except OSError as error:
            raise LaunchError(f"não consegui abrir a pasta: {error}") from error
        return
    launch(["xdg-open", str(folder)])


def notify(title: str, body: str) -> None:
    """Notificação do sistema; se falhar, fica só no log."""
    try:
        if Platform.current() is Platform.WINDOWS:
            env = {
                **os.environ,
                "TORSTACK_TITLE": title,
                "TORSTACK_BODY": body,
                "TORSTACK_APP": _TOAST_APP_ID,
            }
            run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _TOAST_SCRIPT],
                env=env,
                timeout=20,
                check=False,
                capture_output=True,
            )
            return
        subprocess.run(
            ["notify-send", "-a", "Torstack", "-i", "folder-download", title, body],
            timeout=10,
            check=False,
            capture_output=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        print(f"notificação falhou: {error}", flush=True)
