# Task 3 — LLM estimates of reported incidents

Install the project's dependencies with `python3 -m pip install -r requirements.txt`.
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
