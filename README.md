# SafeStay: CS4371 Group Project 2 (San Francisco)

An LLM-assisted trip planner for San Francisco built on open city data. This README covers setup
and **Task 1 (incident data pipeline with Spark)**. Later tasks will be added here as they are built.

## 1. Install

You need Python 3.9 or newer and Java 17 (PySpark runs on the JVM).

```bash
java -version          # should print 17.x; on macOS: brew install openjdk@17
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## 2. Environment variables

API keys are read only from environment variables. Copy the template and fill it in:

```bash
cp .env.example .env
```

| Variable | Needed for | Notes |
|---|---|---|
| `SOCRATA_APP_TOKEN` | Task 1 | Free. Sign in at data.sf.gov, then *Developer Settings → Create New App Token*. Without it, downloads may be throttled. |
| `SPARK_DRIVER_MEMORY` | Task 1 | Optional, default `4g`. |
| `GROQ_API_KEY` | Tasks 2, 3, 5, 8 | Free key from console.groq.com. Main LLM: `openai/gpt-oss-120b`. |
| `SAFESTAY_LLM_PROVIDER` | Task 2 | Optional. `groq` (default) or `openrouter` (backup if Groq is down; needs `OPENROUTER_API_KEY`). Task 8 currently calls Groq directly. |
| `GEMINI_API_KEY` | Task 3 | Key for new Gemini comparison requests. Cached results can be reused without it. |
| `OPENROUTER_API_KEY` | Task 2 backup | Optional key if using OpenRouter as the backup provider. |
| `SERPAPI_API_KEY` | Task 4 backup | Optional key for the SerpApi hotel-price fallback. |

`.env` is git-ignored; only `.env.example` (empty values) is committed. The code loads
`.env` itself, and variables already set in your shell take precedence.

## 3. Task 1: incident data pipeline

```bash
python -m safestay.task1_ingest      # download 2022–2024 incidents → data/raw/incidents.parquet
python -m safestay.task1_pipeline    # clean, classify, summarise → outputs/
```

For a quick test, `python -m safestay.task1_ingest --max-pages 1` fetches only the first
50,000 rows. The full download is about 374,000 rows and takes about a minute.

**Source:** San Francisco Police Department Incident Reports (2018 to present), DataSF,
`https://data.sf.gov/resource/wg3w-h783.json`. Neighbourhoods are the 41 *Analysis
Neighborhoods* (`analysis_neighborhood`), and dates come from `incident_datetime`.

**Ingest** (`safestay/task1_ingest.py`)
- Queries the date range 2022‑01‑01 to 2024‑12‑31, paging with `$limit` (50,000) and `$offset`,
  ordered by `:id` so paging is stable.
- Downloads only the columns listed in `INCIDENT_FIELDS` in `safestay/config.py`.
- Every page is cached in `cache/socrata/sanfrancisco/…/page_NNNNN.json` with its `retrieved_at`
  time. A re-run reuses cached pages and downloads only missing ones. Calls are at least
  1 second apart, and failed calls are retried with backoff.
- Spark combines the pages into `data/raw/incidents.parquet`.

**Pipeline** (`safestay/task1_pipeline.py`), all in Spark
1. Remove duplicate reports: the same `row_id` more than once, or identical rows.
2. Remove rows with no parseable date, and rows dated outside 2022–2024.
3. Remove rows with no `analysis_neighborhood`.
4. Remove rows with missing, zero or out-of-range coordinates.
5. Keep only incidents inside San Francisco: inside the city's bounding box, and not marked
   `police_district = 'Out of SF'` by the SFPD.
6. Add `category`: *crimes against persons*, *crimes against property*, or *other*.
7. Aggregate to one row per neighbourhood, year and month, with totals per category and the
   three most common incident categories. Months with no incidents are included as zeros, so
   averages in later tasks are correct.

**Outputs** (in `outputs/`)

| File | Contents |
|---|---|
| `neighbourhood_month.parquet` | `neighbourhood, year, month, total_incidents, incidents_persons, incidents_property, incidents_other, top_offence_1..3, top_offence_1..3_count` |
| `t1_summary.txt` | Row counts before and after each cleaning step, number of neighbourhoods, date range, category totals and the category mapping |
| `t1_category_mapping.csv` | Every `incident_category` value seen, the category it was mapped to, and its row count. Use it to check and document the mapping in the report. |

### Category mapping

The mapping is `PERSONS_VALUES` and `PROPERTY_VALUES` in `safestay/config.py`, applied to
`incident_category`. Values not listed there map to *other*. It follows the FBI NIBRS
"crime against" groups:

- **Crimes against persons:** Assault, Homicide, Rape, Sex Offense, Human Trafficking (all
  variants), Offences Against the Family and Children.
- **Crimes against property:** Larceny Theft, Burglary, Motor Vehicle Theft, Robbery,
  Vandalism, Malicious Mischief, Arson, Stolen Property, Fraud, Forgery and Counterfeiting,
  Embezzlement.
- **Other:** everything else, for example drug, weapons and warrant offences, non-criminal
  reports, lost property and missing persons.

### Using Task 1 results in later tasks

Later tasks get incident figures from `safestay/incidents.py` and never re-clean the raw
data, so every task shows the same numbers. Averages are rounded once, there, to 1 decimal
place; seasonal ratios are rounded to 2.

```python
from safestay import incidents

incidents.month_outlook("July")        # per neighbourhood, July averaged over 2022–2024 (Tasks 2, 8)
incidents.overall_monthly_average()    # per neighbourhood, average over all 36 months (Task 3)
incidents.city_monthly_totals()        # city's average incident total per calendar month (Task 6)
incidents.neighbourhoods()             # the 41 neighbourhood names
```

## 4. Task 2: monthly neighbourhood outlook

```bash
python -m safestay.task2_outlook                          # July and December
python -m safestay.task2_outlook --month March --month 8  # any months
python -m safestay.task2_outlook --no-llm                 # tables only, no LLM call
```

For the chosen month, averaged over 2022–2024 (all figures from `safestay/incidents.py`):

- **Level:** average incidents in that month and share of the city's total for that month.
- **Seasonal change:** that average ÷ the neighbourhood's average over all 36 months
  (above 1 = incidents rise in that month).
- **Lists:** the 5 neighbourhoods with the most incidents, the 5 with the largest seasonal
  increase, and the 5 with the fewest, each with the persons/property split. Neighbourhoods
  averaging fewer than 20 incidents a month are left out of the seasonal list, because a few
  extra reports make their ratio jump. The list is ranked on the unrounded ratio.
- **Grounded explanation:** the 15 list rows go to `openai/gpt-oss-120b` on Groq as CSV text in
  the user message, with temperature 0. The summary is shown only if it passes the checks in
  `safestay/checks.py`; otherwise the LLM is asked again (up to 3 times) with the problem
  named, and if it still fails only the tables are shown. The checks:
  - **Number check:** every number in the summary must be one of the values sent. The check
    is row-aware: a number written after a neighbourhood's name must be that
    neighbourhood's value. Numbers written as words ("eleven") are checked too,
    and comparisons the LLM would have to compute ("twice", "half") always fail. The years
    2022–2024, 5 (the list size), 3 and 1 (the ratio threshold) are also allowed.
  - **Wording check:** no "dangerous", "unsafe", "safe/safest" or similar wording.
  - **Length check:** no empty or overlong reply.

**Outputs:** `outputs/t2_outlook_<month>.csv` (every neighbourhood, with the lists it is in)
and `outputs/t2_summary_<month>.md` (summary, the three tables, sources and retrieval time).

LLM calls go through `safestay/llm.py` (one HTTPS request per call, no SDK). Every response
is cached in `cache/llm/` with its retrieval time, so re-running a month costs no API calls.
`reasoning_effort` is set to `low` so the model's hidden reasoning doesn't use up the reply's
token budget.

## 5. Task 6: best month to visit

```bash
python -m safestay.task6_best_months   # → outputs/t6_best_months.csv, outputs/t6_summary.txt
```

Needs `data/city_temperature.csv` (the Homework 2/4 file, committed) and the Task 1 table.
Incident figures come from `incidents.city_monthly_totals()`; nothing is recomputed.

For each month: San Francisco's average daily temperature over 2020–2024, its distance from
70 °F, and the city's average monthly incident total over 2022–2024. Both measures are scaled
to 0–1 across the 12 months (1 = best month on that measure) and combined as
`score = 0.6 × temp_score + 0.4 × incident_score`. The top three are recommended.
`t6_summary.txt` also shows the top three under other weightings.

```python
from safestay import task6_best_months
task6_best_months.best_months()   # all 12 months ranked (used by the Task 5 assistant)
task6_best_months.top_months()    # ['September', 'October', 'June']
```

## 6. Task 8 — Places to visit and neighbourhoods

Task 8 combines named OpenStreetMap attractions, the Task 2 monthly incident outlook,
and the Task 4 hotel search. Install the project dependencies as described in README.md
and set `GROQ_API_KEY` in `.env` for the grounded explanation.

```bash
python3 -m safestay.task8 --month December --check-in 2026-12-14 --nights 3 --guests 2 --budget 180
python3 -m safestay.task8 --month July --check-in 2026-12-14 --nights 3 --guests 2 --budget 180
```

The month selects the historical incident averages. The check-in date selects the hotel
quotes, so it can differ from the outlook month. Choose a future check-in within about
11 months for a live run. The examples use the stay already cached by Task 4. Change
the dates to a future stay when they are no longer bookable. Prices describe one room
for the requested number of adults and exclude separately charged fees and taxes.

The command writes `outputs/t8_attractions_<month>.csv`,
`outputs/t8_neighbourhoods_<month>.csv`, and `outputs/t8_summary_<month>.md`.
Use `--cache-only` to reuse previously saved Overpass and hotel responses without API
calls. `--refresh` requests fresh Overpass and hotel data and falls back to cached data
if a service fails. Responses include retrieval timestamps. If the LLM is unavailable
or its explanation fails the number or wording checks, the summary file contains the
ranked tables without an LLM explanation.

### How rankings work

The Overpass query collects named museums, galleries, viewpoints, zoos, aquariums,
theme parks, attractions, and parks. Task 4's point-in-polygon function assigns each
place to a San Francisco analysis neighbourhood. Its haversine function counts the
sampled hotels within 1 km and finds the cheapest nearby quote. A Wikipedia or
Wikidata tag is recorded as a single indicator.

Each numeric factor is scaled from 0 to 1 across the current result set. A lower
incident count or median hotel price receives a higher scaled value. When all
available values are equal, they receive 1. Missing values receive 0. The weights are
choices for this project and should be explained in the report.

- Attraction score: 40% Wikipedia/Wikidata indicator, 35% lower neighbourhood
  reported incident count, and 25% number of nearby hotels.
- Neighbourhood score: 35% attraction count, 30% lower reported incident count,
  25% number of hotels within budget, and 10% lower median nightly price among
  hotels within budget. A neighbourhood with no qualifying quoted hotel gets 0 for
  the price factor.

The rankings describe the available OpenStreetMap and hotel samples and are relative to
the chosen month and budget. Reported incidents count police reports and do not directly
measure visitor risk. The number of hotels nearby includes retrieved hotels without a price;
the cheapest hotel and affordable hotel counts use only available quotes.

For Task 5, `recommendations(month, budget, hotels)` accepts the `HotelRates` list
returned by Task 4 and returns the ranked attraction and neighbourhood tables and
OpenStreetMap source details. The map should credit © OpenStreetMap contributors.
