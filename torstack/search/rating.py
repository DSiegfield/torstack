"""A nota de um torrent e os motivos para não o recomendar."""

from __future__ import annotations

import math

from torstack.config import SearchConfig
from torstack.names import GB, MIN_VIDEO, RESOLUTION_ORDER, ReleaseTag, word_pattern
from torstack.search.models import Factor, Rating, SearchResult

MIN_RELEASE_BYTES = 150 * 1024 * 1024
# cópias de disco inteiro: não são um vídeo que se abra ou arrume; e 3D não se vê num ecrã normal
_DISC = word_pattern(r"br-?disk|bdmv|bd(?:25|50|66|100)|complete[ ._-](?:uhd[ ._-])?blu-?ray|dvd-?[59r]")
_STEREO = word_pattern(r"3d|h-?sbs|h-?ou|half-(?:sbs|ou)")


def _rejections(result: SearchResult, prefs: SearchConfig) -> tuple[str, ...]:
    reasons = []
    if ReleaseTag.CAM in result.tags:
        reasons.append("gravado no cinema (CAM)")
    if _DISC.search(result.title):
        reasons.append("disco inteiro, não é um vídeo")
    if _STEREO.search(result.title):
        reasons.append("3D")
    if result.seeders < prefs.min_seeders:
        reasons.append(f"menos de {prefs.min_seeders} seeders")
    if result.size < (least := max(MIN_RELEASE_BYTES, MIN_VIDEO.get(result.resolution, 0))):
        reasons.append(f"pequeno demais (menos de {least // 1024**2} MB)")
    elif result.size > prefs.max_gb * GB:
        reasons.append(f"maior do que {prefs.max_gb:g} GB")
    return tuple(reasons)


def rate_release(result: SearchResult, prefs: SearchConfig) -> Rating:
    """Quanto vale um torrent para ver já: a resolução pedida, as tags preferidas e muitos seeders.

    Com motivos de rejeição não se recomenda, mas os fatores vão na mesma para a página explicar.
    """
    resolution = Factor("resolução desconhecida", 5.0)
    if result.resolution in RESOLUTION_ORDER and prefs.resolution in RESOLUTION_ORDER:
        steps = RESOLUTION_ORDER.index(result.resolution) - RESOLUTION_ORDER.index(prefs.resolution)
        # abaixo perde-se qualidade; acima ficam ficheiros enormes para o mesmo filme
        points = 40.0 - (18.0 * -steps if steps < 0 else 25.0 * steps)
        where = "a pedida" if steps == 0 else "abaixo da pedida" if steps < 0 else "acima da pedida"
        resolution = Factor(f"{result.resolution.value}, {where}", points)
    factors = [resolution]
    factors += [Factor(tag.value, 15.0) for tag in prefs.prefer if tag in result.tags]
    factors += [Factor(tag.value, -25.0) for tag in prefs.avoid if tag in result.tags]
    factors.append(
        Factor(f"{result.seeders} seeders", round(min(30.0, 10.0 * math.log10(result.seeders + 1)), 1))
    )
    return Rating(
        score=round(sum(factor.points for factor in factors), 1),
        factors=tuple(factors),
        rejections=_rejections(result, prefs),
    )
