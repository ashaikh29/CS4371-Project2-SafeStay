"""Search San Francisco hotel rates and compare nearby alternatives."""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests

from safestay import config, http_cache, incidents

XOTELO = "https://data.xotelo.com/api"
SF_LOCATION_KEY = "g60713"
BOUNDARIES_URL = "https://data.sf.gov/resource/j2bu-swwd.geojson"
SERPAPI_URL = "https://serpapi.com/search.json"
EARTH_RADIUS_KM = 6371.0088
NEARBY_RADIUS_KM = 2.0
CENT = Decimal("0.01")

# GeoJSON positions store longitude first. A polygon contains an exterior ring and any holes.
Ring = list[list[float]]
Polygon = list[Ring]
Boundaries = dict[str, list[Polygon]]


@dataclass(frozen=True)
class Hotel:
    hotel_id: str
    name: str
    latitude: float
    longitude: float
    neighbourhood: str


@dataclass(frozen=True)
class Stay:
    check_in: date
    nights: int
    guests: int

    @property
    def check_out(self) -> date:
        return self.check_in + timedelta(days=self.nights)


@dataclass(frozen=True)
class Offer:
    site: str
    nightly_usd: Decimal
    stay_total_usd: Decimal
    total_is_estimate: bool


@dataclass(frozen=True)
class HotelRates:
    hotel: Hotel
    source: str
    offers: tuple[Offer, ...] = ()
    retrieved_at: str | None = None
    mode: str | None = None
    warning: str | None = None

    @property
    def cheapest(self) -> Offer | None:
        # Offers are sorted by nightly rate, stay total and site name.
        return self.offers[0] if self.offers else None

    @property
    def status(self) -> str:
        if self.offers:
            return "quoted"
        return "no_quote" if self.retrieved_at else "unavailable"


class ServiceError(RuntimeError):
    """A request failed and there is no successful response in its cache."""


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        tmp.write(text)
    Path(tmp.name).replace(path)


def fetch_json(source: str, url: str, params: dict, *, cache_only: bool = False,
               refresh: bool = False, api_key: str | None = None, cache_group: str = "task4",
               read_timeout: int = 20) -> dict:
    """Reuse timestamped replies and fall back to the latest success on a refresh failure."""
    request_id = http_cache.cache_key(url, params)
    directory = config.CACHE_DIR / cache_group / source / request_id
    cached = sorted(directory.glob("*.json"), reverse=True)
    if cached and (cache_only or not refresh):
        return {**json.loads(cached[0].read_text(encoding="utf-8")), "mode": "cache"}
    if cache_only:
        raise ServiceError(f"{source}: no cached response for this request")
    if source == "serpapi" and not api_key:
        raise ServiceError("serpapi: set SERPAPI_API_KEY to make live requests")

    query = {**params, "api_key": api_key} if api_key else params
    http_cache._throttle(urlparse(url).netloc)
    try:
        response = requests.get(url, params=query, headers={
            "User-Agent": http_cache.USER_AGENT, "Accept": "application/json",
        }, timeout=(8, read_timeout), allow_redirects=False)
    except requests.RequestException as exc:
        error = f"{source}: {type(exc).__name__}"
    else:
        received = datetime.now(timezone.utc)
        response_text = response.text.replace(api_key, "[redacted]") if api_key else response.text
        try:
            data = json.loads(response_text)
        except ValueError:
            data = response_text
        record = {"url": url, "params": params, "retrieved_at": received.isoformat(),
                  "status_code": response.status_code, "data": data}
        filename = f"{received:%Y%m%dT%H%M%S%fZ}.json"
        if (200 <= response.status_code < 300 and isinstance(data, dict)
                and not data.get("error") and not data.get("remark")):
            write_text(directory / filename, json.dumps(record, ensure_ascii=False) + "\n")
            return {**record, "mode": "live"}
        write_text(directory / "errors" / filename, json.dumps(record, ensure_ascii=False) + "\n")
        error = f"{source}: HTTP {response.status_code}"
        if 200 <= response.status_code < 300:
            error += " returned an API error or invalid JSON"

    if cached:
        return {**json.loads(cached[0].read_text(encoding="utf-8")),
                "mode": "cache_after_error", "warning": error}
    raise ServiceError(error)


def load_boundaries(*, cache_only: bool = False, refresh: bool = False) -> tuple[Boundaries, dict]:
    record = fetch_json("datasf", BOUNDARIES_URL, {"$limit": 1000},
                        cache_only=cache_only, refresh=refresh)
    boundaries: Boundaries = {}
    for feature in record["data"].get("features", []):
        name = feature["properties"].get("nhood")
        geometry = feature.get("geometry")
        if not name or not geometry:
            continue
        if geometry["type"] == "Polygon":
            boundaries.setdefault(name, []).append(geometry["coordinates"])
        elif geometry["type"] == "MultiPolygon":
            boundaries.setdefault(name, []).extend(geometry["coordinates"])
    if not boundaries:
        raise ServiceError("datasf: the boundary response contained no neighbourhood polygons")
    return dict(sorted(boundaries.items())), record


def ring_location(lon: float, lat: float, ring: Ring) -> int:
    """Return 1 inside, 0 on an edge and -1 outside using a ray to the east."""
    inside = False
    x1, y1 = ring[-1][:2]
    for position in ring:
        x2, y2 = position[:2]
        dx, dy = x2 - x1, y2 - y1
        if (min(x1, x2) <= lon <= max(x1, x2)
                and min(y1, y2) <= lat <= max(y1, y2)
                and math.isclose((lon - x1) * dy, (lat - y1) * dx, abs_tol=1e-12)):
            return 0
        if (y1 > lat) != (y2 > lat) and lon < x1 + (lat - y1) * dx / dy:
            inside = not inside
        x1, y1 = x2, y2
    return 1 if inside else -1


def point_in_polygon(lon: float, lat: float, polygon: Polygon) -> bool:
    return (bool(polygon) and ring_location(lon, lat, polygon[0]) >= 0
            and all(ring_location(lon, lat, hole) <= 0 for hole in polygon[1:]))


def neighbourhood_at(latitude: float, longitude: float, boundaries: Boundaries) -> str | None:
    """Look up a WGS84 point. Shared boundaries use the first neighbourhood alphabetically."""
    for name in sorted(boundaries):
        if any(point_in_polygon(longitude, latitude, polygon) for polygon in boundaries[name]):
            return name
    return None


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = phi2 - phi1
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(min(1.0, a)))


def hotel_at(hotel_id: str, name: str, coords: dict, boundaries: Boundaries) -> Hotel | None:
    if not hotel_id or not name:
        return None
    try:
        latitude = float(coords["latitude"])
        longitude = float(coords["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        return None
    neighbourhood = neighbourhood_at(latitude, longitude, boundaries)
    if neighbourhood is None:
        return None
    return Hotel(hotel_id, name, latitude, longitude, neighbourhood)


def xotelo_hotels(boundaries: Boundaries, count: int, *, cache_only: bool = False,
                   refresh: bool = False) -> tuple[list[Hotel], list[str]]:
    hotels = {}
    warnings = []
    offset = 0
    while len(hotels) < count:
        params = {"location_key": SF_LOCATION_KEY, "limit": 100, "offset": offset}
        try:
            record = fetch_json("xotelo", f"{XOTELO}/list", params, cache_only=cache_only, refresh=refresh)
        except ServiceError as exc:
            if not hotels:
                raise
            warnings.append(str(exc))
            break
        if record.get("warning"):
            warnings.append(record["warning"])
        result = record["data"].get("result") or {}
        listings = result.get("list") or []
        for listing in listings:
            if listing.get("accommodation_type") != "Hotel":
                continue
            hotel = hotel_at(listing.get("key"), listing.get("name"), listing.get("geo"), boundaries)
            if hotel is not None:
                hotels[hotel.hotel_id] = hotel
            if len(hotels) == count:
                break
        offset += len(listings)
        if not listings or offset >= result.get("total_count", offset):
            break
    return list(hotels.values()), warnings


def xotelo_rate_record(hotel: Hotel, stay: Stay, *, cache_only: bool = False,
                       refresh: bool = False) -> dict:
    params = {"hotel_key": hotel.hotel_id, "chk_in": stay.check_in.isoformat(),
              "chk_out": stay.check_out.isoformat(), "adults": stay.guests, "rooms": 1,
              "currency": "USD"}
    return fetch_json("xotelo", f"{XOTELO}/rates", params, cache_only=cache_only, refresh=refresh)


def serpapi_stay_params(stay: Stay) -> dict:
    return {"engine": "google_hotels", "q": "hotels in San Francisco, California",
            "check_in_date": stay.check_in.isoformat(), "check_out_date": stay.check_out.isoformat(),
            "adults": stay.guests, "currency": "USD", "gl": "us", "hl": "en"}


def serpapi_hotels(boundaries: Boundaries, count: int, stay: Stay, *, api_key: str | None,
                   cache_only: bool = False, refresh: bool = False) -> tuple[list[Hotel], list[str]]:
    base = serpapi_stay_params(stay)
    hotels = {}
    warnings = []
    seen_tokens = set()
    params = base
    while len(hotels) < count:
        try:
            record = fetch_json("serpapi", SERPAPI_URL, params, api_key=api_key,
                                cache_only=cache_only, refresh=refresh)
        except ServiceError as exc:
            if not hotels:
                raise
            warnings.append(str(exc))
            break
        if record.get("warning"):
            warnings.append(record["warning"])
        data = record["data"]
        for listing in data.get("properties", []):
            if listing.get("type") != "hotel":
                continue
            hotel = hotel_at(listing.get("property_token"), listing.get("name"),
                             listing.get("gps_coordinates"), boundaries)
            if hotel is not None:
                hotels[hotel.hotel_id] = hotel
            if len(hotels) == count:
                break
        token = data.get("serpapi_pagination", {}).get("next_page_token")
        if not token or token in seen_tokens:
            break
        seen_tokens.add(token)
        params = {**base, "next_page_token": token}
    return list(hotels.values()), warnings


def money(value: object) -> Decimal | None:
    try:
        amount = Decimal(str(value))
        if amount.is_finite():
            rounded = amount.quantize(CENT, rounding=ROUND_HALF_UP)
            if rounded > 0:
                return rounded
    except InvalidOperation:
        pass
    return None


def xotelo_offers(data: dict, stay: Stay) -> list[Offer]:
    result = data.get("result") or {}
    if (result.get("chk_in") != stay.check_in.isoformat()
            or result.get("chk_out") != stay.check_out.isoformat()
            or result.get("currency", "USD") != "USD"
            or not isinstance(result.get("rates"), list)):
        raise ServiceError("xotelo: the rate response did not match the requested stay")
    offers = []
    for rate in result["rates"]:
        name = rate.get("name") or rate.get("code")
        nightly = money(rate.get("rate"))
        if name and nightly is not None:
            offers.append(Offer(name, nightly, nightly * stay.nights, True))
    return offers


def serpapi_offers(data: dict, stay: Stay) -> list[Offer]:
    offers = []
    for price in data.get("prices") or []:
        site = price.get("source")
        nightly_amounts = price.get("rate_per_night") or {}
        total_amounts = price.get("total_rate") or {}
        for field in ("extracted_display_price", "extracted_lowest"):
            nightly = money(nightly_amounts.get(field))
            if site and nightly is not None:
                total = money(total_amounts.get(field))
                offers.append(Offer(site, nightly, total or nightly * stay.nights, total is None))
                break
    return offers


def cheapest_per_site(offers: list[Offer]) -> tuple[Offer, ...]:
    per_site = {}
    for offer in sorted(offers, key=lambda item: (item.nightly_usd, item.stay_total_usd, item.site)):
        per_site.setdefault(offer.site.casefold(), offer)
    return tuple(per_site.values())


def collect_rates(hotels: list[Hotel], stay: Stay, source: str, *, api_key: str | None = None,
                  cache_only: bool = False, refresh: bool = False) -> list[HotelRates]:
    results = []
    failures = 0
    network_paused = cache_only
    for hotel in hotels:
        try:
            if source == "xotelo":
                record = xotelo_rate_record(hotel, stay, cache_only=network_paused, refresh=refresh)
                offers = xotelo_offers(record["data"], stay)
            else:
                params = {**serpapi_stay_params(stay), "property_token": hotel.hotel_id}
                record = fetch_json("serpapi", SERPAPI_URL, params, api_key=api_key,
                                    cache_only=network_paused, refresh=refresh)
                offers = serpapi_offers(record["data"], stay)
            results.append(HotelRates(hotel, source, cheapest_per_site(offers),
                                      record["retrieved_at"], record["mode"], record.get("warning")))
            if record["mode"] == "live":
                failures = 0
            elif record["mode"] == "cache_after_error":
                failures += 1
        except ServiceError as exc:
            results.append(HotelRates(hotel, source, warning=str(exc)))
            failures += 1
        # Continue checking cached rates but stop sending repeated requests to an unhealthy service.
        if failures >= 3:
            network_paused = True
    return results


def search_hotels(stay: Stay, *, limit: int = 50, cache_only: bool = False,
                  refresh: bool = False) -> tuple[list[HotelRates], list[str]]:
    """Find rates for one room and a party of adults. Return results and service notices."""
    boundaries, record = load_boundaries(cache_only=cache_only, refresh=refresh)
    warnings = [record["warning"]] if record.get("warning") else []
    primary = []
    try:
        hotels, notices = xotelo_hotels(boundaries, limit, cache_only=cache_only, refresh=refresh)
        warnings.extend(notices)
        primary = collect_rates(hotels, stay, "xotelo", cache_only=cache_only, refresh=refresh)
        if any(item.cheapest for item in primary):
            return primary, warnings
        warnings.append("Xotelo returned no site quotes for this stay.")
        warnings.extend(dict.fromkeys(item.warning for item in primary if item.warning))
    except ServiceError as exc:
        warnings.append(str(exc))

    api_key = os.environ.get("SERPAPI_API_KEY")
    try:
        hotels, notices = serpapi_hotels(boundaries, limit, stay, api_key=api_key,
                                        cache_only=cache_only, refresh=refresh)
        warnings.extend(notices)
        backup = collect_rates(hotels, stay, "serpapi", api_key=api_key,
                               cache_only=cache_only, refresh=refresh)
        if any(item.cheapest for item in backup):
            warnings.append("Using the SerpApi Google Hotels backup.")
            return backup, warnings
        warnings.append("SerpApi returned no site quotes for this stay.")
        warnings.extend(dict.fromkeys(item.warning for item in backup if item.warning))
        if not primary and backup:
            return backup, warnings
    except ServiceError as exc:
        warnings.append(str(exc))
    if not primary:
        raise ServiceError(" ".join(warnings))
    return primary, warnings


def incident_top_five(month: int) -> list[str]:
    outlook = incidents.month_outlook(month)
    return (outlook.sort_values(["avg_incidents", "neighbourhood"], ascending=[False, True])
            .head(5)["neighbourhood"].tolist())


def price_order(item: HotelRates) -> tuple:
    price = item.cheapest.nightly_usd if item.cheapest else Decimal("Infinity")
    return price, item.hotel.name.casefold(), item.hotel.hotel_id


def cheapest_within_budget(hotels: list[HotelRates], budget: Decimal,
                           excluded: set[str] | None = None) -> HotelRates | None:
    excluded = excluded or set()
    return min((item for item in hotels if item.cheapest and item.cheapest.nightly_usd <= budget
                and item.hotel.neighbourhood not in excluded), key=price_order, default=None)


def nearby_hotels(selected: Hotel, hotels: list[HotelRates],
                  radius_km: float = NEARBY_RADIUS_KM) -> list[tuple[HotelRates, float]]:
    alternatives = []
    for item in hotels:
        hotel = item.hotel
        if hotel.hotel_id == selected.hotel_id:
            continue
        distance = haversine_km(selected.latitude, selected.longitude, hotel.latitude, hotel.longitude)
        if distance <= radius_km:
            alternatives.append((item, distance))
    return sorted(alternatives, key=lambda pair: (price_order(pair[0]), pair[1]))


def selected_hotels(names: list[str], hotels: list[HotelRates]) -> list[Hotel]:
    if not names:
        return [item.hotel for item in sorted(hotels, key=price_order)[:2]]
    selected = {}
    for name in names:
        matches = [item.hotel for item in hotels
                   if name == item.hotel.hotel_id or name.casefold() == item.hotel.name.casefold()]
        if len(matches) != 1:
            raise ValueError(f"{name!r} matches {len(matches)} retrieved hotels. Use a unique hotel ID.")
        selected[matches[0].hotel_id] = matches[0]
    return list(selected.values())


def quote_fields(item: HotelRates, now: datetime) -> dict:
    offer = item.cheapest
    age = None
    if item.retrieved_at and item.mode in ("cache", "cache_after_error"):
        age = max(0, int((now - datetime.fromisoformat(item.retrieved_at)).total_seconds()))
    return {"cheapest_site": offer.site if offer else None,
            "cheapest_nightly_usd": offer.nightly_usd if offer else None,
            "stay_total_usd": offer.stay_total_usd if offer else None,
            "stay_total_is_estimate": offer.total_is_estimate if offer else None,
            "price_source": item.source, "price_status": item.status, "price_mode": item.mode,
            "price_retrieved_at_utc": item.retrieved_at, "price_cache_age_seconds": age,
            "service_warning": item.warning}


def write_csv(path: Path, fields: list[str], rows: list[dict]) -> None:
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    write_text(path, buffer.getvalue())


QUOTE_FIELDS = [
    "cheapest_site", "cheapest_nightly_usd", "stay_total_usd", "stay_total_is_estimate",
    "price_source", "price_status", "price_mode", "price_retrieved_at_utc",
    "price_cache_age_seconds", "service_warning",
]
STAY_FIELDS = ["city", "check_in", "check_out", "nights", "guests", "nightly_budget_usd", "currency"]


def write_outputs(hotels: list[HotelRates], selections: list[Hotel], stay: Stay, budget: Decimal,
                  top_five: set[str], cheapest: HotelRates | None,
                  cheapest_outside: HotelRates | None) -> None:
    now = datetime.now(timezone.utc)
    stay_fields = {"city": config.CITY_NAME, "check_in": stay.check_in, "check_out": stay.check_out,
                   "nights": stay.nights, "guests": stay.guests, "nightly_budget_usd": budget,
                   "currency": "USD"}
    sites = sorted({offer.site for item in hotels for offer in item.offers}, key=str.casefold)
    hotel_rows = []
    for item in sorted(hotels, key=price_order):
        hotel = item.hotel
        hotel_rows.append({
            **stay_fields, "hotel_id": hotel.hotel_id, "hotel": hotel.name,
            "latitude": hotel.latitude, "longitude": hotel.longitude,
            "neighbourhood": hotel.neighbourhood,
            **quote_fields(item, now),
            "within_nightly_budget": bool(item.cheapest and item.cheapest.nightly_usd <= budget),
            "in_monthly_incident_top_5": hotel.neighbourhood in top_five,
            "cheapest_within_budget": item == cheapest,
            "cheapest_within_budget_outside_top_5": item == cheapest_outside,
            **{f"nightly_usd ({offer.site})": offer.nightly_usd for offer in item.offers},
        })
    write_csv(config.OUTPUT_DIR / "t4_hotels.csv", [
        *STAY_FIELDS, "hotel_id", "hotel", "latitude", "longitude", "neighbourhood",
        *QUOTE_FIELDS, "within_nightly_budget", "in_monthly_incident_top_5",
        "cheapest_within_budget", "cheapest_within_budget_outside_top_5",
        *(f"nightly_usd ({site})" for site in sites),
    ], hotel_rows)

    nearby_rows = []
    for selected in selections:
        for item, distance in nearby_hotels(selected, hotels):
            nearby_rows.append({
                **stay_fields, "selected_hotel_id": selected.hotel_id, "selected_hotel": selected.name,
                "selected_neighbourhood": selected.neighbourhood, "hotel_id": item.hotel.hotel_id,
                "hotel": item.hotel.name, "neighbourhood": item.hotel.neighbourhood,
                "distance_km": round(distance, 3), **quote_fields(item, now),
            })
    write_csv(config.OUTPUT_DIR / "t4_nearby.csv", [
        *STAY_FIELDS, "selected_hotel_id", "selected_hotel", "selected_neighbourhood", "hotel_id",
        "hotel", "neighbourhood", "distance_km", *QUOTE_FIELDS,
    ], nearby_rows)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--city", default=config.CITY_NAME)
    parser.add_argument("--check-in", type=date.fromisoformat, required=True, metavar="YYYY-MM-DD")
    parser.add_argument("--nights", type=int, default=3)
    parser.add_argument("--guests", type=int, default=2, help="Number of adults in one room.")
    parser.add_argument("--budget", type=money, default=Decimal("180.00"), metavar="USD")
    parser.add_argument("--limit", type=int, default=50, help="Number of hotels to compare.")
    parser.add_argument("--nearby", action="append", default=[], metavar="HOTEL",
                        help="Hotel ID or exact name. Repeat to select multiple hotels.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--cache-only", action="store_true", help="Use saved responses offline.")
    mode.add_argument("--refresh", action="store_true", help="Fetch new quotes, with cached fallback.")
    args = parser.parse_args()

    if args.city.strip().casefold() != config.CITY_NAME.casefold():
        parser.error(f"Task 4 covers {config.CITY_NAME}.")
    if args.nights < 1 or not 1 <= args.guests <= 32 or args.budget is None or args.limit < 1:
        parser.error("Use positive nights, nightly budget and hotel limit, and 1–32 adults.")
    today = datetime.now(ZoneInfo("America/Los_Angeles")).date()
    if not args.cache_only and not today < args.check_in <= today + timedelta(days=335):
        parser.error("Live check-in must be in the future and within about 11 months.")
    stay = Stay(args.check_in, args.nights, args.guests)
    try:
        stay.check_out
    except OverflowError:
        parser.error("The requested number of nights puts check-out outside the supported dates.")

    try:
        top_five = incident_top_five(stay.check_in.month)
        hotels, warnings = search_hotels(stay, limit=args.limit, cache_only=args.cache_only,
                                         refresh=args.refresh)
        selections = selected_hotels(args.nearby, hotels)
    except (ServiceError, FileNotFoundError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except ValueError as exc:
        parser.error(str(exc))

    rate_warnings = Counter(item.warning for item in hotels if item.warning)
    for warning in dict.fromkeys(warnings):
        print(warning, file=sys.stderr)
    for warning, count in rate_warnings.items():
        if warning not in warnings:
            print(f"{warning} ({count} hotels)", file=sys.stderr)
    if len(hotels) < args.limit:
        print(f"Retrieved {len(hotels)} of {args.limit} requested hotels.", file=sys.stderr)
    priced = sum(item.cheapest is not None for item in hotels)
    print(f"{len(hotels)} hotels, {priced} with site quotes.")
    print("Neighbourhoods with the five highest monthly reported-incident averages: "
          + ", ".join(top_five))

    cheapest = cheapest_within_budget(hotels, args.budget)
    cheapest_outside = cheapest_within_budget(hotels, args.budget, set(top_five))
    for label, item in (("Cheapest within budget", cheapest),
                        ("Cheapest within budget outside those five neighbourhoods", cheapest_outside)):
        if item is None:
            print(f"{label}: no qualifying quote.")
        else:
            offer = item.cheapest
            quote = quote_fields(item, datetime.now(timezone.utc))
            age = (f", cached {quote['price_cache_age_seconds']} seconds ago"
                   if quote["price_cache_age_seconds"] is not None else "")
            print(f"{label}: {item.hotel.name} in {item.hotel.neighbourhood}, "
                  f"${offer.nightly_usd}/night via {offer.site} "
                  f"({item.source}, retrieved {item.retrieved_at}{age}).")
    write_outputs(hotels, selections, stay, args.budget, set(top_five), cheapest, cheapest_outside)
    return int(priced == 0)


if __name__ == "__main__":
    raise SystemExit(main())
