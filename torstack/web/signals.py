"""Os sinais que a página manda em cada pedido. Vêm de fora: lê-se o que serve e o resto é o de origem."""

from __future__ import annotations

from pydantic import BaseModel, Field

from torstack.library.shelf import LibrarySort
from torstack.names import Resolution
from torstack.prefs import Prefs, named
from torstack.search.filters import FILTER_TAGS, Filters
from torstack.search.models import Category

TEXT_MAX = 300


class Signals(BaseModel):
    """Os nomes são os da página (camelCase, como no Datastar)."""

    page: str = Field(pattern=r"^[0-9a-f]{32}$")
    q: str = Field("", max_length=TEXT_MAX)
    cat: str = ""
    res: str = ""
    tags: dict[str, bool] = {}
    hideCam: bool = True
    showDead: bool = False
    libQ: str = Field("", max_length=TEXT_MAX)
    libSort: str = ""
    libUnseen: bool = False
    libNoSubs: bool = False
    seriesQ: str = Field("", max_length=TEXT_MAX)
    seriesSeason: int | str = 1  # o campo vazio manda ""
    subsVideo: str = ""

    @property
    def category(self) -> Category:
        return named(Category, self.cat, Category.ALL)

    @property
    def filters(self) -> Filters:
        return Filters(
            resolution=named(Resolution, self.res, Resolution.UNKNOWN),
            tags=frozenset(tag for tag in FILTER_TAGS if self.tags.get(tag.name)),
            hide_cam=self.hideCam,
            show_dead=self.showDead,
        )

    @property
    def library_sort(self) -> LibrarySort:
        return named(LibrarySort, self.libSort, LibrarySort.ADDED)

    @property
    def season(self) -> int:
        return max(1, self.seriesSeason) if isinstance(self.seriesSeason, int) else 1


def first_signals(page: str, prefs: Prefs) -> dict[str, object]:
    """Os sinais com que a página abre; os que começam por _ ficam só no browser."""
    return {
        "page": page,
        "q": "",
        "cat": prefs.category.name,
        "res": prefs.filters.resolution.name,
        "tags": {tag.name: tag in prefs.filters.tags for tag in FILTER_TAGS},
        "hideCam": prefs.filters.hide_cam,
        "showDead": prefs.filters.show_dead,
        "libQ": "",
        "libSort": prefs.library_sort.name,
        "libUnseen": prefs.library_unseen,
        "libNoSubs": prefs.library_no_subtitles,
        "seriesQ": "",
        "seriesSeason": 1,
        "subsVideo": "0",
        "dlgInfo": False,
        "dlgSubs": False,
        "dlgPlay": False,
        "_offline": False,
        "_seriesSeen": False,
    }
