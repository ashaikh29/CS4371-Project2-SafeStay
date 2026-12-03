"""Cached, throttled HTTP GET/POST for every API the project calls.

Ground rules this implements:
  * every response is saved to disk together with the time it was received;
  * a saved response is reused instead of calling the service again;
  * at least one second passes between two calls to the same host.
get_json() serves Socrata, hotels and Overpass; post_json() serves the LLM chat endpoints.
"""
from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from urllib.parse import urlparse

import requests

MIN_SECONDS_BETWEEN_CALLS = 1.0
USER_AGENT = "SafeStay-CS4371-student-project/1.0"

_last_call: dict[str, float] = {}
_throttle_lock = Lock()


class PermanentHTTPError(RuntimeError):
    """A 4xx response (other than 429) that retrying cannot fix."""


def cache_key(url: str, params: dict | None) -> str:
    """Short, stable hash of a request, used to name its cache file."""
    blob = json.dumps({"url": url, "params": params or {}}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _throttle(host: str) -> None:
    with _throttle_lock:
        wait = MIN_SECONDS_BETWEEN_CALLS - (time.monotonic() - _last_call.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)
        _last_call[host] = time.monotonic()


def get_json(url: str, cache_file: Path, params: dict | None = None,
             headers: dict | None = None, timeout: float = 180.0,
             retries: int = 4, refresh: bool = False) -> dict:
    """GET url and return {"retrieved_at", "url", "params", "from_cache", "data"}.

    The record (without "from_cache") is written to cache_file. If cache_file already
    exists and refresh is False, it is returned without any network call. Header values
    (such as API tokens) are never written to the cache.
    """
    return _cached_request("GET", url, cache_file, params=params, headers=headers,
                           timeout=timeout, retries=retries, refresh=refresh)


def post_json(url: str, cache_file: Path, body: dict, headers: dict | None = None,
              timeout: float = 180.0, retries: int = 4, refresh: bool = False) -> dict:
    """POST a JSON body (e.g. an LLM chat request); cached exactly like get_json.

    Returns {"retrieved_at", "url", "body", "from_cache", "data"}.
    """
    return _cached_request("POST", url, cache_file, body=body, headers=headers,
                           timeout=timeout, retries=retries, refresh=refresh)


def _cached_request(method: str, url: str, cache_file: Path, params: dict | None = None,
                    body: dict | None = None, headers: dict | None = None,
                    timeout: float = 180.0, retries: int = 4, refresh: bool = False) -> dict:
    cache_file = Path(cache_file)
    if cache_file.exists() and not refresh:
        record = json.loads(cache_file.read_text())
        record["from_cache"] = True
        return record

    host = urlparse(url).netloc
    all_headers = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
    for attempt in range(retries + 1):
        _throttle(host)
        try:
            resp = requests.request(method, url, params=params, json=body,
                                    headers=all_headers, timeout=timeout)
            if resp.status_code == 429 or resp.status_code >= 500:
                raise requests.HTTPError(f"HTTP {resp.status_code}: {resp.text[:200]}")
            if resp.status_code >= 400:
                # Other 4xx errors (bad key, bad request) will not fix themselves: no retry.
                raise PermanentHTTPError(f"{method} {url} -> HTTP {resp.status_code}: "
                                         f"{resp.text[:300]}")
            data = resp.json()
            break
        except (requests.RequestException, ValueError) as exc:
            if attempt == retries:
                raise RuntimeError(f"{method} {url} failed after {retries + 1} attempts: "
                                   f"{exc}") from exc
            backoff = 5 * 2 ** attempt
            print(f"  request failed ({exc}); retrying in {backoff}s")
            time.sleep(backoff)

    record = {
        "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "url": url,
        **({"params": params or {}} if method == "GET" else {"body": body}),
        "data": data,
    }
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=cache_file.parent, delete=False) as tmp:
        json.dump(record, tmp)
    Path(tmp.name).replace(cache_file)  # atomic, including concurrent writes
    record["from_cache"] = False
    return record
