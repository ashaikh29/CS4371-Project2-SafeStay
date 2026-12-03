"""Task results and request validation shared by the HTTP API and Streamlit."""
from __future__ import annotations

import calendar
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from safestay import config, incidents, task2_outlook, task4, task6_best_months, task8

INCIDENT_SOURCE = (
    f"SFPD Incident Reports via DataSF, {config.FIRST_YEAR}–{config.LAST_YEAR} "
    "(Task 1 Parquet; Task 2 monthly averages)."
)
TEMPERATURE_SOURCE = "Homework 2/4 city_temperature.csv, San Francisco daily temperatures, 2020–2024."
HOTEL_SOURCE = "Xotelo hotel quotes or SerpApi Google Hotels backup; neighbourhood boundaries from DataSF."
OSM_SOURCE = "© OpenStreetMap contributors (ODbL), via Overpass."
SAMPLE_STAY = task4.Stay(date(2026, 12, 14), 3, 2)
SAMPLE_BUDGET = Decimal("180.00")


class InputError(ValueError):
    pass


def today_in_city() -> date:
    return datetime.now(ZoneInfo("America/Los_Angeles")).date()


def city_value(value: object) -> str:
    if isinstance(value, str) and value.strip().casefold() in {"san francisco", "sf"}:
        return config.CITY_NAME
    raise InputError("SafeStay covers San Francisco. Which San Francisco trip can I help with?")


def month_value(value: object) -> int:
    if type(value) is int:
        month = value
    elif isinstance(value, str):
        name = value.strip().casefold()
        if name.isascii() and name.isdecimal() and len(name) <= 2:
            month = int(name)
        else:
            for month in range(1, 13):
                if name in {calendar.month_name[month].casefold(), calendar.month_abbr[month].casefold()}:
                    return month
            raise InputError("Enter a month name or a month number from 1 to 12.")
    else:
        raise InputError("Enter a month name or a month number from 1 to 12.")
    if 1 <= month <= 12:
        return month
    raise InputError("Enter a month number from 1 to 12.")


def date_value(value: object) -> date:
    try:
        parsed = date.fromisoformat(value)
        if value == parsed.isoformat():
            return parsed
    except (TypeError, ValueError):
        pass
    raise InputError("Enter check-in in YYYY-MM-DD format.")


def int_value(value: object, label: str, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise InputError(f"Enter a whole number from {minimum} to {maximum} for {label}.")
    return value


def budget_value(value: object) -> Decimal:
    amount = task4.money(value)
    if amount is None:
        raise InputError("Enter a positive nightly budget in USD.")
    return amount


@dataclass(frozen=True)
class HotelQuery:
    stay: task4.Stay
    budget: Decimal
    limit: int = 50
    mode: str = "cache-first"
    nearby: tuple[str, ...] = ()

    @property
    def cache_only(self) -> bool:
        return self.mode == "cache-only"

    @property
    def refresh(self) -> bool:
        return self.mode == "refresh"


def hotel_query(payload: dict) -> HotelQuery:
    city_value(payload.get("city", config.CITY_NAME))
    check_in = date_value(payload.get("check_in"))
    nights = int_value(payload.get("nights"), "nights", 1, date.max.toordinal() - check_in.toordinal())
    guests = int_value(payload.get("guests"), "guests", 1, 32)
    budget = budget_value(payload.get("max_price_per_night"))
    mode = payload.get("mode", "cache-first")
    if mode not in ("cache-first", "cache-only", "refresh"):
        raise InputError("Choose mode cache-first, cache-only, or refresh.")
    if mode != "cache-only" and not today_in_city() < check_in <= today_in_city() + timedelta(days=335):
        raise InputError("Live check-in must be in the future and within about 11 months.")
    limit = int_value(payload.get("limit", 50), "hotel limit", 1, 50)
    nearby = payload.get("nearby", [])
    if not isinstance(nearby, list) or any(not isinstance(name, str) or not name.strip() for name in nearby):
        raise InputError("Enter nearby as a list of hotel names or IDs.")
    return HotelQuery(task4.Stay(check_in, nights, guests), budget, limit, mode,
                      tuple(name.strip() for name in nearby))


def records(frame: pd.DataFrame) -> list[dict]:
    # Keep Decimal values until JSON serialization and use nulls for missing cells.
    return frame.astype(object).where(frame.notna(), None).to_dict("records")


def json_value(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    raise TypeError(f"Unsupported JSON value {type(value).__name__}")


@st.cache_data(show_spinner=False)
def outlook_tables(month: int) -> task2_outlook.Outlook:
    return task2_outlook.get_outlook(month, with_summary=False)


def outlook(month: int, *, cache_only: bool = False, with_summary: bool = True) -> dict:
    result = outlook_tables(month)
    summary = summary_source = None
    warnings = []
    if with_summary:
        try:
            summary, _, attempts = task2_outlook.grounded_summary(result.month, result.lists, cache_only=cache_only)
            if summary:
                summary_source = {key: attempts[-1][key] for key in ("model", "provider", "retrieved_at", "from_cache")}
            else:
                warnings.append("The generated outlook summary failed validation. The tables are available below.")
        except (RuntimeError, ValueError, OSError):
            warnings.append("The outlook summary is unavailable. The tables are available below.")
    return {"city": config.CITY_NAME, "month": result.month, "neighbourhoods": records(result.table),
            "lists": records(result.lists), "summary": summary, "summary_source": summary_source,
            "sources": [INCIDENT_SOURCE], "warnings": warnings}


def best_months() -> dict:
    rows = records(task6_best_months.best_months())
    return {"city": config.CITY_NAME, "months": rows,
            "recommended": [row for row in rows if row["recommended"]],
            "weights": {"temperature": task6_best_months.W_TEMP, "incidents": task6_best_months.W_INCIDENTS},
            "comfortable_temperature_f": task6_best_months.COMFORT_F,
            "sources": [TEMPERATURE_SOURCE, INCIDENT_SOURCE]}


def stay_context(query: HotelQuery) -> dict:
    return {**asdict(query.stay), "check_out": query.stay.check_out,
            "nightly_budget_usd": query.budget, "currency": "USD"}


def quote_warnings(hotels: list[task4.HotelRates], notices: list[str]) -> list[str]:
    return list(dict.fromkeys([*notices, *(item.warning for item in hotels if item.warning)]))


def quote_provenance(quotes: list[dict]) -> list[str]:
    if not quotes:
        return ["No hotel price quotes were available for this stay."]
    dates = sorted({quote["price_retrieved_at_utc"] for quote in quotes})
    modes = ", ".join(sorted({quote["price_mode"] for quote in quotes}))
    period = dates[0] if len(dates) == 1 else f"{dates[0]} through {dates[-1]}"
    sources = [f"Hotel quotes retrieved {period} ({modes})."]
    ages = [quote["price_cache_age_seconds"] for quote in quotes if quote["price_cache_age_seconds"] is not None]
    if ages:
        sources.append(f"Cached hotel quote ages were {min(ages)}–{max(ages)} seconds at retrieval for this view.")
    return sources


def hotel_rates(query: HotelQuery) -> tuple[list[task4.HotelRates], list[str]]:
    return task4.search_hotels(query.stay, limit=query.limit, cache_only=query.cache_only, refresh=query.refresh)


def hotels(query: HotelQuery, rates: tuple[list[task4.HotelRates], list[str]] | None = None) -> dict:
    available, notices = rates if rates is not None else hotel_rates(query)
    top_five = task4.incident_top_five(query.stay.check_in.month)
    cheapest = task4.cheapest_within_budget(available, query.budget)
    outside = task4.cheapest_within_budget(available, query.budget, set(top_five))
    try:
        selections = task4.selected_hotels(list(query.nearby), available)
    except ValueError as exc:
        raise InputError(str(exc)) from exc
    now = datetime.now(timezone.utc)
    rows = []
    for item in sorted(available, key=task4.price_order):
        hotel = item.hotel
        rows.append({"hotel_id": hotel.hotel_id, "hotel": hotel.name, "latitude": hotel.latitude,
                     "longitude": hotel.longitude, "neighbourhood": hotel.neighbourhood,
                     **task4.quote_fields(item, now),
                     "nightly_prices_usd": {offer.site: offer.nightly_usd for offer in item.offers},
                     "within_nightly_budget": bool(item.cheapest and item.cheapest.nightly_usd <= query.budget),
                     "in_monthly_incident_top_5": hotel.neighbourhood in top_five,
                     "cheapest_within_budget": item == cheapest,
                     "cheapest_within_budget_outside_top_5": item == outside})
    by_id = {row["hotel_id"]: row for row in rows}
    nearby = [{"selected_hotel": selected.name, "selected_hotel_id": selected.hotel_id,
               "selected_neighbourhood": selected.neighbourhood,
               "alternatives": [{**by_id[item.hotel.hotel_id], "distance_km": round(distance, 3)}
                                for item, distance in task4.nearby_hotels(selected, available)]}
              for selected in selections]
    warnings = quote_warnings(available, notices)
    if len(available) < query.limit:
        warnings.append(f"Retrieved {len(available)} of {query.limit} requested hotels.")
    return {"city": config.CITY_NAME, "stay": stay_context(query), "hotels": rows,
            "neighbourhoods_with_most_reported_incidents": top_five,
            "cheapest_within_budget": by_id[cheapest.hotel.hotel_id] if cheapest else None,
            "cheapest_within_budget_outside_top_5": by_id[outside.hotel.hotel_id] if outside else None,
            "nearby_radius_km": task4.NEARBY_RADIUS_KM, "nearby": nearby,
            "sources": [HOTEL_SOURCE, INCIDENT_SOURCE,
                        *quote_provenance([row for row in rows if row["cheapest_site"]])], "warnings": warnings}


@st.cache_data(show_spinner=False, ttl=300, max_entries=24)
def cached_recommendations(month: int, budget: Decimal, available: tuple[task4.HotelRates, ...], cache_only: bool):
    return task8.recommendations(month, budget, list(available), cache_only=cache_only)


def attractions(month: int, query: HotelQuery, *, use_reference: bool = False,
                rates: tuple[list[task4.HotelRates], list[str]] | None = None) -> dict:
    available, notices = rates if rates is not None else hotel_rates(query)
    places, areas, source = cached_recommendations(month, query.budget, tuple(available), query.cache_only)
    # Ranking can be reused, while the age of a quote is relative to the response time.
    now = datetime.now(timezone.utc)
    cached = places["price_mode"].isin(["cache", "cache_after_error"])
    for index, retrieved_at in places.loc[cached, "price_retrieved_at_utc"].items():
        places.at[index, "price_cache_age_seconds"] = max(0, int((now - datetime.fromisoformat(retrieved_at)).total_seconds()))
    places_top = places.head(10)
    areas_top = areas.head(5)
    summary, summary_source = task8.grounded_summary(
        places_top[["attraction", "category", "neighbourhood", "avg_reported_incidents", "hotels_within_1km",
                    "cheapest_nearby_hotel", "cheapest_nightly_usd"]],
        areas_top[["neighbourhood", "attraction_count", "avg_reported_incidents", "hotels_within_budget",
                   "median_nightly_usd"]], cache_only=query.cache_only,
    )
    warnings = quote_warnings(available, notices)
    if source.get("warning"):
        warnings.append(source["warning"])
    quotes = [task4.quote_fields(item, now) for item in available if item.cheapest]
    map_hotels = [{"hotel": item.hotel.name, "hotel_id": item.hotel.hotel_id, "neighbourhood": item.hotel.neighbourhood,
                   "latitude": item.hotel.latitude, "longitude": item.hotel.longitude, **task4.quote_fields(item, now)}
                  for item in sorted(available, key=task4.price_order)
                  if item.cheapest and item.cheapest.nightly_usd <= query.budget]
    return {"city": config.CITY_NAME, "month": calendar.month_name[month], "stay": stay_context(query),
            "uses_reference_hotel_sample": use_reference, "attractions": records(places), "map_hotels": map_hotels,
            "neighbourhoods": records(areas), "top_attractions": records(places_top),
            "top_neighbourhoods": records(areas_top), "summary": summary or None,
            "summary_source": summary_source, "osm": source, "hotel_quote_sources": [
                {key: quote[key] for key in ("price_mode", "price_source", "price_retrieved_at_utc", "price_cache_age_seconds")}
                for quote in quotes], "sources": [OSM_SOURCE, HOTEL_SOURCE, INCIDENT_SOURCE,
                    f"Overpass retrieved {source['retrieved_at']} ({source['mode']}).",
                    f"DataSF boundaries retrieved {source['boundaries_retrieved_at']}.",
                    *quote_provenance(quotes)], "warnings": warnings}
