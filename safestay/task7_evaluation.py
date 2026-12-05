"""Evaluate the assistant against the hand-labelled Task 7 requests."""
from __future__ import annotations

import argparse
import csv
import json
import time
from datetime import date
from pathlib import Path
from unittest.mock import patch

import requests

from safestay import checks, config, llm
from server import assistant, services

TEST_SET = config.PROJECT_ROOT / "data" / "t7_test_set.json"
OUTPUT = config.OUTPUT_DIR / "t7_evaluation.csv"
FIELDS = assistant.FIELDS


def json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=services.json_value)


def compare_fields(expected: dict, actual: dict | None) -> tuple[dict, int]:
    """Compare the extractor's seven fields, including missing and invented values."""
    if actual is None:
        return {}, 0
    matches = {}
    for field in FIELDS:
        want, got = expected[field], actual.get(field)
        if field == "preferences":
            got = {key: value for key, value in (got or {}).items() if value is not None} if isinstance(got, dict) else got
            if isinstance(got, dict) and isinstance(got.get("booking_sites"), list):
                got["booking_sites"] = sorted(str(site).casefold() for site in got["booking_sites"])
            want = dict(want)
            if isinstance(want.get("booking_sites"), list):
                want["booking_sites"] = sorted(site.casefold() for site in want["booking_sites"])
        matches[field] = want == got
    return matches, sum(matches.values())


def evaluate(case: dict, reference_date: date, mode: str) -> dict:
    api_calls = 0
    extracted = None
    check_attempts = []
    in_narration = False
    original_send = requests.Session.send
    original_chat = llm.chat
    original_check = checks.check_text
    original_narrate = assistant.narrate

    def send(session, *args, **kwargs):
        nonlocal api_calls
        api_calls += 1
        return original_send(session, *args, **kwargs)

    def chat(system, user, **kwargs):
        nonlocal extracted
        result = original_chat(system, user, **kwargs)
        if system == assistant.EXTRACT_PROMPT:
            try:
                parsed = json.loads(result["text"])
                extracted = parsed if isinstance(parsed, dict) else None
            except (ValueError, TypeError):
                pass
        return result

    def check(text, rows, *args, **kwargs):
        result = original_check(text, rows, *args, **kwargs)
        if in_narration:
            check_attempts.append({"number_passed": not result.unsupported,
                                   "all_checks_passed": result.passed,
                                   "problems": result.problems()})
        return result

    def narrate(*args, **kwargs):
        nonlocal in_narration
        in_narration = True
        try:
            return original_narrate(*args, **kwargs)
        finally:
            in_narration = False

    start = time.perf_counter()
    error = ""
    response = {}
    with patch.object(services, "today_in_city", return_value=reference_date), \
         patch.object(requests.Session, "send", send), \
         patch.object(llm, "chat", chat), \
         patch.object(checks, "check_text", check), \
         patch.object(assistant, "narrate", narrate):
        try:
            response = assistant.chat({"message": case["request"], "mode": mode})
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
    elapsed = time.perf_counter() - start
    matches, correct = compare_fields(case["expected"], extracted)
    actual_action = response.get("status", "error")
    expected_action = {"answer": "answered", "follow_up": "follow_up", "decline": "declined"}[case["expected_action"]]
    missing = response.get("missing", "")
    action_correct = actual_action == expected_action
    if expected_action == "follow_up":
        action_correct = action_correct and missing in case.get("expected_missing", [])
    number_pass = any(attempt["number_passed"] for attempt in check_attempts) if check_attempts else None
    return {
        "id": case["id"], "request": case["request"], "reference_date": reference_date.isoformat(),
        "expected_fields": json_text(case["expected"]),
        "extracted_fields": json_text({field: extracted.get(field) for field in FIELDS}) if extracted else "",
        "field_matches": json_text(matches), "fields_correct": correct if extracted else "",
        "fields_total": len(FIELDS), "all_fields_correct": correct == len(FIELDS) if extracted else "",
        "expected_action": expected_action, "actual_action": actual_action, "action_correct": action_correct,
        "expected_missing": json_text(case.get("expected_missing", [])),
        "follow_up_field": missing, "answer": response.get("message", ""),
        "number_check_attempts": len(check_attempts), "number_check_passed": number_pass if number_pass is not None else "",
        "number_check_details": json_text(check_attempts),
        "answer_generated_by_llm": bool(response.get("summary_source")) if actual_action == "answered" else "",
        "elapsed_seconds": round(elapsed, 3), "http_requests": api_calls, "mode": mode, "error": error,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("cache-first", "cache-only"), default="cache-first")
    parser.add_argument("--test-set", type=Path, default=TEST_SET)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--case", type=int, help="Rerun one case and update its existing CSV row.")
    args = parser.parse_args()
    spec = json.loads(args.test_set.read_text(encoding="utf-8"))
    reference_date = date.fromisoformat(spec["reference_date"])
    if args.case is not None:
        cases = [case for case in spec["cases"] if case["id"] == args.case]
        if len(cases) != 1:
            parser.error(f"No unique case with ID {args.case} exists in the test set.")
        if not args.output.is_file():
            parser.error("A single-case rerun requires an existing evaluation CSV.")
        with args.output.open(encoding="utf-8", newline="") as file:
            reader = csv.DictReader(file)
            rows = list(reader)
            fieldnames = reader.fieldnames
        indexes = [index for index, row in enumerate(rows) if row.get("id") == str(args.case)]
        if len(indexes) != 1:
            parser.error(f"The evaluation CSV must contain exactly one row for case {args.case}.")
        result = evaluate(cases[0], reference_date, args.mode)
        if list(result) != fieldnames:
            parser.error("The evaluation CSV columns differ from the current evaluator.")
        rows[indexes[0]] = result
        with args.output.open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        print(f"Case {args.case}: {result['actual_action']} ({result['elapsed_seconds']}s, "
              f"{result['http_requests']} HTTP requests)", flush=True)
        return 0
    results = []
    args.output.parent.mkdir(parents=True, exist_ok=True)
    for case in spec["cases"]:
        row = evaluate(case, reference_date, args.mode)
        results.append(row)
        # Write after each request so completed measurements survive an interruption.
        with args.output.open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=row.keys())
            writer.writeheader()
            writer.writerows(results)
        print(f"{case['id']}/{len(spec['cases'])}: {row['actual_action']} ({row['elapsed_seconds']}s, {row['http_requests']} HTTP requests)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
