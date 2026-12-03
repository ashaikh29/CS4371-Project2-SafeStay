# SafeStay server

Use Python 3.10 or newer to run the Streamlit browser app and its JSON API on the same local server. This service covers San Francisco.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r server/requirements.txt
cp -n .env.example .env
python -m server.api
```

Open `http://127.0.0.1:8501`. From the repository root, `streamlit run server/app.py --server.address 127.0.0.1` also starts the chat and map interface. Use `python -m server.api` when you need the custom HTTP routes. The server uses Streamlit’s [ASGI app configuration](https://docs.streamlit.io/1.60.0/develop/api-reference/server/st.app).

Set `GROQ_API_KEY` in `.env` for new chat requests and summaries. For the OpenRouter backup, set `SAFESTAY_LLM_PROVIDER=openrouter` and `OPENROUTER_API_KEY`. Set `SERPAPI_API_KEY` to enable Task 4’s backup hotel service. All keys are read on the server. The saved data and task summaries work with empty keys. If the frontend serves from another origin, set `SAFESTAY_FRONTEND_ORIGIN` to its exact origin, for example `http://localhost:5173`.

The chat saves messages and collected trip fields in the browser session. The map ranks results for the selected month and budget. Its saved-sample mode uses hotel quotes for December 14–17, 2026 as reference data for any selected month. The live map form takes a check-in date, nights and adults. Tables show the data sources and quote metadata.

## HTTP API

| Request | Response |
| --- | --- |
| `GET /api/task2?month=July&cache_only=true` | Monthly outlook, the three ranked lists and the checked summary when available |
| `POST /api/task4` | Hotel quotes by site, both budget picks and nearby alternatives |
| `GET /api/task6` | All 12 ranked months, scoring weights and the three recommendations |
| `POST /api/task8` | Full attractions and neighbourhood rankings, top 10 and top 5, map hotels, and the checked summary when available |
| `POST /api/chat` | Assistant message, checked tables where available, and conversation state for the next turn |

Months accept a full name, a three-letter abbreviation or a number from 1 to 12. Task 2 also accepts `with_summary=false`. For Task 4, the request below reproduces the saved search. Omit `nearby` to get the two default comparisons, or send exact hotel names or IDs. The budget and all returned prices are USD for one room. `limit` defaults to 50. The `cache-first` mode uses saved responses where available, `refresh` requests new quotes and falls back to matching cached quotes on service errors, and `cache-only` uses the saved responses for the requested stay. Cache age values are recalculated at request time.

```bash
curl -fsS 'http://127.0.0.1:8501/api/task2?month=July&cache_only=true'
curl -fsS 'http://127.0.0.1:8501/api/task6'

curl -fsS 'http://127.0.0.1:8501/api/task4' \
  -H 'Content-Type: application/json' \
  -d '{"check_in":"2026-12-14","nights":3,"guests":2,"max_price_per_night":180,"mode":"cache-only","nearby":["SoMa House","Nob Hill Hotel"]}'

curl -fsS 'http://127.0.0.1:8501/api/task8' \
  -H 'Content-Type: application/json' \
  -d '{"month":"July","max_price_per_night":180}'

curl -fsS 'http://127.0.0.1:8501/api/chat' \
  -H 'Content-Type: application/json' \
  -d '{"message":"Which neighbourhoods had the most reported incidents in July?"}'
```

Task 8 uses the saved hotel sample when the request provides only a month and budget. Supply the same stay fields as Task 4 to rank against quotes for a specific stay. The Task 8 month is the month for which incident averages are shown. Use Task 4’s `stay` and Task 8’s `uses_reference_hotel_sample` to label the quote dates in the frontend.

Chat returns a `status` of `answered`, `follow_up`, `declined` or `unavailable`. To continue, send the next `message` with the previous response’s `state`. A fresh chat starts with `{}` or with `state` omitted. The application preserves facts across follow-ups and asks for the fields its selected tasks require. Invalid API input returns HTTP 400 and an `error` field. Unavailable Task 4 or Task 8 data returns HTTP 503 when no suitable response can be served.

## Verify against earlier runs

```bash
python -m server.verify --launch
```

The verifier starts a temporary server on localhost port 18501 and calls Tasks 2, 4, 6 and 8 over HTTP. It compares the CSV rows and saved summaries, and checks cache ages against the original quote timestamps. The default run also checks the chat route with scripted LLM responses and simulates a hotel service outage. For a server you already started, use `--url http://127.0.0.1:8501` in place of `--launch`.

With `GROQ_API_KEY` exported in your shell, run the live conversations and regenerate the Task 5 transcripts.

```bash
python -m server.verify --launch --live --transcripts outputs/t5_transcripts.md
```

Live verification checks that Groq's replies pass validation, requests Task 2 and Task 8 summaries, and tries a new hotel stay with Xotelo. It reuses cached provider replies when the same inputs have already been checked.
