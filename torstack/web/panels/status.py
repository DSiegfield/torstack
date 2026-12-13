"""As etiquetas dos serviços, no topo."""

from __future__ import annotations

from torstack.health import Pill
from torstack.web.panels.context import Context


class StatusPanel:
    def __init__(self, context: Context) -> None:
        self._app = context.app

    def pills(self) -> list[Pill]:
        return self._app.status.pills()
