# Task 7 evaluation results

The evaluation ran 20 independently labelled requests through `server.assistant.chat`
with the reference date fixed to December 5, 2026. The test set and expected fields
were written in `data/t7_test_set.json` before the requests were run. The cases include
the ten Appendix B starters adapted to San Francisco and future dates, plus ten more
requests. Each request began with an empty conversation state. The first case was
corrected from three nights to the Appendix B example's two nights and rerun separately.
Its row replaces the earlier result; the other 19 rows are from the preceding run.

| Measurement | Result |
| --- | --- |
| Individual extracted fields matching the hand labels | 131 / 140 (93.6%) |
| Requests with all seven fields matching | 13 / 20 (65.0%) |
| Expected response status and, for follow-ups, an appropriate missing field | 20 / 20 (100.0%) |
| Appropriate follow-up field requested | 6 / 6 |
| Out-of-scope requests declined | 3 / 3 |
| Answered requests with a number-check attempt that passed | 11 / 11 |
| Mean / median elapsed time per request | 9.646 / 0.009 seconds |
| HTTP requests, including retries | 54 total, 2.70 per request on average |

`outputs/t7_evaluation.csv` contains the expected and extracted JSON fields, per-field
matches, response status, follow-up field, answer, check attempts, time and HTTP calls.
The number-check denominator contains the eleven answered requests that reached the
assistant's number checker. Nine follow-up or decline requests did not need an answer
check. The score measures the check's result, not whether the response fully addresses
the question.

## Failure analysis

- All 20 requests returned a response status in the recorded tests, which used Python 3.13 and
  pandas 2.3.3. In an earlier run with pandas 3.1.2, requests 9, 12 and 13 failed with
  `TypeError: object of type 'float' has no len()` during the number check in
  `safestay/checks.py`. Reproduction traced this to `_entity_pattern` with missing
  neighbourhood values. The project currently allows pandas 3, so the compatibility
  problem needs correction in the assistant even though it did not occur in this run.
- Request 8 asked for the largest December seasonal increase, but the leading answer
  described the areas with the most reported incidents. Request 11 asked for the
  fewest incidents, but its answer led with recommended neighbourhoods. Request 20
  asked for nearby alternatives to SoMa House, but the answer led with the cheapest
  hotel. All three received `answered`, which shows the action-status score does not
  measure topical completeness.
- Requests 7 and 10 omitted labelled booking-site and museum-category preferences.
  The assistant nevertheless asked for a missing field in each case.
- The field score uses strict labels for newly supplied values. In requests 14–16 and
  20, the extractor returned December as the month from an explicit December check-in,
  while the hand labels left the separate month field empty. Request 3 resolved “next
  weekend” to December 12 and supplied San Francisco, while its labels left both
  fields empty. Some mismatches therefore reflect labelling conventions or ambiguity
  as well as extraction mistakes. The labels were retained as written before the run.
- The 19 unchanged cases used cache-first mode and existing LLM, hotel and OpenStreetMap
  caches, and made two HTTP requests. The separately rerun two-night case made 52 HTTP
  requests and took 183.827 seconds. These measurements reflect different cache states
  and are not estimates of browser-interface performance. An earlier run encountered
  Groq HTTP 429 rate limits and retries.

The results combine the separately rerun first case with the preceding 19 case results.
Most hotel requests use the cached December 14–17 stay; case 1 uses December 14–16.
Groq responses and extracted fields can vary across new runs.
