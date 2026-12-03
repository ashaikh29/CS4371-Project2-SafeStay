"""Task 2 - Monthly neighbourhood outlook: which areas had more reported incidents in a month.

    python -m safestay.task2_outlook                         # July and December
    python -m safestay.task2_outlook --month March --month 8

For the chosen month, averaged over 2022-2024 (figures from safestay.incidents):
  level           average incidents in that month, and share of the city's total
  seasonal change that average / the neighbourhood's average over all 36 months (>1 = rises)
  lists           top 5 by incidents, top 5 by seasonal increase, 5 with the fewest
Then the 15 list rows go to the main LLM as CSV text for a short traveler-friendly summary.
Every number in the summary is checked against those rows; the summary is shown only if it
passes (up to MAX_ATTEMPTS tries), otherwise the tables are shown alone.

Writes outputs/t2_outlook_<month>.csv (all neighbourhoods) and outputs/t2_summary_<month>.md.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone

import pandas as pd

from safestay import config, incidents, llm
from safestay.checks import CheckResult, check_text

LIST_SIZE = 5
# Neighbourhoods averaging fewer incidents than this per month are left out of the
# "largest seasonal increase" list: with so few reports, a handful more in one month
# makes the ratio jump (e.g. McLaren Park, about 14 a month). They stay in the other lists.
MIN_MONTHLY_AVG_FOR_SEASONAL = 20
MAX_ATTEMPTS = 3
MAX_WORDS = 220   # the prompt asks for 100-160 words; longer replies are retried
# Numbers the summary may use besides the data rows: the years covered, the list size,
# 1 (the seasonal-ratio threshold, as in "a ratio above 1") and 3 (three years, or the at
# most three neighbourhoods named per paragraph).
ALLOWED_EXTRA_NUMBERS = [config.FIRST_YEAR, 2023, config.LAST_YEAR, LIST_SIZE, 1, 3]

LIST_MOST = "most incidents"
LIST_RISE = "largest seasonal increase"
LIST_FEWEST = "fewest incidents"

LLM_COLUMNS = ["list", "rank", "neighbourhood", "avg_incidents", "avg_persons",
               "avg_property", "share_of_city_pct", "seasonal_ratio"]

SYSTEM_PROMPT = f"""You write short, traveler-friendly summaries of police incident data for \
San Francisco.

Rules you must follow:
1. Use only the numbers in the data the user gives you, copied exactly as written \
(same digits and decimals). Do not round, add, subtract, convert to percentages or \
compute any new number. If a number is not in the data, leave it out. Give each \
neighbourhood's figures right after its name, and never combine several neighbourhoods' \
figures in one phrase.
2. Talk about "reported incidents". Never call a place dangerous, unsafe, safe or \
crime-ridden, and do not tell people to avoid a neighbourhood.
3. Reported incidents are not the same as the risk to a visitor; you may say so.
4. Do not mention race, sex, age or any other group of people.
5. Write 100 to 160 words in plain prose (no tables, no headings), in three short \
paragraphs: the areas with the most reported incidents, the areas where incidents rise \
most in this month, and the quietest areas. In each paragraph name at most three \
neighbourhoods. For each one give avg_incidents, plus seasonal_ratio in the second \
paragraph. If a seasonal_ratio is 1.0 or below, say incidents do not rise there. Do not \
mention tables (they are shown separately).
6. Write years only as {config.FIRST_YEAR}-{config.LAST_YEAR}."""


@dataclass
class Outlook:
    month: str
    table: pd.DataFrame            # all neighbourhoods, with list membership
    lists: pd.DataFrame            # the 15 list rows (what the LLM sees)
    summary: str | None            # LLM summary, only if it passed the checks
    check: CheckResult | None
    attempts: list[dict] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------
def build_lists(outlook: pd.DataFrame) -> pd.DataFrame:
    """The three top-5 lists as one 15-row table (a neighbourhood can be in two lists)."""
    most = outlook.sort_values(["avg_incidents", "neighbourhood"],
                               ascending=[False, True]).head(LIST_SIZE)
    eligible = outlook[outlook["avg_incidents_all_months"] >= MIN_MONTHLY_AVG_FOR_SEASONAL]
    # Rank on the unrounded ratio: seasonal_ratio is rounded to 2 decimals, which creates
    # ties (several neighbourhoods at 1.00 in December) and can swap close neighbours.
    exact = incidents.exact_seasonal_ratio(outlook["month"].iloc[0])
    rise = (eligible.assign(_r=eligible["neighbourhood"].map(exact))
                    .sort_values(["_r", "neighbourhood"], ascending=[False, True])
                    .head(LIST_SIZE).drop(columns="_r"))
    fewest = outlook.sort_values(["avg_incidents", "neighbourhood"]).head(LIST_SIZE)

    parts = []
    for name, df in ((LIST_MOST, most), (LIST_RISE, rise), (LIST_FEWEST, fewest)):
        df = df.copy()
        df.insert(0, "list", name)
        df.insert(1, "rank", range(1, len(df) + 1))
        parts.append(df)
    return pd.concat(parts, ignore_index=True)


def build_table(outlook: pd.DataFrame, lists: pd.DataFrame) -> pd.DataFrame:
    """All neighbourhoods, plus which lists each one is in (for t2_outlook_<month>.csv)."""
    membership = (lists.groupby("neighbourhood")["list"]
                       .agg(lambda s: "; ".join(s)).rename("in_lists"))
    table = outlook.join(membership, on="neighbourhood")
    table["in_lists"] = table["in_lists"].fillna("")
    return table


# ---------------------------------------------------------------------------
# LLM summary with number check
# ---------------------------------------------------------------------------
def user_prompt(month: str, rows: pd.DataFrame, feedback: str | None) -> str:
    prompt = (
        f"Month: {month}. Figures are averages for {month} over "
        f"{config.FIRST_YEAR}-{config.LAST_YEAR}.\n"
        "Columns: list = which list the row is in; rank = position in that list; "
        "avg_incidents = average reported incidents in the month; avg_persons / "
        "avg_property = of which crimes against persons / against property; "
        "share_of_city_pct = share of the city's incidents that month (percent); "
        "seasonal_ratio = month average divided by the neighbourhood's average over all "
        "months (above 1 means incidents rise in this month).\n\n"
        f"Data (CSV):\n{rows[LLM_COLUMNS].to_csv(index=False)}\n"
        f"Write the summary for a traveler visiting San Francisco in {month}."
    )
    if feedback:
        prompt += (f"\n\nYour previous summary was rejected ({feedback}). Write it again "
                   "using only numbers copied exactly from the data, and follow every rule.")
    return prompt


def grounded_summary(month: str, rows: pd.DataFrame, *, cache_only: bool = False
                     ) -> tuple[str | None, CheckResult | None, list[dict]]:
    """Ask the LLM for a summary; return it only if it passes the number and wording checks."""
    attempts: list[dict] = []
    feedback = None
    last_check = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        reply = llm.chat(SYSTEM_PROMPT, user_prompt(month, rows[LLM_COLUMNS], feedback),
                         cache_only=cache_only)
        check = check_text(reply["text"], rows[LLM_COLUMNS], extra=ALLOWED_EXTRA_NUMBERS)
        n_words = len(reply["text"].split())
        if n_words > MAX_WORDS:
            check.other.append(f"too long ({n_words} words, limit {MAX_WORDS})")
            check.passed = False
        attempts.append({"attempt": attempt, "passed": check.passed,
                         "problems": check.problems(), "model": reply["model"],
                         "provider": reply["provider"],
                         "retrieved_at": reply["retrieved_at"],
                         "from_cache": reply["from_cache"], "text": reply["text"]})
        print(f"  LLM attempt {attempt}: {'passed' if check.passed else 'failed'} "
              f"({len(check.numbers_found)} numbers checked; problems: {check.problems()})"
              f"{' [cached]' if reply['from_cache'] else ''}")
        last_check = check
        if check.passed:
            return reply["text"], check, attempts
        feedback = check.problems()
    return None, last_check, attempts


def get_outlook(month, with_summary: bool = True) -> Outlook:
    """Everything Task 2 produces for one month (also used by the Task 5 assistant)."""
    month_name = incidents.month_outlook(month)["month"].iloc[0]
    outlook = incidents.month_outlook(month)
    lists = build_lists(outlook)
    table = build_table(outlook, lists)
    summary, check, attempts = (grounded_summary(month_name, lists) if with_summary
                                else (None, None, []))
    return Outlook(month_name, table, lists, summary, check, attempts)


# ---------------------------------------------------------------------------
# Output files
# ---------------------------------------------------------------------------
def md_table(df: pd.DataFrame) -> str:
    cols = list(df.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for _, r in df.iterrows():
        lines.append("| " + " | ".join(str(r[c]) for c in cols) + " |")
    return "\n".join(lines)


def write_outputs(o: Outlook) -> None:
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    slug = o.month.lower()
    o.table.to_csv(config.OUTPUT_DIR / f"t2_outlook_{slug}.csv", index=False)

    shown = ["rank", "neighbourhood", "avg_incidents", "avg_persons", "avg_property",
             "share_of_city_pct", "seasonal_ratio"]
    lines = [
        f"# Reported incidents in San Francisco in {o.month}",
        "",
        f"Averages for {o.month} over {config.FIRST_YEAR}–{config.LAST_YEAR}. "
        "Reported incidents are not the same as the risk to a visitor.",
        "",
        "## Summary",
        "",
    ]
    if o.summary:
        lines += [o.summary, "",
                  f"*Written by {o.attempts[-1]['model']} ({o.attempts[-1]['provider']}) "
                  f"from the 15 rows below; every number "
                  f"({len(o.check.numbers_found)}) was checked against them and the "
                  f"summary passed (attempt {len(o.attempts)} of {MAX_ATTEMPTS}).*"]
    elif o.attempts:
        lines += ["*No summary is shown: the LLM's text did not pass the checks "
                  f"after {len(o.attempts)} attempts ({o.check.problems()}). "
                  "The tables below are the result.*"]
    else:
        lines += ["*No LLM summary was requested (run with --no-llm). "
                  "The tables below are the result.*"]
    for name in (LIST_MOST, LIST_RISE, LIST_FEWEST):
        title = name.capitalize()
        if name == LIST_RISE:
            title += (f" (neighbourhoods averaging at least {MIN_MONTHLY_AVG_FOR_SEASONAL} "
                      "incidents a month)")
        lines += ["", f"## {title}", "",
                  md_table(o.lists[o.lists["list"] == name][shown])]
    lines += [
        "",
        "## Columns and sources",
        "",
        f"- `avg_incidents`: average reported incidents in {o.month}, "
        f"{config.FIRST_YEAR}–{config.LAST_YEAR}; `avg_persons` / `avg_property`: of which "
        "crimes against persons / property; `share_of_city_pct`: share of the city's "
        f"incidents in {o.month}; `seasonal_ratio`: {o.month} average ÷ average over all "
        "months (above 1 = more incidents than usual).",
        f"- Data: SFPD Incident Reports, DataSF ({config.INCIDENTS_URL}), processed in "
        "Task 1 (`outputs/neighbourhood_month.parquet`).",
    ]
    if o.attempts:
        a = o.attempts[-1]
        lines.append(f"- Summary: {a['model']} via {a['provider']}, temperature 0, "
                     f"response received {a['retrieved_at']}.")
    lines.append(f"- Generated {datetime.now(timezone.utc).isoformat(timespec='seconds')}.")
    (config.OUTPUT_DIR / f"t2_summary_{slug}.md").write_text("\n".join(lines) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--month", action="append",
                        help="month name or number; repeat for several (default: July, December)")
    parser.add_argument("--no-llm", action="store_true", help="write the tables only")
    args = parser.parse_args()

    for month in args.month or ["July", "December"]:
        print(f"Task 2 outlook for {month}")
        o = get_outlook(month, with_summary=not args.no_llm)
        write_outputs(o)
        slug = o.month.lower()
        print(f"  wrote outputs/t2_outlook_{slug}.csv and outputs/t2_summary_{slug}.md")


if __name__ == "__main__":
    main()
