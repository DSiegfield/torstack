"""O que a página se lembra: pesquisas recentes, filtros e ordens (prefs.json, ao pé do watch.jsonl)."""

from __future__ import annotations

import enum
import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from torstack.library.media import Chart
from torstack.library.shelf import LibrarySort
from torstack.names import MediaKind, Resolution
from torstack.net import as_str
from torstack.search.filters import FILTER_TAGS, Filters
from torstack.search.models import Category

RECENT_MAX = 10


@dataclass(frozen=True)
class Recent:
    query: str
    category: Category


@dataclass(frozen=True)
class Prefs:
    recent: tuple[Recent, ...] = ()
    category: Category = Category.ALL
    filters: Filters = field(default_factory=Filters)
    discover_kind: MediaKind = MediaKind.MOVIE
    discover_chart: Chart = Chart.TRENDING
    library_sort: LibrarySort = LibrarySort.ADDED
    library_unseen: bool = False
    library_no_subtitles: bool = False
    done_open: bool = True

    def remember(self, query: str, category: Category) -> tuple[Recent, ...]:
        """As recentes com esta à frente; a mesma pesquisa não aparece duas vezes."""
        others = [r for r in self.recent if (r.query.casefold(), r.category) != (query.casefold(), category)]
        return (Recent(query, category), *others)[:RECENT_MAX]

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Prefs:
        """Lê o que der para aproveitar; um valor estranho volta ao de origem."""
        default = cls()
        raw = data.get("filters")
        filters: dict[str, Any] = raw if isinstance(raw, dict) else {}
        tags = filters.get("tags")
        recent = data.get("recent")
        return cls(
            recent=tuple(
                Recent(as_str(item.get("query")), named(Category, item.get("category"), Category.ALL))
                for item in (recent if isinstance(recent, list) else [])
                if isinstance(item, dict) and as_str(item.get("query"))
            )[:RECENT_MAX],
            category=named(Category, data.get("category"), default.category),
            filters=Filters(
                resolution=named(Resolution, filters.get("resolution"), Resolution.UNKNOWN),
                tags=frozenset(t for t in FILTER_TAGS if isinstance(tags, list) and t.name in tags),
                hide_cam=_flag(filters.get("hide_cam"), True),
                show_dead=_flag(filters.get("show_dead"), False),
            ),
            discover_kind=named(MediaKind, data.get("discover_kind"), default.discover_kind),
            discover_chart=named(Chart, data.get("discover_chart"), default.discover_chart),
            library_sort=named(LibrarySort, data.get("library_sort"), default.library_sort),
            library_unseen=_flag(data.get("library_unseen"), False),
            library_no_subtitles=_flag(data.get("library_no_subtitles"), False),
            done_open=_flag(data.get("done_open"), True),
        )

    def to_json(self) -> dict[str, object]:
        return {
            "recent": [{"query": r.query, "category": r.category.name} for r in self.recent],
            "category": self.category.name,
            "filters": {
                "resolution": self.filters.resolution.name,
                "tags": sorted(tag.name for tag in self.filters.tags),
                "hide_cam": self.filters.hide_cam,
                "show_dead": self.filters.show_dead,
            },
            "discover_kind": self.discover_kind.name,
            "discover_chart": self.discover_chart.name,
            "library_sort": self.library_sort.name,
            "library_unseen": self.library_unseen,
            "library_no_subtitles": self.library_no_subtitles,
            "done_open": self.done_open,
        }


def named[E: enum.Enum](kind: type[E], name: object, default: E) -> E:
    """O membro com esse nome, ou `default`."""
    return next((member for member in kind if member.name == name), default)


def _flag(value: object, default: bool) -> bool:
    return value if isinstance(value, bool) else default


class PrefsStore:
    """As preferências em memória e no disco. Se o ficheiro falhar, a página só não se lembra."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self.value = self._read()

    def _read(self) -> Prefs:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return Prefs()
        return Prefs.from_json(data) if isinstance(data, dict) else Prefs()

    def save(self, value: Prefs) -> None:
        with self._lock:
            self.value = value
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self._path.with_suffix(".tmp")
                text = json.dumps(value.to_json(), ensure_ascii=False, indent=1)
                temporary.write_text(text, encoding="utf-8", newline="\n")
                temporary.replace(self._path)
            except OSError as error:
                print(f"preferências: {error}", flush=True)
