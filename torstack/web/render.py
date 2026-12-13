"""Os templates: tudo escapado por defeito, e um nome mal escrito é logo um erro."""

from __future__ import annotations

from pathlib import Path

import jinja2

from torstack.library import shelf
from torstack.library.scan import LibraryVideo
from torstack.web import text

TEMPLATES = Path(__file__).with_name("templates")


def _file_name(path: str) -> str:
    return path.rsplit("/", 1)[-1]


def watch_note(video: LibraryVideo) -> str:
    if shelf.started(video):
        where = f"parou aos {text.clock(video.watch.position)}"
        return f"{where} de {text.clock(video.watch.duration)}" if video.watch.duration else where
    return "visto" if shelf.seen(video) else "por ver"


def environment() -> jinja2.Environment:
    env = jinja2.Environment(
        loader=jinja2.FileSystemLoader(TEMPLATES),
        autoescape=True,
        undefined=jinja2.StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    for each in (
        text.size,
        text.ago,
        text.hour,
        text.day,
        text.iso_day,
        text.points,
        text.whole,
        text.percent,
        text.short_id,
        text.segment,
        watch_note,
        shelf.seen,
        shelf.started,
        shelf.progress,
    ):
        env.filters[each.__name__] = each
    env.filters["file_name"] = _file_name
    env.globals["joined"] = text.joined
    env.globals["plural"] = text.plural
    return env


ENV = environment()


def render(template: str, **values: object) -> str:
    return ENV.get_template(template).render(**values)
