"""The minimal browser interface for the SafeStay demo."""
from __future__ import annotations

import calendar
import sys
from datetime import timedelta
from pathlib import Path

import pandas as pd
import streamlit as st

# Streamlit's CLI adds the script directory, while the task package is in the repository root.
if str(Path(__file__).resolve().parents[1]) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from safestay import task4
from server import assistant, services as svc
from server import demo_pages


def show_answer(answer: dict) -> None:
    st.markdown(answer["message"])
    if source := answer.get("summary_source"):
        st.caption(f"Checked summary from {source['model']} via {source['provider']}, retrieved {source['retrieved_at']}.")
    for warning in answer.get("warnings", []):
        st.warning(warning)
    for result in answer.get("tables", []):
        st.markdown(f"**{result['title']}**")
        if result["rows"]:
            st.dataframe(result["rows"], hide_index=True)
        else:
            st.caption("No matching rows were available.")
        st.caption(" ".join(result["sources"]))


def chat_page() -> None:
    if st.button("New conversation"):
        st.session_state.chat_history = []
        st.session_state.trip = {}
    history = st.session_state.setdefault("chat_history", [])
    for message, answer in history:
        with st.chat_message("user"):
            st.text(message)
        with st.chat_message("assistant"):
            show_answer(answer)
    if message := st.chat_input("Ask about a San Francisco trip"):
        with st.chat_message("user"):
            st.text(message)
        with st.chat_message("assistant"):
            with st.spinner("Checking trip details and project data…"):
                try:
                    answer = assistant.chat({"message": message, "state": st.session_state.get("trip", {})})
                except svc.InputError as exc:
                    answer = {"message": str(exc), "state": st.session_state.get("trip", {})}
            show_answer(answer)
        st.session_state.trip = answer["state"]
        history.append((message, answer))


def show_map(result: dict) -> None:
    stay = result["stay"]
    label = "Reference hotel sample" if result["uses_reference_hotel_sample"] else "Hotel quote dates"
    st.caption(f"{label} from {stay['check_in']} through {stay['check_out']}. Hotel markers show quotes within the nightly budget.")
    for warning in result["warnings"]:
        st.warning(warning)
    locations = [{"latitude": row["latitude"], "longitude": row["longitude"], "color": "#007DA5"}
                 for row in result["map_hotels"]]
    locations.extend({"latitude": row["latitude"], "longitude": row["longitude"], "color": "#C15029"}
                     for row in result["attractions"])
    st.caption("Blue hotels · Orange attractions")
    st.map(pd.DataFrame(locations), color="color", size=35)
    sources = " ".join(result["sources"])
    st.caption(sources)
    if result["summary"]:
        st.markdown(result["summary"])
        st.caption(result["summary_source"])
    st.subheader(f"Top places in {result['month']}")
    place_keys = ("rank", "attraction", "category", "neighbourhood", "avg_reported_incidents", "hotels_within_1km",
                  "cheapest_nearby_hotel", "cheapest_nightly_usd", "price_source", "price_mode",
                  "price_retrieved_at_utc", "price_cache_age_seconds")
    st.dataframe(pd.DataFrame(result["top_attractions"])[list(place_keys)], hide_index=True)
    st.caption(sources)
    st.subheader(f"Top neighbourhoods in {result['month']}")
    st.dataframe(result["top_neighbourhoods"], hide_index=True)
    st.caption(sources)
    with st.expander("Hotel quote sources and retrieval times"):
        st.dataframe(result["hotel_quote_sources"], hide_index=True)
        st.caption(svc.HOTEL_SOURCE)
        if result["map_hotels"]:
            st.dataframe(result["map_hotels"], hide_index=True)
            st.caption(svc.HOTEL_SOURCE)


def map_page() -> None:
    use_sample = st.toggle("Use saved hotel sample", value=True)
    with st.form("map-filters"):
        month = st.selectbox("Month", list(calendar.month_name)[1:], index=11)
        budget = st.number_input("Nightly budget (USD)", min_value=0.01, value=float(svc.SAMPLE_BUDGET), step=5.0)
        if not use_sample:
            check_in = st.date_input("Check-in", value=svc.today_in_city() + timedelta(days=7),
                                     min_value=svc.today_in_city() + timedelta(days=1),
                                     max_value=svc.today_in_city() + timedelta(days=335))
            nights = st.number_input("Nights", min_value=1, max_value=365, value=3)
            guests = st.number_input("Adults", min_value=1, max_value=32, value=2)
            refresh = st.checkbox("Refresh hotel quotes")
        submitted = st.form_submit_button("Show map")
    if submitted:
        with st.spinner("Loading hotels and ranking attractions…"):
            try:
                if use_sample:
                    query = svc.HotelQuery(svc.SAMPLE_STAY, svc.budget_value(budget), mode="cache-only")
                else:
                    query = svc.hotel_query({"check_in": check_in.isoformat(), "nights": nights, "guests": guests,
                                             "max_price_per_night": budget, "mode": "refresh" if refresh else "cache-first"})
                st.session_state.map_result = svc.attractions(svc.month_value(month), query, use_reference=use_sample)
            except (svc.InputError, task4.ServiceError, OSError) as exc:
                st.error(f"The map could not load. {exc}" if not isinstance(exc, OSError)
                         else "The map data is missing. Check the project outputs and cache.")
    if result := st.session_state.get("map_result"):
        show_map(result)


st.set_page_config(page_title="SafeStay", layout="wide")
st.title("SafeStay · San Francisco")
st.navigation([
    st.Page(chat_page, title="Chat", default=True),
    st.Page(map_page, title="Map", url_path="map"),
    st.Page(demo_pages.outlook_page, title="Outlook", url_path="outlook"),
    st.Page(demo_pages.hotels_page, title="Hotels", url_path="hotels"),
    st.Page(demo_pages.best_months_page, title="Best months", url_path="best-months"),
    st.Page(demo_pages.llm_check_page, title="LLM check", url_path="llm-check"),
], position="top").run()


