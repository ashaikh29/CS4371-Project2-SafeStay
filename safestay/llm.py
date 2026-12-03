"""Calls to the chat LLMs: one HTTPS request per call, written by hand (no SDK, no framework).

Main model: openai/gpt-oss-120b on Groq (Tasks 2, 3, 5 and 8). OpenRouter is the backup if
Groq is down; select it with SAFESTAY_LLM_PROVIDER=openrouter and say so in the report.

Each call sends a system message (the rules) and a user message (the question and data),
with temperature 0, and reads the reply from the JSON response. Every response is cached in
cache/llm/<provider>/ with its retrieval time, so repeating an identical request costs nothing.
"""
from __future__ import annotations

import hashlib
import json
import os

from safestay import config
from safestay.http_cache import post_json

PROVIDERS = {
    "groq": {
        "url": "https://api.groq.com/openai/v1/chat/completions",
        "key_env": "GROQ_API_KEY",
        "model": "openai/gpt-oss-120b",
    },
    "openrouter": {  # backup only
        "url": "https://openrouter.ai/api/v1/chat/completions",
        "key_env": "OPENROUTER_API_KEY",
        "model": "openai/gpt-oss-120b:free",
    },
}


def default_provider() -> str:
    return os.environ.get("SAFESTAY_LLM_PROVIDER", "").strip().lower() or "groq"


def chat(system: str, user: str, *, provider: str | None = None, model: str | None = None,
         temperature: float = 0.0, max_tokens: int = 8192,
         reasoning_effort: str | None = "low", refresh: bool = False,
         cache_only: bool = False, json_object: bool = False) -> dict:
    """Send one chat request and return a dict with the reply text and where it came from.

    gpt-oss is a reasoning model: it "thinks" before answering, and those hidden tokens
    count towards max_tokens. reasoning_effort="low" keeps that short so the answer is not
    cut off; use "medium" or "high" for harder tasks.

    Returns {"text", "finish_reason", "provider", "model", "retrieved_at", "from_cache",
    "usage"}. text is "" if the model produced no answer (check finish_reason).
    """
    provider = provider or default_provider()
    if provider not in PROVIDERS:
        raise ValueError(f"Unknown LLM provider {provider!r}; choose from {list(PROVIDERS)}")
    spec = PROVIDERS[provider]
    key = os.environ.get(spec["key_env"])
    body = {
        "model": model or spec["model"],
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if reasoning_effort and "gpt-oss" in body["model"]:
        body["reasoning_effort"] = reasoning_effort
    if json_object:
        body["response_format"] = {"type": "json_object"}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:20]
    cache_file = config.CACHE_DIR / "llm" / provider / f"{digest}.json"

    if not (cache_file.is_file() and not refresh):
        if cache_only:
            raise RuntimeError("No cached reply for this request.")
        if not key:
            raise RuntimeError(f"{spec['key_env']} is not set. Add it to .env (see .env.example).")
    record = post_json(spec["url"], cache_file, body,
                       headers={"Authorization": f"Bearer {key}"}, refresh=refresh)
    data = record["data"]
    try:
        choice = data["choices"][0]
        text = choice["message"].get("content") or ""
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"Unexpected LLM response: {json.dumps(data)[:300]}") from exc
    return {
        "text": text.strip(),
        "finish_reason": choice.get("finish_reason"),
        "provider": provider,
        "model": data.get("model", body["model"]),
        "retrieved_at": record["retrieved_at"],
        "from_cache": record["from_cache"],
        "usage": data.get("usage", {}),
    }
