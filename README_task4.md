# Task 4 — San Francisco hotel search

Install the existing project dependencies with `python3 -m pip install -r requirements.txt`.
The search uses Xotelo for hotel listings and rates, DataSF for neighbourhood boundaries, and the
Task 1 Parquet table at `outputs/neighbourhood_month.parquet` for reported-incident averages.
[Xotelo API documentation](https://xotelo.com/) · [DataSF Analysis Neighborhoods](https://data.sf.gov/d/j2bu-swwd)

## Run a search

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

## Cache and fallback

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
