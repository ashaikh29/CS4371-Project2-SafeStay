# SafeStay: CS4371 Group Project 2 (San Francisco)

An LLM-assisted trip planner for San Francisco built on open city data. This README covers project setup,
the data pipeline, and how to run the task modules and Streamlit assistant.

## 1. Install

You need Python 3.10 or newer (the Streamlit server and Task 7 require it; Tasks 1–4, 6 and 8 also run on 3.9) and Java 17 (PySpark runs on the JVM).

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
| `GEMINI_API_KEY` | Task 3 | Free key from Google AI Studio. Second model: `gemini-3.5-flash-lite`. |
| `GEMINI_FLASH_MODEL` | Task 3 | Optional. Changes the Gemini model for a new run. |
| `SERPAPI_API_KEY` | Task 4 | Optional. SerpApi Google Hotels backup, used only if Xotelo returns no quotes. |
| `SAFESTAY_LLM_PROVIDER` | Tasks 2, 3, 5, 8 | Optional. `groq` (default) or `openrouter` (backup if Groq is down; needs `OPENROUTER_API_KEY`). |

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

## 5. Task 3: crime levels from LLMs, checked against the data

Task 3 reads the existing Task 1 table at `outputs/neighbourhood_month.parquet`.

For a live run, set `GROQ_API_KEY` and `GEMINI_API_KEY` in your environment or in
the project's git-ignored `.env` file. Use free-tier accounts. The saved runs use
`openai/gpt-oss-120b` on Groq and `gemini-3.5-flash-lite` on Google. Gemini 3.8
Flash and 3.6 Flash returned capacity errors. Set `GEMINI_FLASH_MODEL` to change
the Gemini model for a new run. [Groq free-plan limits](https://console.groq.com/docs/rate-limits)
and [Gemini free-tier pricing](https://aistudio.google.com/docs/pricing#gemini-3.5-flash-lite).

```bash
python3 -m safestay.task3
```

The run sends four independent requests at temperature zero. Both models first
receive the same alphabetical list of neighbourhoods. Each model then receives
the same list and the Task 1 averages in CSV form. The request bodies, responses
and UTC retrieval times are saved under `cache/task3/`. The script reuses
matching responses. To regenerate the outputs offline without keys, run
`python3 -m safestay.task3 --cache-only`.

The original Groq run with data skipped two neighbourhoods. The rerun asks Groq
to follow the CSV row order and check that every row is represented exactly
once. The script requires a valid reply covering every neighbourhood before
publishing that run. The original reply is preserved in the cache.

The script writes three files to `outputs/`.

| File | Contents |
| --- | --- |
| `t3_llm_answers.json` | Prompts, raw model replies, validated answers, retrieval times, validation details and metrics for all four requests |
| `t3_comparison.csv` | One row per neighbourhood and request with the Task 1 average, LLM rating and estimate, validation status, absolute percentage error, and top-five membership |
| `t3_metrics.txt` | Spearman correlations, top-five overlap, median absolute percentage errors, omissions, unexpected names and a conclusion for the report |

Spearman uses average ranks for ties. The model top five is sorted by descending
rating, descending estimated monthly count, then neighbourhood name. The
percentage error is the absolute difference divided by the Task 1 average and
multiplied by 100. Rows with zero actual averages are excluded from that
percentage calculation. Metrics use valid, uniquely named rows. The output
reports incomplete coverage and preserves the original model replies for review.

## 6. Task 4: hotel search and nearby alternatives

The search uses Xotelo for hotel listings and rates, DataSF for neighbourhood boundaries, and the
Task 1 Parquet table at `outputs/neighbourhood_month.parquet` for reported-incident averages.
[Xotelo API documentation](https://xotelo.com/) · [DataSF Analysis Neighborhoods](https://data.sf.gov/d/j2bu-swwd)

### Run a search

```bash
python3 -m safestay.task4 --check-in 2026-12-14 --nights 3 --guests 2 --budget 180
```

The example is for December 14–17, 2026, two adults sharing one room, and a nightly budget of
$180 USD. Choose a future check-in within about 11 months for a live search. The default is 50
hotels. The search ranks the check-in month's 2022–2024 reported-incident averages using
`incidents.month_outlook`, the shared calculation for Task 2.

To reproduce the supplied comparison for two hotels from the response cache, run:

```bash
python3 -m safestay.task4 --check-in 2026-12-14 --nights 3 --guests 2 --budget 180 \
  --nearby "SoMa House" --nearby "Nob Hill Hotel" --cache-only
```

Repeat `--nearby` with a hotel ID or an exact name to change the selections. With no selections,
the CLI uses the two lowest-priced hotels in the retrieved set. Nearby results cover the
retrieved hotels within 2 km by straight-line distance and are sorted by cheapest nightly rate.

| Output | Contents |
| --- | --- |
| `outputs/t4_hotels.csv` | Hotel coordinates and neighbourhood, one nightly USD column per returned booking site, cheapest site, estimated or quoted stay total, retrieval time, and both budget picks |
| `outputs/t4_nearby.csv` | Alternatives for each selected hotel, with neighbourhood, distance, cheapest price, stay total, and quote source and time |

The budget uses the lowest quoted nightly rate. For Xotelo, the estimated stay total is that
nightly rate multiplied by the number of nights. Separate taxes or fees are excluded from the
estimate. The supplied search found a tie at the lowest nightly rate. Hotel name breaks price
ties in the output.

### Cache and fallback

Task 4 saves each response and its UTC retrieval time under `cache/task4/`. Requests to the
same service are spaced at least one second apart. Repeat searches reuse cached rates for the
same hotel, stay dates, occupancy and currency. Use `--refresh` to request fresh rates. A
failed refresh uses matching cached quotes when available, shows the failure, and labels the
cache mode and age in seconds.

If there are no usable Xotelo quotes, the search can use SerpApi's Google Hotels API on its free
tier. Set `SERPAPI_API_KEY` in the environment or the existing git-ignored `.env`. The supplied
example uses Xotelo. [SerpApi Google Hotels](https://serpapi.com/google-hotels-api) · [SerpApi property prices](https://serpapi.com/google-hotels-property-details)

`load_boundaries`, `neighbourhood_at`, and `haversine_km` in `safestay/task4.py` can be reused
by the attractions task. The neighbourhood lookup uses ray casting, including polygon holes
and multipolygons. `search_hotels` and `nearby_hotels` return results for the assistant.

## 7. Task 5: Streamlit assistant and JSON API

Install `server/requirements.txt`, configure `.env` for live LLM requests, and run `python -m server.api` from the repository root. See the [server guide](server/README.md) for the browser app, endpoint payloads and verification commands.

## 8. Task 6: best month to visit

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

## 9. Task 7: assistant evaluation

The hand-labelled requests are in `data/t7_test_set.json`. The evaluation uses the
assistant's chat function with a fresh conversation for each request and the test set's
fixed reference date. Use Python 3.10 or newer, as in section 1.

```bash
python -m safestay.task7_evaluation
```

The default cache-first run uses saved responses where available and may make Groq or
other API requests. `--mode cache-only` avoids network requests, but reports requests
as unavailable when their exact responses are absent from the cache. Each completed
request is written to `outputs/t7_evaluation.csv` with its labelled and extracted
fields, action, number-check results, elapsed time and HTTP request count. Existing
results are replaced by a new run. See `outputs/t7_results.md` for the documented run's
results and failure analysis; update that analysis if reporting a different run.

## 10. Task 8: places to visit and neighbourhoods

The recommendations use OpenStreetMap attractions, DataSF boundaries, Task 2 monthly reported-incident averages, and Task 4 hotel rates. The saved hotel sample uses December 14–17, 2026, three nights, two adults and a nightly budget of $180.

```bash
python -m safestay.task8 --month July --check-in 2026-12-14 --cache-only
python -m safestay.task8 --month December --check-in 2026-12-14 --cache-only
```

Each run writes the ranked attractions and neighbourhood CSVs and a Markdown summary in `outputs/`.
