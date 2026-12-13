"""Testes: a forma do código. Se falharem, o código está a voltar a ser um ficheiro gigante."""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

PACKAGE = Path(__file__).parents[1] / "torstack"
MAX_LINES = 400
# Cada camada só importa das anteriores (ou de si própria). Um módulo novo entra numa destas linhas.
LAYERS = (
    ("net", "names", "platform"),
    ("config", "videos", "health", "prefs"),
    ("search", "subtitles", "library"),
    ("player", "downloads"),
    ("status",),
    ("app",),
    ("web", "legacy"),
    ("main",),
)
LEVEL = {name: level for level, names in enumerate(LAYERS) for name in names}


def imports_of(path: Path) -> set[str]:
    """Os módulos (ou pastas) do torstack que um ficheiro importa, pelo primeiro nome."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module == "torstack":
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("torstack."):
            found.add(node.module.split(".")[1])
        elif isinstance(node, ast.Import):
            found |= {a.name.split(".")[1] for a in node.names if a.name.startswith("torstack.")}
    return found


class Architecture(unittest.TestCase):
    def test_nobody_imports_upwards(self) -> None:
        for path in sorted(PACKAGE.rglob("*.py")):
            relative = path.relative_to(PACKAGE)
            own = relative.parts[0].removesuffix(".py")
            if own == "__init__":
                continue
            with self.subTest(file=str(relative)):
                self.assertIn(own, LEVEL, "módulo novo: põe-no numa camada em LAYERS")
                upwards = {name for name in imports_of(path) if LEVEL[name] > LEVEL[own]}
                self.assertEqual(upwards, set())
                siblings = {n for n in imports_of(path) if LEVEL[n] == LEVEL[own] and n != own}
                if relative.parts[0] != relative.name:
                    self.assertEqual(siblings, set(), "pastas da mesma camada não dependem umas das outras")

    def test_files_stay_readable(self) -> None:
        for path in sorted(PACKAGE.rglob("*")):
            if path.suffix not in {".py", ".html", ".css", ".js"} or "vendor" in path.parts:
                continue
            with self.subTest(file=str(path.relative_to(PACKAGE))):
                self.assertLessEqual(len(path.read_text(encoding="utf-8").splitlines()), MAX_LINES)


if __name__ == "__main__":
    unittest.main()
