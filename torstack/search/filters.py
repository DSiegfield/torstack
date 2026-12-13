"""Os filtros da pesquisa e porque é que cada um esconde um resultado."""

from __future__ import annotations

from dataclasses import dataclass

from torstack.names import ReleaseTag, Resolution
from torstack.search.models import SearchResult

# as etiquetas que se podem exigir (a CAM tem o seu próprio filtro, ao contrário)
FILTER_TAGS = (
    ReleaseTag.X265,
    ReleaseTag.AV1,
    ReleaseTag.HDR,
    ReleaseTag.DOLBY_VISION,
    ReleaseTag.REMUX,
)


@dataclass(frozen=True)
class Filters:
    resolution: Resolution = Resolution.UNKNOWN  # UNKNOWN = todas
    tags: frozenset[ReleaseTag] = frozenset()
    hide_cam: bool = True
    show_dead: bool = False

    def reasons(self, result: SearchResult) -> list[str]:
        """Porque é que um resultado fica escondido (vazio = está à vista)."""
        why = []
        if not self.show_dead and result.seeders == 0:
            why.append("0 seeders")
        if self.resolution is not Resolution.UNKNOWN and result.resolution is not self.resolution:
            why.append(f"não é {self.resolution.value}")
        if self.hide_cam and ReleaseTag.CAM in result.tags:
            why.append("CAM")
        why += [f"sem {tag.value}" for tag in FILTER_TAGS if tag in self.tags and tag not in result.tags]
        return why

    def shows(self, result: SearchResult) -> bool:
        return not self.reasons(result)

    def toggle(self, tag: ReleaseTag) -> frozenset[ReleaseTag]:
        return self.tags ^ {tag}
