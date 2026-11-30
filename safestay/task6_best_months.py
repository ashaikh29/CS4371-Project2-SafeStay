"""Task 6 - Best month to visit San Francisco: temperature plus reported incidents.

    python -m safestay.task6_best_months

Reads:
  data/city_temperature.csv            daily average temperatures 
  outputs/neighbourhood_month.parquet  Task 1 table, through safestay.incidents
Writes:
  outputs/t6_best_months.csv           one row per month: temperature, distance from 70 F,
                                       average incidents, scores, rank, top-3 flag
  outputs/t6_summary.txt               the scoring rule, the top three, and a weight check

Scoring rule:
  temp_score     = 1 - (distance - min distance) / (max distance - min distance)
  incident_score = 1 - (incidents - min incidents) / (max incidents - min incidents)
  score          = 0.6 * temp_score + 0.4 * incident_score
Both parts are scaled to 0 to 1 across the 12 months (1 = best month on that measure), so the
weights mean what they say even though degrees and incident counts use different units.
"""
from __future__ import annotations

import argparse
import calendar
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

import pandas as pd

from safestay import config, incidents

TEMPERATURE_CSV = config.DATA_ROOT / "data" / "city_temperature.csv"
TEMP_CITY, TEMP_STATE = "San Francisco", "California"
TEMP_FIRST_YEAR, TEMP_LAST_YEAR = 2020, 2024
COMFORT_F = 70.0
MISSING_TEMP = -99.0        # the dataset's marker for a day with no reading

W_TEMP, W_INCIDENTS = 0.6, 0.4
TOP_N = 3
DECIMALS = incidents.DECIMALS   # same rounding as every other incident figure
SCORE_DECIMALS = 3

OUT_CSV = config.OUTPUT_DIR / "t6_best_months.csv"
OUT_SUMMARY = config.OUTPUT_DIR / "t6_summary.txt"


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
@lru_cache(maxsize=1)
def load_daily_temperatures(path: Path = TEMPERATURE_CSV) -> pd.DataFrame:
    """San Francisco's daily readings for 2020-2024, with missing (-99) days removed."""
    if not Path(path).exists():
        raise FileNotFoundError(f"{path} not found. Copy city_temperature.csv "
                                "(Homework 2/4) into the data/ folder.")
    d = pd.read_csv(path, low_memory=False)
    d = d[(d["City"] == TEMP_CITY) & (d["State"] == TEMP_STATE)
          & d["Year"].between(TEMP_FIRST_YEAR, TEMP_LAST_YEAR)]
    d = d[d["AvgTemperature"] > MISSING_TEMP]
    if d.empty:
        raise ValueError(f"No {TEMP_CITY} readings for {TEMP_FIRST_YEAR}-{TEMP_LAST_YEAR} in {path}")
    return d


def monthly_temperatures(path: Path = TEMPERATURE_CSV) -> pd.DataFrame:
    """Per calendar month: average daily temperature over 2020-2024 and days used."""
    d = load_daily_temperatures(path)
    out = (d.groupby("Month")["AvgTemperature"].agg(["mean", "count"])
            .rename(columns={"mean": "avg_temp_f", "count": "temp_days"})
            .reset_index().rename(columns={"Month": "month"}))
    out["avg_temp_f"] = out["avg_temp_f"].round(DECIMALS)
    # Distance from the rounded average, so the two columns in the CSV agree exactly.
    out["temp_distance_from_70f"] = (out["avg_temp_f"] - COMFORT_F).abs().round(DECIMALS)
    return out


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------
def _closeness(values: pd.Series) -> pd.Series:
    """Min-max scaled so the smallest value scores 1 and the largest scores 0."""
    lo, hi = values.min(), values.max()
    if hi == lo:
        return pd.Series(1.0, index=values.index)
    return 1 - (values - lo) / (hi - lo)


def score_months(table: pd.DataFrame, w_temp: float = W_TEMP,
                 w_incidents: float = W_INCIDENTS) -> pd.DataFrame:
    """Add temp_score, incident_score, score and rank to a month table."""
    if abs(w_temp + w_incidents - 1) > 1e-9:
        raise ValueError("Weights must add up to 1")
    t = table.copy()
    t["temp_score"] = _closeness(t["temp_distance_from_70f"])
    t["incident_score"] = _closeness(t["avg_city_incidents"])
    t["score"] = w_temp * t["temp_score"] + w_incidents * t["incident_score"]
    t[["temp_score", "incident_score", "score"]] = (
        t[["temp_score", "incident_score", "score"]].round(SCORE_DECIMALS))
    # Ties: the warmer month first, then the one with fewer incidents.
    t = t.sort_values(["score", "temp_distance_from_70f", "avg_city_incidents"],
                      ascending=[False, True, True], ignore_index=True)
    t.insert(0, "rank", range(1, len(t) + 1))
    return t


@lru_cache(maxsize=4)
def _best_months_cached(w_temp: float, w_incidents: float) -> pd.DataFrame:
    temps = monthly_temperatures()
    inc = incidents.city_monthly_totals()[["month", "month_name", "avg_city_incidents"]]
    table = inc.merge(temps, on="month", how="inner", validate="one_to_one")
    if len(table) != 12:
        raise ValueError(f"Expected 12 months, got {len(table)}")
    table = score_months(table, w_temp, w_incidents)
    table["recommended"] = table["rank"] <= TOP_N
    cols = ["rank", "month", "month_name", "avg_temp_f", "temp_distance_from_70f",
            "avg_city_incidents", "temp_score", "incident_score", "score",
            "recommended", "temp_days"]
    return table[cols]


def best_months(w_temp: float = W_TEMP, w_incidents: float = W_INCIDENTS) -> pd.DataFrame:
    """All 12 months ranked, best first (Task 6; also used by the Task 5 assistant)."""
    return _best_months_cached(w_temp, w_incidents).copy()


def top_months(n: int = TOP_N) -> list[str]:
    """The names of the n best months, e.g. ['September', 'August', 'October']."""
    return best_months().head(n)["month_name"].tolist()


# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------
def weight_check() -> pd.DataFrame:
    """Top three under other weightings, to show how sensitive the answer is."""
    rows = []
    for wt in (1.0, 0.7, W_TEMP, 0.5, 0.0):
        top = best_months(round(wt, 2), round(1 - wt, 2)).head(TOP_N)["month_name"]
        rows.append({"w_temp": wt, "w_incidents": round(1 - wt, 2), "top_3": ", ".join(top)})
    return pd.DataFrame(rows)


def write_summary(table: pd.DataFrame, path: Path = OUT_SUMMARY) -> None:
    top = table[table["recommended"]]
    lines = [
        f"Task 6 summary - Best month to visit {config.CITY_NAME}",
        f"Generated: {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        "",
        "Sources:",
        f"  Temperature: {TEMPERATURE_CSV.name}, {TEMP_CITY}, daily averages "
        f"{TEMP_FIRST_YEAR}-{TEMP_LAST_YEAR} ({int(table['temp_days'].sum()):,} days; "
        f"days marked {MISSING_TEMP:g} removed)",
        f"  Incidents: neighbourhood_month.parquet (Task 1) via safestay.incidents, "
        f"city total per month averaged over {config.FIRST_YEAR}-{config.LAST_YEAR}",
        "",
        "Scoring rule:",
        f"  distance       = |average temperature - {COMFORT_F:g} F|",
        "  temp_score     = 1 - (distance - min) / (max - min)        over the 12 months",
        "  incident_score = 1 - (incidents - min) / (max - min)       over the 12 months",
        f"  score          = {W_TEMP} * temp_score + {W_INCIDENTS} * incident_score",
        "",
        "All months:",
        table.drop(columns=["temp_days"]).to_string(index=False),
        "",
        f"Recommended: " + ", ".join(
            f"{r.month_name} ({r.avg_temp_f} F, {r.avg_city_incidents:,.1f} incidents, "
            f"score {r.score})" for r in top.itertuples()),
        "",
        "Weight check (top three under other weightings):",
        weight_check().to_string(index=False),
    ]
    path.write_text("\n".join(lines) + "\n")


def main() -> None:
    argparse.ArgumentParser(description=__doc__,
                            formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    table = best_months()
    table.to_csv(OUT_CSV, index=False)
    write_summary(table)
    print(table.drop(columns=["temp_days"]).to_string(index=False))
    print(f"\nRecommended: {', '.join(top_months())}")
    print(f"Wrote {OUT_CSV} and {OUT_SUMMARY}")


if __name__ == "__main__":
    main()