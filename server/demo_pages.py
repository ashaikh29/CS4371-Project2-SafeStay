"""Extra Streamlit pages for the live demo: Task 2 outlook, Task 4 hotel search with
nearby alternatives (live vs cached), Task 6 best months and the Task 3 LLM check.

They call the same backend functions as the chat and map pages (server/services.py),
so every number comes from the project data or a saved/live API response.
"""
from __future__ import annotations

import calendar
import json
from datetime import timedelta

import pandas as pd
import streamlit as st

from safestay import config, task4
from server import services as svc

MONTHS = list(calendar.month_name)[1:]


# ---- helpers ---------------------------------------------------------------
def plain(value):
    """Decimals/dates -> JSON-safe floats/strings so st.dataframe renders cleanly."""
    return json.loads(json.dumps(value, default=svc.json_value))


def age_text(seconds) -> str:
    if seconds is None:
        return "live (just retrieved)"
    seconds = int(seconds)
    if seconds < 3600:
        return f"{seconds // 60} min old"
    if seconds < 172800:
        return f"{seconds / 3600:.1f} h old"
    return f"{seconds / 86400:.0f} days old"


def price_label(row: dict) -> str:
    mode = row.get("price_mode") or "n/a"
    kind = "live" if mode == "live" else "cached"
    return f"{kind}, {age_text(row.get('price_cache_age_seconds'))}"


def show_sources(result: dict) -> None:
    for warning in result.get("warnings", []):
        st.warning(warning)
    st.caption("Sources: " + " ".join(result.get("sources", [])))


# ---- Task 2 ----------------------------------------------------------------
def outlook_page() -> None:
    st.header("Monthly neighbourhood outlook (Task 2)")
    month = st.selectbox("Month", MONTHS, index=6, key="t2_month")
    if st.button("Show outlook", key="t2_go"):
        with st.spinner("Building the outlook…"):
            st.session_state.t2 = plain(svc.outlook(svc.month_value(month)))
    result = st.session_state.get("t2")
    if not result:
        return
    if result["summary"]:
        st.markdown(result["summary"])
        src = result["summary_source"]
        st.caption(f"Checked summary from {src['model']} via {src['provider']}, retrieved {src['retrieved_at']}.")
    cols = ["rank", "neighbourhood", "avg_incidents", "avg_persons", "avg_property",
            "share_of_city_pct", "seasonal_ratio"]
    lists = pd.DataFrame(result["lists"])
    for name in ("most incidents", "largest seasonal increase", "fewest incidents"):
        st.subheader(f"{result['month']} · {name}")
        st.dataframe(lists[lists["list"] == name][cols], hide_index=True)
    st.caption("Reported incidents are not the same as risk to a visitor.")
    show_sources(result)


# ---- Task 4 ----------------------------------------------------------------
def hotel_rows(rows: list[dict]) -> pd.DataFrame:
    out = []
    for row in rows:
        item = {"hotel": row.get("hotel"), "neighbourhood": row.get("neighbourhood")}
        if "distance_km" in row:
            item["distance_km"] = row["distance_km"]
        item.update({"cheapest_site": row.get("cheapest_site"),
                     "cheapest_nightly_usd": row.get("cheapest_nightly_usd"),
                     "stay_total_usd": row.get("stay_total_usd"),
                     "price": price_label(row),
                     "retrieved_at_utc": row.get("price_retrieved_at_utc")})
        item.update({f"{site} (USD/night)": price for site, price in (row.get("nightly_prices_usd") or {}).items()})
        out.append(item)
    return pd.DataFrame(out)


def run_hotel_search(form: dict, mode: str, nearby: list[str] | None = None) -> dict:
    query = svc.hotel_query({**form, "mode": mode, "nearby": nearby or []})
    return plain(svc.hotels(query))


def hotels_page() -> None:
    st.header("Hotel search and nearby alternatives (Task 4)")
    today = svc.today_in_city()
    with st.form("t4_form"):
        c1, c2, c3, c4, c5 = st.columns(5)
        check_in = c1.date_input("Check-in", value=today + timedelta(days=10),
                                 min_value=today + timedelta(days=1), max_value=today + timedelta(days=335))
        nights = c2.number_input("Nights", min_value=1, max_value=30, value=3, step=1)
        guests = c3.number_input("Adults", min_value=1, max_value=32, value=2, step=1)
        budget = c4.number_input("Budget / night (USD)", min_value=10, max_value=5000, value=180, step=5)
        limit = c5.number_input("Hotels", min_value=1, max_value=50, value=20, step=1,
                                help="Use about 20 for a live search so it finishes in about a minute.")
        mode_label = st.radio("Prices", ["Live (call the hotel API)", "Cache only (saved responses)"],
                              horizontal=True)
        submitted = st.form_submit_button("Search hotels")
    form = {"check_in": check_in.isoformat(), "nights": int(nights), "guests": int(guests),
            "max_price_per_night": float(budget), "limit": int(limit)}
    if submitted:
        mode = "refresh" if mode_label.startswith("Live") else "cache-only"
        try:
            with st.spinner("Searching hotels…" if mode == "refresh" else "Loading saved quotes…"):
                st.session_state.t4 = run_hotel_search(form, mode)
                st.session_state.t4_form = form
                st.session_state.pop("t4_nearby", None)
        except svc.InputError as exc:
            st.error(str(exc))
        except (task4.ServiceError, OSError) as exc:
            st.error(f"Hotel prices are unavailable and no matching cache exists. {exc}")

    result = st.session_state.get("t4")
    if not result:
        return
    stay = result["stay"]
    st.caption(f"Stay {stay['check_in']} → {stay['check_out']}, {stay['guests']} adults, "
               f"budget ${stay['nightly_budget_usd']:.0f}/night. Prices are quotes for one room.")

    c1, c2 = st.columns(2)
    for col, key, title in ((c1, "cheapest_within_budget", "Cheapest within budget"),
                            (c2, "cheapest_within_budget_outside_top_5",
                             "Cheapest within budget outside the 5 highest-incident areas")):
        pick = result.get(key)
        with col:
            st.subheader(title)
            if pick:
                st.metric(pick["hotel"], f"${pick['cheapest_nightly_usd']:.0f}/night",
                          f"{pick['cheapest_site']} · {pick['neighbourhood']}", delta_color="off")
                st.caption(f"Price {price_label(pick)}, retrieved {pick['price_retrieved_at_utc']} UTC.")
            else:
                st.info("No hotel within the budget.")

    st.subheader("All hotels, prices by booking site")
    st.dataframe(hotel_rows(result["hotels"]), hide_index=True)
    show_sources(result)

    st.subheader("Nearby alternatives (within 2 km)")
    names = [row["hotel"] for row in result["hotels"]]
    chosen = st.selectbox("Pick a hotel", names, key="t4_pick")
    if st.button("Show nearby hotels"):
        try:
            with st.spinner("Finding hotels within 2 km…"):
                # Reuse the quotes just saved instead of calling the API again.
                nearby = run_hotel_search(st.session_state.t4_form, "cache-first", [chosen])["nearby"]
                st.session_state.t4_nearby = nearby[0] if nearby else None
        except (svc.InputError, task4.ServiceError, OSError) as exc:
            st.error(str(exc))
    group = st.session_state.get("t4_nearby")
    if group:
        st.caption(f"Around {group['selected_hotel']} ({group['selected_neighbourhood']}), cheapest first. "
                   "Distances by the haversine formula.")
        if group["alternatives"]:
            st.dataframe(hotel_rows(group["alternatives"]), hide_index=True)
        else:
            st.info("No other hotels within 2 km.")


# ---- Task 6 ----------------------------------------------------------------
@st.cache_data(show_spinner=False)
def cached_best_months() -> dict:
    return plain(svc.best_months())


def best_months_page() -> None:
    st.header("Best month to visit (Task 6)")
    result = cached_best_months()
    top = [row["month_name"] for row in result["recommended"]]
    st.success("Recommended: " + ", ".join(top))
    w = result["weights"]
    st.caption(f"Score weights: temperature {w['temperature']}, incidents {w['incidents']}; "
               f"comfortable temperature {result['comfortable_temperature_f']} °F.")
    st.dataframe(pd.DataFrame(result["months"]), hide_index=True)
    st.caption("Sources: " + " ".join(result["sources"]))


# ---- Task 3 ----------------------------------------------------------------
def llm_check_page() -> None:
    st.header("LLM estimates vs the real data (Task 3)")
    out = config.OUTPUT_DIR
    metrics, comparison = out / "t3_metrics.txt", out / "t3_comparison.csv"
    if metrics.exists():
        st.code(metrics.read_text(encoding="utf-8"), language=None)
    else:
        st.info(f"{metrics.name} not found in {out}.")
    if comparison.exists():
        st.dataframe(pd.read_csv(comparison), hide_index=True)
        st.caption("LLM numbers are LLM estimates; real figures are SFPD incident reports 2022–2024 (Task 1).")
    else:
        st.info(f"{comparison.name} not found in {out}.")