"""Compare HTTP responses with the project baselines and verify chat."""
from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from unittest.mock import patch

import pandas as pd
import requests

from safestay import config, http_cache, llm, task8
from server import assistant, services

HOTEL_REQUEST = {"check_in": "2026-12-14", "nights": 3, "guests": 2, "max_price_per_night": 180,
                 "mode": "cache-only", "nearby": ["SoMa House", "Nob Hill Hotel"]}


def compare_rows(filename: str, actual: list[dict]) -> int:
    with (config.OUTPUT_DIR / filename).open(newline="", encoding="utf-8") as source:
        expected = list(csv.DictReader(source))
    assert len(actual) == len(expected), (filename, len(actual), len(expected))
    for index, (result, baseline) in enumerate(zip(actual, expected), start=1):
        for key, saved in baseline.items():
            value = result[key]
            description = (filename, index, key, value, saved)
            if key == "price_cache_age_seconds" and saved:
                retrieved = datetime.fromisoformat(result["price_retrieved_at_utc"])
                age = max(0, (datetime.now(timezone.utc) - retrieved).total_seconds())
                assert abs(value - age) < 60, description
            elif not saved:
                assert value is None or value == "", description
            elif isinstance(value, bool):
                assert str(value) == saved, description
            elif isinstance(value, (int, float)):
                assert abs(value - float(saved)) < 1e-9, description
            else:
                assert value == saved, description
    return len(expected)


def markdown_summary(filename: str, end: str) -> str:
    content = (config.OUTPUT_DIR / filename).read_text(encoding="utf-8")
    return content.split("## Summary\n", 1)[1].split(end, 1)[0].strip()


def verify_tasks(base: str) -> None:
    with requests.Session() as session:
        def call(task: str, data: dict | None = None, **params) -> dict:
            url = f"{base}/api/{task}"
            response = (session.get(url, params=params, timeout=45) if data is None
                        else session.post(url, json=data, timeout=45))
            response.raise_for_status()
            return response.json()

        for month in ("january", "july", "december"):
            result = call("task2", month=month, cache_only="true")
            count = compare_rows(f"t2_outlook_{month}.csv", result["neighbourhoods"])
            assert result["summary"] == markdown_summary(f"t2_summary_{month}.md", "\n*Written by")
            report = (config.OUTPUT_DIR / f"t2_summary_{month}.md").read_text(encoding="utf-8")
            ranked_columns = ("rank", "neighbourhood", "avg_incidents", "avg_persons", "avg_property",
                              "share_of_city_pct", "seasonal_ratio")
            for title in ("most incidents", "largest seasonal increase", "fewest incidents"):
                rows = [row for row in result["lists"] if row["list"] == title]
                section = report.split(f"## {title.capitalize()}", 1)[1].split("\n## ", 1)[0]
                expected = [line for line in section.splitlines()
                            if line.startswith("|") and line.split("|", 2)[1].strip().isdigit()]
                actual = ["| " + " | ".join(str(row[key]) for key in ranked_columns) + " |" for row in rows]
                assert actual == expected, (month, title, actual, expected)
            print(f"Task 2 {month}: {count} neighbourhood rows, 15 ranked entries and cached summary match.")

        result = call("task4", HOTEL_REQUEST)
        stay = {**result["stay"], "city": result["city"]}
        rows = [{**stay, **row, **{f"nightly_usd ({site})": price for site, price in row["nightly_prices_usd"].items()}}
                for row in result["hotels"]]
        columns = set().union(*(row.keys() for row in rows))
        hotel_count = compare_rows("t4_hotels.csv", [dict.fromkeys(columns) | row for row in rows])
        alternatives = [{**stay, **row, **{key: group[key] for key in ("selected_hotel", "selected_hotel_id",
                                                                     "selected_neighbourhood")}}
                        for group in result["nearby"] for row in group["alternatives"]]
        nearby_count = compare_rows("t4_nearby.csv", alternatives)
        assert result["cheapest_within_budget"]["hotel"] == "SoMa House"
        assert result["cheapest_within_budget_outside_top_5"]["hotel"] == "Nob Hill Hotel"
        print(f"Task 4: {hotel_count} hotels, both budget picks and {nearby_count} nearby alternatives match.")

        result = call("task6")
        count = compare_rows("t6_best_months.csv", result["months"])
        assert [row["month_name"] for row in result["recommended"]] == ["September", "October", "June"]
        print(f"Task 6: {count} months and all three recommendations match.")

        for month in ("july", "december"):
            result = call("task8", {"month": month, **HOTEL_REQUEST})
            context = {**result["stay"], "month": result["month"], "osm_retrieved_at_utc": result["osm"]["retrieved_at"]}
            places = compare_rows(f"t8_attractions_{month}.csv", [{**context, **row} for row in result["attractions"]])
            areas = compare_rows(f"t8_neighbourhoods_{month}.csv", [{**context, **row} for row in result["neighbourhoods"]])
            assert result["top_attractions"] == result["attractions"][:10]
            assert result["top_neighbourhoods"] == result["neighbourhoods"][:5]
            assert result["summary"] == markdown_summary(f"t8_summary_{month}.md", "\nChecked summary")
            print(f"Task 8 {month}: {places} attractions, {areas} neighbourhoods and cached summary match.")

        assert call("task8", {"month": "December"})["uses_reference_hotel_sample"]
        assert session.get(f"{base}/api/task2", params={"month": "Jultember"}, timeout=10).status_code == 400
        assert session.post(f"{base}/api/task4", json={**HOTEL_REQUEST, "guests": True}, timeout=10).status_code == 400
        assert session.get(f"{base}/api/task6", params={"city": "Miami"}, timeout=10).status_code == 400
        assert session.post(f"{base}/api/task8", json={"month": "July", "nights": 3}, timeout=10).status_code == 400
        assert session.get(f"{base}/_stcore/health", timeout=10).ok
        print("Input validation, the reference map request and Streamlit health passed.")


def extraction(topics: list[str], **fields) -> dict:
    return dict.fromkeys(assistant.FIELDS) | {"topics": topics, "out_of_scope": False, **fields}


CONVERSATIONS = [
    [("Which neighbourhoods had the most reported incidents in July?", extraction(["outlook"], month="July"), "answered")],
    [("When is the best time to visit San Francisco?", extraction(["best_months"], city="San Francisco"), "answered")],
    [("What are the best places to visit in December?", extraction(["attractions", "neighbourhoods"], month="December"), "answered")],
    [("Find a hotel from December 14, 2026 for three nights, under $180 a night, and show alternatives near SoMa House.",
      extraction(["hotels", "nearby"], check_in="2026-12-14", nights=3, max_price_per_night=180,
                 preferences={"selected_hotel": "SoMa House"}), "follow_up"),
     ("Two adults.", extraction([], guests=2), "answered")],
    [("What’s the safest hotel in Miami?", extraction(["hotels"], city="Miami", out_of_scope=True), "declined")],
]
NARRATION = {
    "July · most incidents": "Tenderloin had the highest reported incident average in July.",
    "Recommended months": "September, October and June lead the month rankings.",
    "Places to visit in December": "WWII Pacific War Memorial Hall and Top of the Mark appear in the December recommendations.",
    "Cheapest within budget": "SoMa House has a quote of $55 per night via Agoda.com.",
}


def run_conversations(send, *, live: bool) -> list[str]:
    source = ("These conversations used Groq's openai/gpt-oss-120b for request extraction and checked answers."
              if live else "These conversations used scripted LLM extraction and narration responses.")
    document = ["# Task 5 conversations", "", source,
                "Task tables came from the project data and saved API responses. "
                "The messages below are the replies returned by the chat endpoint."]
    for number, turns in enumerate(CONVERSATIONS, start=1):
        state = {}
        document.extend(("", f"## Conversation {number}"))
        for message, _, expected in turns:
            response = send({"message": message, "state": state, "mode": "cache-first" if live else "cache-only"})
            response.raise_for_status()
            answer = response.json()
            assert answer["status"] == expected, (number, answer["status"], answer["message"], answer["state"])
            state = answer["state"]
            document.extend(("", f"**Traveler** · {message}", "", f"**SafeStay** · {answer['message']}"))
            if expected == "follow_up":
                assert answer.get("missing") == "guests", answer
            if expected == "answered":
                assert answer["tables"], number
                if live:
                    provider = answer.get("summary_source")
                    assert provider and provider["provider"] == "groq", (number, answer["message"], state)
                    status = "cached reply" if provider["from_cache"] else "live reply"
                    document.extend(("", f"Checked answer from {provider['model']} via Groq. "
                                     f"Retrieved {provider['retrieved_at']} ({status})."))
            for table in answer.get("tables", []):
                document.append(f"\n**{table['title']}**")
                if table["rows"]:
                    document.append("\n" + task8.markdown_table(pd.DataFrame(table["rows"])))
                else:
                    document.append("\nNo matching rows were available.")
                document.append("\n" + " ".join(table["sources"]))
        print(f"Chat conversation {number}: {', '.join(turn[2] for turn in turns)}.")
    return document


def write_transcripts(document: list[str], path: Path | None) -> None:
    if path is not None:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
            output.write("\n".join(document) + "\n")
        Path(output.name).replace(path)


def verify_live(base: str, transcripts: Path | None) -> None:
    with requests.Session() as session:
        document = run_conversations(
            lambda payload: session.post(f"{base}/api/chat", json=payload, timeout=180), live=True,
        )
        write_transcripts(document, transcripts)
        response = session.get(f"{base}/api/task2", params={"month": "April"}, timeout=180)
        response.raise_for_status()
        outlook = response.json()
        assert outlook["summary_source"] and outlook["summary_source"]["provider"] == "groq", outlook["warnings"]
        print("Task 2 April: Groq summary passed the number check.")

        task8_request = {**HOTEL_REQUEST, "month": "April", "mode": "cache-first"}
        for attempt in range(2):
            response = session.post(f"{base}/api/task8", json=task8_request, timeout=180)
            response.raise_for_status()
            places = response.json()
            if places["summary"] or attempt:
                break
            print("Task 8 April: Groq summary unavailable or rejected. Retrying once.")
            time.sleep(5)
        assert len(places["top_attractions"]) == 10 and len(places["top_neighbourhoods"]) == 5
        assert places["summary"] and "on Groq" in places["summary_source"], places["summary_source"]
        print("Task 8 April: Groq summary passed the number check with 10 places and 5 neighbourhoods.")
        check_in = services.today_in_city() + timedelta(days=21)
        request = {**HOTEL_REQUEST, "check_in": check_in.isoformat(), "nearby": [], "limit": 3,
                   "mode": "cache-first"}
        response = session.post(f"{base}/api/task4", json=request, timeout=100)
        if response.status_code == 503:
            print(f"Task 4 new stay: hotel service unavailable. {response.json()['error']}")
        else:
            response.raise_for_status()
            search = response.json()
            quoted = [row for row in search["hotels"] if row["price_status"] == "quoted"]
            live = [row for row in quoted if row["price_mode"] == "live"]
            assert search["stay"]["check_in"] == check_in.isoformat() and len(search["hotels"]) <= 3
            assert all(row["price_retrieved_at_utc"] and row["nightly_prices_usd"] for row in quoted)
            print(f"Task 4 new stay: {len(live)} live quotes of {len(search['hotels'])} hotels. "
                  + " ".join(search["warnings"]))


def verify_chat(transcripts: Path | None) -> None:
    from starlette.testclient import TestClient
    from server.api import app

    extracts = {message: result for turns in CONVERSATIONS for message, result, _ in turns}
    narrations = []

    def model(system: str, user: str, **kwargs) -> dict:
        if system == assistant.EXTRACT_PROMPT:
            content = json.dumps(extracts[json.loads(user)["message"]], ensure_ascii=False)
        else:
            title = json.JSONDecoder().raw_decode(user.removeprefix(assistant.ANSWER_DATA_PREFIX))[0][0]["title"]
            narrations.append(title)
            # Exercise the retry by deliberately returning an unsupported number once.
            content = "The value is 987654321." if len(narrations) == 1 else NARRATION[title]
        return {"text": content, "finish_reason": "stop", "provider": "test fixture", "model": "scripted response",
                "retrieved_at": "2026-12-03T00:00:00+00:00", "from_cache": True}

    with patch.object(llm, "chat", side_effect=model), TestClient(app) as client:
        document = run_conversations(lambda payload: client.post("/api/chat", json=payload), live=False)
        assert narrations[:2] == ["July · most incidents"] * 2
        with (patch.object(services, "today_in_city", return_value=date(2026, 12, 3)),
              patch.object(http_cache, "_throttle"), patch.object(requests, "get", side_effect=requests.ConnectionError)):
            response = client.post("/api/task4", json={**HOTEL_REQUEST, "mode": "refresh"})
            response.raise_for_status()
            fallback = response.json()
            assert fallback["warnings"] and fallback["cheapest_within_budget"]["hotel"] == "SoMa House"
            assert any(row["price_mode"] == "cache_after_error" for row in fallback["hotels"])
            assert fallback["cheapest_within_budget"]["price_mode"] in {"cache", "cache_after_error"}
            assert fallback["cheapest_within_budget"]["price_cache_age_seconds"] >= 0
    print("Task 4 refresh: simulated service failure returned labeled cached quotes.")
    print("Chat: five conversations passed, including the missing-guest follow-up, decline and number-check retry.")
    write_transcripts(document, transcripts)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8501")
    parser.add_argument("--launch", action="store_true", help="Start and stop a temporary local server on port 18501.")
    parser.add_argument("--live", action="store_true", help="Run chat and uncached smoke checks with Groq instead of fixtures.")
    parser.add_argument("--transcripts", type=Path, help="Write the five chat transcripts to this file.")
    args = parser.parse_args()
    if args.live and args.launch and not os.environ.get("GROQ_API_KEY"):
        parser.error("Set GROQ_API_KEY before launching live verification.")
    if args.launch:
        base = "http://127.0.0.1:18501"
        command = [sys.executable, "-m", "uvicorn", "server.api:app", "--host", "127.0.0.1",
                   "--port", "18501", "--no-access-log", "--log-level", "warning"]
        with subprocess.Popen(command) as server:
            try:
                for _ in range(100):
                    if server.poll() is not None:
                        raise RuntimeError("Streamlit exited during startup.")
                    try:
                        if requests.get(f"{base}/_stcore/health", timeout=1).ok:
                            break
                    except requests.RequestException:
                        time.sleep(0.1)
                else:
                    raise RuntimeError("Streamlit did not become ready on port 18501.")
                verify_tasks(base)
                if args.live:
                    verify_live(base, args.transcripts)
            finally:
                server.terminate()
    else:
        base = args.url.rstrip("/")
        verify_tasks(base)
        if args.live:
            verify_live(base, args.transcripts)
    if not args.live:
        verify_chat(args.transcripts)


if __name__ == "__main__":
    main()
