"""Compare Groq and Gemini estimates with the Task 1 reported-incident averages."""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlparse

import pandas as pd
import requests

from safestay import config, http_cache, incidents

GROQ_MODEL = "openai/gpt-oss-120b"
GEMINI_MODEL = "gemini-3.5-flash-lite"
ACTUAL = "avg_incidents_all_months"
ESTIMATE = "llm_estimated_incidents_per_month"
FIELDS = {"neighbourhood", "rating", "estimated_incidents_per_month"}
SYSTEM_PROMPT = (
    "You are answering an experiment about reported police incidents. "
    "Return only one JSON object with a neighbourhoods array. Each array entry must "
    'have exactly these keys: "neighbourhood", "rating", "estimated_incidents_per_month". '
    "Use the exact spelling of each listed neighbourhood and include each one once. "
    "The rating must be an integer from 1 (fewest reported incidents per month) to 5 "
    "(most), relative to the other neighbourhoods. The monthly estimate must be a "
    "finite non-negative number. Use the provided averages if present. Otherwise "
    "give your best estimates from memory. Do not use external sources or make claims "
    "about personal safety."
)


class ProviderError(RuntimeError):
    """A response could not be obtained."""


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        tmp.write(text)
    Path(tmp.name).replace(path)


def write_json(path: Path, data: dict) -> None:
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def user_prompt(reference: pd.DataFrame, with_data: bool, *,
                require_full_coverage: bool = False) -> str:
    names = "\n".join(reference["neighbourhood"])
    prompt = (
        f"Rate and estimate the average monthly number of reported police incidents for "
        f"each {config.CITY_NAME} Analysis Neighborhood over {config.FIRST_YEAR}–"
        f"{config.LAST_YEAR}, based on the instructions above.\n\n"
        f"Neighbourhoods in alphabetical order:\n{names}"
    )
    if with_data:
        if require_full_coverage:
            prompt += (
                f"\n\nThe CSV contains {len(reference)} data rows. Walk through the CSV row by row "
                "in its existing alphabetical order. For each row, copy the neighbourhood name "
                "and monthly average into the JSON and assign a rating relative to all the counts. "
                "Keep the CSV order in the JSON even when assigning different ratings. Before "
                f"submitting, check that the array has exactly {len(reference)} entries and that "
                "every CSV neighbourhood appears exactly once."
            )
        csv = reference.to_csv(index=False, float_format="%.1f", lineterminator="\n")
        prompt += f"\n\nTask 1 reference averages in CSV format:\n{csv}"
    return prompt


def request_details(provider: str, model: str, prompt: str) -> tuple[str, str, dict]:
    if provider == "Groq":
        return (
            "https://api.groq.com/openai/v1/chat/completions",
            "GROQ_API_KEY",
            {
                "model": model,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "max_completion_tokens": 3072,
                "reasoning_effort": "low",
            },
        )
    return (
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        "GEMINI_API_KEY",
        {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0,
                "responseMimeType": "application/json",
                "maxOutputTokens": 4096,
            },
        },
    )


def cached_response(provider: str, model: str, prompt: str, cache_only: bool, *,
                    system_prompt: str = SYSTEM_PROMPT, cache_group: str = "task3") -> dict:
    url, key_var, payload = request_details(provider, model, prompt)
    if provider == "Groq":
        payload["messages"][0]["content"] = system_prompt
        if system_prompt != SYSTEM_PROMPT:
            del payload["response_format"]
    directory = config.CACHE_DIR / cache_group / provider.lower()
    request_id = http_cache.cache_key(url, payload)
    path = directory / f"{request_id}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    if cache_only:
        raise ProviderError("No matching cached response.")

    api_key = os.environ.get(key_var)
    if not api_key:
        raise ProviderError(f"Set {key_var} for an uncached request.")
    auth = {"Authorization": f"Bearer {api_key}"} if provider == "Groq" else {"x-goog-api-key": api_key}
    headers = {"User-Agent": http_cache.USER_AGENT, "Accept": "application/json", **auth}
    http_cache._throttle(urlparse(url).netloc)
    try:
        response = requests.post(url, json=payload, headers=headers, timeout=(10, 90),
                                 allow_redirects=False)
    except requests.RequestException as exc:
        raise ProviderError(f"HTTPS request failed ({type(exc).__name__}).") from None

    received = datetime.now(timezone.utc)
    response_text = response.text.replace(api_key, "[redacted]")
    try:
        data = json.loads(response_text, parse_constant=reject_constant)
    except ValueError:
        data = response_text
    record = {"url": url, "request": payload, "retrieved_at": received.isoformat(),
              "status_code": response.status_code, "data": data}
    if 200 <= response.status_code < 300:
        write_json(path, record)
        return record

    # Keep error responses for audit. A later run can recover from auth or service errors.
    error_path = directory / "errors" / f"{request_id}-{received:%Y%m%dT%H%M%S%fZ}.json"
    write_json(error_path, record)
    raise ProviderError(f"HTTP {response.status_code}. Response saved to {error_path.name}.")


def reply_text(provider: str, data: dict) -> tuple[str, str]:
    if provider == "Groq":
        choice = data["choices"][0]
        return choice["message"]["content"], choice["finish_reason"]
    candidate = data["candidates"][0]
    parts = candidate["content"]["parts"]
    text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
    return text, candidate.get("finishReason", "UNKNOWN")


def reject_constant(value: str) -> None:
    raise ValueError(f"{value} is not a JSON number")


def unique_keys(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key {key!r}")
        result[key] = value
    return result


def validate_reply(raw: str, expected: set[str]) -> tuple[dict, dict]:
    """Track omissions and inventions independently of invalid or duplicate rows."""
    data = json.loads(raw, parse_constant=reject_constant, object_pairs_hook=unique_keys)
    if not isinstance(data, dict) or set(data) != {"neighbourhoods"}:
        raise ValueError("Expected one JSON object with a neighbourhoods key")
    if not isinstance(data["neighbourhoods"], list):
        raise ValueError("Expected neighbourhoods to be an array")

    names = Counter()
    valid = {}
    invalid_rows = []
    for index, row in enumerate(data["neighbourhoods"], start=1):
        name = row.get("neighbourhood") if isinstance(row, dict) else None
        if not isinstance(name, str) or not name.strip():
            invalid_rows.append({"row": index, "reason": "Missing or invalid neighbourhood name"})
            continue
        names[name] += 1
        rating = row.get("rating")
        estimate = row.get("estimated_incidents_per_month")
        # Bound integers to the finite float range used to compute metrics.
        if (set(row) != FIELDS or type(rating) is not int or not 1 <= rating <= 5
                or type(estimate) not in (int, float) or not 0 <= estimate <= sys.float_info.max):
            invalid_rows.append({"row": index, "neighbourhood": name,
                                 "reason": "Invalid rating, estimate or row fields"})
            continue
        if name in expected:
            valid[name] = row

    duplicates = sorted(name for name, count in names.items() if count > 1)
    for name in duplicates:
        valid.pop(name, None)
    diagnostics = {
        "skipped": sorted(expected - names.keys()),
        "invented": sorted(names.keys() - expected),
        "duplicates": duplicates,
        "invalid_rows": invalid_rows,
    }
    return valid, diagnostics


def compare(reference: pd.DataFrame, valid: dict, diagnostics: dict | None,
            real_top: set[str]) -> tuple[pd.DataFrame, dict | None]:
    rows = reference.copy()
    rows["llm_rating"] = rows["neighbourhood"].map(
        {name: row["rating"] for name, row in valid.items()}).astype("Int64")
    rows[ESTIMATE] = rows["neighbourhood"].map(
        {name: row["estimated_incidents_per_month"] for name, row in valid.items()}).astype(float)
    rows["status"] = "reply_unavailable"
    if diagnostics is not None:
        rows["status"] = "invalid"
        rows.loc[rows["neighbourhood"].isin(diagnostics["skipped"]), "status"] = "skipped"
        rows.loc[rows["neighbourhood"].isin(diagnostics["duplicates"]), "status"] = "duplicate"
        rows.loc[rows["llm_rating"].notna(), "status"] = "valid"
    rows["absolute_percentage_error"] = (
        (rows[ESTIMATE] - rows[ACTUAL]).abs() / rows[ACTUAL].where(rows[ACTUAL] > 0) * 100
    ).replace(math.inf, float("nan"))
    rows["in_actual_top_5"] = rows["neighbourhood"].isin(real_top)
    rows["in_llm_top_5"] = False
    if diagnostics is None:
        return rows, None

    matched = rows.loc[rows["status"] == "valid"]
    model_top = matched.sort_values(
        ["llm_rating", ESTIMATE, "neighbourhood"], ascending=[False, False, True]
    ).head(5)["neighbourhood"].tolist()
    rows["in_llm_top_5"] = rows["neighbourhood"].isin(model_top)
    rating_ranks = matched["llm_rating"].rank(method="average")
    actual_ranks = matched[ACTUAL].rank(method="average")
    spearman = None
    if rating_ranks.nunique() > 1 and actual_ranks.nunique() > 1:
        spearman = float(rating_ranks.corr(actual_ranks))

    errors = matched["absolute_percentage_error"].dropna()
    return rows, {
        "matched": len(matched),
        "spearman": spearman,
        "llm_top_5": model_top,
        "top_5_overlap": len(real_top.intersection(model_top)) if model_top else None,
        "median_absolute_percentage_error": float(errors.median()) if len(errors) else None,
        "percentage_error_rows": len(errors),
    }


def run_experiment(provider: str, model: str, with_data: bool, reference: pd.DataFrame,
                   real_top: set[str], cache_only: bool, *,
                   require_full_coverage: bool = False) -> tuple[dict, pd.DataFrame]:
    condition = "with_data" if with_data else "without_data"
    prompt = user_prompt(reference, with_data, require_full_coverage=require_full_coverage)
    result = {"provider": provider, "model": model, "condition": condition, "user_prompt": prompt,
              "retrieved_at": None, "reply": None, "finish_reason": None, "validation": None}
    valid = {}
    try:
        record = cached_response(provider, model, prompt, cache_only)
        result["retrieved_at"] = record["retrieved_at"]
        try:
            result["reply"], result["finish_reason"] = reply_text(provider, record["data"])
        except (AttributeError, IndexError, KeyError, TypeError):
            raise ValueError("The provider response has no readable model reply") from None
        if result["finish_reason"] not in ("stop", "STOP"):
            raise ValueError(f"Generation did not finish normally ({result['finish_reason']})")
        expected = set(reference["neighbourhood"])
        valid, result["validation"] = validate_reply(result["reply"], expected)
        if require_full_coverage and any(result["validation"].values()):
            raise ValueError(
                f"Reply failed coverage validation ({len(valid)}/{len(expected)} valid matches). "
                f"{result['validation']}"
            )
    except (ProviderError, TypeError, ValueError) as exc:
        result["error"] = str(exc)

    result["validated_answers"] = list(valid.values())
    rows, result["metrics"] = compare(reference, valid, result["validation"], real_top)
    rows.insert(0, "condition", condition)
    rows.insert(0, "model", model)
    rows.insert(0, "provider", provider)
    print(f"{provider} ({condition}): {result.get('error', 'reply evaluated')}", flush=True)
    return result, rows


def formatted(value: float | None, digits: int, suffix: str = "") -> str:
    return "unavailable" if value is None else f"{value:.{digits}f}{suffix}"


def metrics_report(results: list[dict], real_top: list[str], count: int) -> str:
    lines = [
        "Task 3 — San Francisco reported incidents",
        f"Reference averages come from Task 1 ({config.FIRST_YEAR}–{config.LAST_YEAR}).",
        "Actual top five by average monthly reported incidents",
        ", ".join(real_top),
        "",
        "Spearman uses average ranks for ties and only valid, uniquely matched responses.",
        "The model top five is ordered by rating, then estimated count, then name.",
        "The actual top five is ordered by reported count, then name.",
        "Median absolute percentage error uses the matched rows with positive actual averages.",
        "All numbers returned by the models are labelled as LLM estimates.",
    ]
    for result in results:
        lines.extend(["", f"{result['provider']} · {result['model']} · {result['condition']}"])
        if result["retrieved_at"]:
            lines.append(f"Retrieved at {result['retrieved_at']} (UTC)")
        metrics = result["metrics"]
        if metrics is None:
            lines.append(f"Metrics unavailable. {result['error']}")
            continue
        diagnostics = result["validation"]
        lines.extend([
            f"Valid matches: {metrics['matched']}/{count}",
            f"Spearman rank correlation: {formatted(metrics['spearman'], 4)}",
            f"Actual top five recovered: {formatted(metrics['top_5_overlap'], 0, '/5')}",
            f"LLM top five: {', '.join(metrics['llm_top_5']) or 'none'}",
            f"Median absolute percentage error: "
            f"{formatted(metrics['median_absolute_percentage_error'], 2, '%')} "
            f"({metrics['percentage_error_rows']} rows)",
            f"Skipped: {', '.join(diagnostics['skipped']) or 'none'}",
            f"Invented or unmatched names: {', '.join(diagnostics['invented']) or 'none'}",
            f"Duplicate names: {', '.join(diagnostics['duplicates']) or 'none'}",
            f"Invalid rows: {len(diagnostics['invalid_rows'])}",
        ])
    lines.extend(["", "Conclusion for the project report"])
    for result in results:
        metrics = result["metrics"]
        if metrics is not None:
            lines.append(
                f"{result['provider']} {result['condition'].replace('_', ' ')} recovered "
                f"{formatted(metrics['top_5_overlap'], 0, ' of the 5')} highest-count "
                f"neighbourhoods and had a median absolute percentage error of "
                f"{formatted(metrics['median_absolute_percentage_error'], 2, '%')} "
                f"across {metrics['percentage_error_rows']} valid estimates."
            )
    if any(result["metrics"] is None for result in results):
        lines.append("The experiment is incomplete. The available results cover only the evaluated runs.")
    lines.append(
        "An unaided LLM is unreliable as a source for these figures. SafeStay uses "
        "Task 1 for reported-incident counts and rankings because they can be traced "
        "to the processed records. Historical counts reflect reporting and policing "
        "patterns and do not measure a visitor's personal risk."
    )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-only", action="store_true", help="Evaluate cached replies offline.")
    args = parser.parse_args()

    reference = incidents.overall_monthly_average().sort_values("neighbourhood", ignore_index=True)
    real_top = reference.sort_values([ACTUAL, "neighbourhood"], ascending=[False, True]).head(5)
    real_top = real_top["neighbourhood"].tolist()
    models = (("Groq", GROQ_MODEL), ("Gemini", os.environ.get("GEMINI_FLASH_MODEL", GEMINI_MODEL)))
    results, comparisons = [], []
    for with_data in (False, True):
        for provider, model in models:
            require_full_coverage = provider == "Groq" and with_data
            result, rows = run_experiment(provider, model, with_data, reference, set(real_top),
                                          args.cache_only,
                                          require_full_coverage=require_full_coverage)
            if require_full_coverage and "error" in result:
                print("Task 3 outputs were preserved. The updated Groq run needs a complete reply.",
                      file=sys.stderr)
                return 1
            results.append(result)
            comparisons.append(rows)

    write_json(config.OUTPUT_DIR / "t3_llm_answers.json", {
        "city": config.CITY_NAME,
        "years": [config.FIRST_YEAR, config.LAST_YEAR],
        "reference": "outputs/neighbourhood_month.parquet",
        "system_prompt": SYSTEM_PROMPT,
        "results": results,
    })
    comparison = pd.concat(comparisons, ignore_index=True)
    comparison["absolute_percentage_error"] = comparison["absolute_percentage_error"].round(4)
    write_text(config.OUTPUT_DIR / "t3_comparison.csv", comparison.to_csv(index=False))
    write_text(config.OUTPUT_DIR / "t3_metrics.txt", metrics_report(results, real_top, len(reference)))
    return int(any(result["metrics"] is None for result in results))


if __name__ == "__main__":
    raise SystemExit(main())
