"""Arranca a app: argumentos, log e servidor."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import uvicorn

from torstack.app import App
from torstack.config import Config
from torstack.web.server import HOST, PORT, create_app


def main() -> None:
    parser = argparse.ArgumentParser(description=f"torstack: página local em http://localhost:{PORT}")
    parser.add_argument("--log", type=Path, help="escreve o log neste ficheiro (pythonw não tem consola)")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    if args.log is not None:
        args.log.parent.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = args.log.open("a", encoding="utf-8", buffering=1)
    app = App(Config.load())
    app.start_workers()
    uvicorn.run(
        create_app(app, args.port),
        host=HOST,
        port=args.port,
        log_config=None,
        access_log=False,
        server_header=False,
        timeout_graceful_shutdown=2,  # os streams das páginas abertas não acabam sozinhos
    )
