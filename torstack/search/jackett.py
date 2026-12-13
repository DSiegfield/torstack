"""O Jackett: as fontes configuradas e uma pesquisa numa delas."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import replace
from http import HTTPStatus
from pathlib import Path

from torstack.config import JACKETT_DIR, Config
from torstack.net import AppError, as_str, fetch, json_object
from torstack.search.models import Category, IndexerFailure, SearchReply, SearchResult
from torstack.search.rating import rate_release

# o Byparr leva ~1 min por desafio da Cloudflare e trata um de cada vez
SEARCH_TIMEOUT = 200


def jackett_api_key(folder: Path = JACKETT_DIR) -> str:
    try:
        data = json.loads((folder / "ServerConfig.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError as error:
        raise AppError(HTTPStatus.SERVICE_UNAVAILABLE, "configuração do Jackett não encontrada") from error
    key = data.get("APIKey") if isinstance(data, dict) else None
    if not isinstance(key, str) or not key:
        raise AppError(HTTPStatus.SERVICE_UNAVAILABLE, "o Jackett não tem API key")
    return key


def indexer_names(folder: Path = JACKETT_DIR) -> list[str]:
    """Ids dos indexers configurados no Jackett (um .json por indexer)."""
    return sorted(path.stem for path in (folder / "Indexers").glob("*.json"))


def search_indexer(config: Config, query: str, category: Category, indexer: str) -> SearchReply:
    """Pesquisa num só indexer: a página pede-os em paralelo e mostra cada um quando chega."""
    if indexer not in indexer_names(config.jackett_dir):
        raise AppError(HTTPStatus.BAD_REQUEST, f"indexer desconhecido: {indexer}")
    params = [("apikey", jackett_api_key(config.jackett_dir)), ("Query", query)]
    if category is not Category.ALL:
        params.append(("Category[]", category.value))
    url = f"{config.jackett_url}/api/v2.0/indexers/{indexer}/results?{urllib.parse.urlencode(params)}"
    try:
        data = json_object(fetch(urllib.request.Request(url), timeout=SEARCH_TIMEOUT))
    except (AppError, urllib.error.HTTPError) as error:
        message = error.message if isinstance(error, AppError) else f"o Jackett deu {error.code}"
        refused = isinstance(error, urllib.error.HTTPError) and error.code in (401, 403)
        failure = IndexerFailure(name=indexer, error=message, indexer_fault=not refused)
        return SearchReply(results=[], failures=[failure])
    raw_results = data.get("Results", [])
    results = [SearchResult.from_json(item) for item in raw_results if isinstance(item, dict)]
    results = [
        replace(result, rating=rate_release(result, config.search)) for result in results if result.link
    ]
    results.sort(key=lambda result: result.seeders, reverse=True)
    failures = [
        IndexerFailure(name=as_str(item.get("Name")), error=as_str(item.get("Error")).split("\n", 1)[0][:200])
        for item in data.get("Indexers", [])
        if isinstance(item, dict) and item.get("Error")
    ]
    return SearchReply(results=results, failures=failures)
