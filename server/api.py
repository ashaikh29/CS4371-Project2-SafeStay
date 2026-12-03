"""Mount the SafeStay JSON API on Streamlit's ASGI server."""
from __future__ import annotations

import json
import os
from functools import partial
from pathlib import Path

import streamlit as st
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from safestay import config, task4
from server import assistant, services as svc


class SafeStayJSON(JSONResponse):
    def render(self, content) -> bytes:
        return json.dumps(content, default=svc.json_value, ensure_ascii=False, allow_nan=False).encode("utf-8")


def flag(value: str) -> bool:
    if value.lower() in {"true", "false"}:
        return value.lower() == "true"
    raise svc.InputError("Use true or false for Boolean query parameters.")


async def body(request: Request) -> dict:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise svc.InputError("Send a JSON object with Content-Type application/json.")
    try:
        data = await request.json()
    except (ValueError, UnicodeError) as exc:
        raise svc.InputError("Send a valid JSON object.") from exc
    if not isinstance(data, dict):
        raise svc.InputError("Send a JSON object.")
    return data


def attraction_request(data: dict) -> dict:
    svc.city_value(data.get("city", config.CITY_NAME))
    month = svc.month_value(data.get("month"))
    if {"check_in", "nights", "guests"} & data.keys():
        return svc.attractions(month, svc.hotel_query(data))
    if data.get("mode", "cache-only") != "cache-only":
        raise svc.InputError("Provide check-in, nights and guests for a live hotel search.")
    query = svc.HotelQuery(svc.SAMPLE_STAY, svc.budget_value(data.get("max_price_per_night", svc.SAMPLE_BUDGET)),
                           mode="cache-only")
    return svc.attractions(month, query, use_reference=True)


async def dispatch(name: str, request: Request) -> JSONResponse:
    try:
        match name:
            case "task2":
                q = request.query_params
                svc.city_value(q.get("city", config.CITY_NAME))
                result = await run_in_threadpool(svc.outlook, svc.month_value(q.get("month")),
                                                 cache_only=flag(q.get("cache_only", "false")),
                                                 with_summary=flag(q.get("with_summary", "true")))
            case "task4":
                query = svc.hotel_query(await body(request))
                result = await run_in_threadpool(svc.hotels, query)
            case "task6":
                svc.city_value(request.query_params.get("city", config.CITY_NAME))
                result = await run_in_threadpool(svc.best_months)
            case "task8":
                result = await run_in_threadpool(attraction_request, await body(request))
            case "chat":
                result = await run_in_threadpool(assistant.chat, await body(request))
    except svc.InputError as exc:
        return SafeStayJSON({"error": str(exc)}, status_code=400)
    except FileNotFoundError:
        return SafeStayJSON({"error": "Required project data is missing. Check the Task 1 outputs and temperature CSV."},
                            status_code=503)
    except task4.ServiceError as exc:
        return SafeStayJSON({"error": str(exc)}, status_code=503)
    return SafeStayJSON(result, headers={"Cache-Control": "no-store"})


routes = [Route(f"/api/{name}", partial(dispatch, name), methods=[method], name=name) for name, method in (
    ("task2", "GET"), ("task4", "POST"), ("task6", "GET"), ("task8", "POST"), ("chat", "POST"),
)]
origin = os.environ.get("SAFESTAY_FRONTEND_ORIGIN")
middleware = [Middleware(CORSMiddleware, allow_origins=[origin], allow_methods=["GET", "POST"],
                         allow_headers=["Content-Type"])] if origin else []
app = st.App(Path(__file__).with_name("app.py"), routes=routes, middleware=middleware)

if __name__ == "__main__":
    app.run(config={"server.address": "127.0.0.1", "browser.gatherUsageStats": False})
