"""OpenAI-compatible clients (OpenRouter in development, vLLM on the Spark).

Only `base_url`, `api_key` and `model` change between environments."""
from __future__ import annotations

import httpx

from core.config import settings


class ModelError(RuntimeError):
    pass


def llm_configured() -> bool:
    return bool(settings.llm_model)


def embeddings_configured() -> bool:
    return bool(settings.embedding_model)


_resolved: dict[str, str] = {}


def _model(kind: str, name: str, base_url: str, key: str) -> str:
    """MODEL=auto asks the server which model it serves (vLLM: GET /v1/models), so on
    release day nobody has to know the model name in advance. The first one listed is used."""
    if name != "auto":
        return name
    cache_key = f"{kind}|{base_url}"
    if cache_key not in _resolved:
        try:
            r = httpx.get(f"{base_url.rstrip('/')}/models", headers=_headers(key), timeout=15)
            r.raise_for_status()
            _resolved[cache_key] = r.json()["data"][0]["id"]
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
            raise ModelError(f"could not discover the {kind} model at {base_url}: {exc}") from exc
    return _resolved[cache_key]


def _headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"} if key else {}


def chat(messages: list[dict], json_mode: bool = False, temperature: float = 0.0) -> str:
    body: dict = {"model": _model("llm", settings.llm_model, settings.llm_base_url, settings.llm_api_key), "messages": messages, "temperature": temperature}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    try:
        r = httpx.post(f"{settings.llm_base_url.rstrip('/')}/chat/completions", json=body,
                       headers=_headers(settings.llm_api_key), timeout=settings.llm_timeout_s)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"] or ""
    except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
        raise ModelError(f"LLM call failed: {exc}") from exc


def embed(texts: list[str], batch: int = 32) -> list[list[float]]:
    out: list[list[float]] = []
    for i in range(0, len(texts), batch):
        try:
            r = httpx.post(f"{settings.embedding_base_url.rstrip('/')}/embeddings",
                           json={"model": _model("embedding", settings.embedding_model, settings.embedding_base_url,
                                                  settings.embedding_api_key),
                                 "input": texts[i:i + batch]},
                           headers=_headers(settings.embedding_api_key),
                           timeout=settings.llm_timeout_s)
            r.raise_for_status()
            data = sorted(r.json()["data"], key=lambda d: d["index"])
            out += [d["embedding"] for d in data]
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise ModelError(f"embedding call failed: {exc}") from exc
    return out


def embed_query(query: str) -> list[float]:
    """Embed a search query (documents use embed(); only queries get EMBEDDING_QUERY_PREFIX)."""
    return embed([settings.embedding_query_prefix + query])[0]
