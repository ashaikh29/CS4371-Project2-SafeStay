# Reported incidents in San Francisco in January

Averages for January over 2022–2024. Reported incidents are not the same as the risk to a visitor.

## Summary

In January, the neighbourhoods with the most reported incidents are the Tenderloin with an average of 1080.7 incidents, the Mission with an average of 1021.0 incidents, and South of Market with an average of 881.7 incidents. These figures reflect the volume of reports, not the level of risk for visitors.

Among areas where incidents rise this month, Twin Peaks shows an average of 60.0 incidents and a seasonal ratio of 1.25, Portola records an average of 147.7 incidents with a seasonal ratio of 1.22, and North Beach has an average of 350.7 incidents and a seasonal ratio of 1.13. Because the seasonal ratios are above 1.0, incidents do rise there in January.

The quietest neighbourhoods in terms of reported incidents are the Presidio with an average of 10.3 incidents, McLaren Park with an average of 10.7 incidents, and Seacliff with an average of 12.3 incidents. Remember, reported incidents are not the same as the risk to a visitor.

*Written by openai/gpt-oss-120b (groq) from the 15 rows below; every number (13) was checked against them and the summary passed (attempt 1 of 3).*

## Most incidents

| rank | neighbourhood | avg_incidents | avg_persons | avg_property | share_of_city_pct | seasonal_ratio |
|---|---|---|---|---|---|---|
| 1 | Tenderloin | 1080.7 | 121.7 | 311.7 | 11.1 | 1.0 |
| 2 | Mission | 1021.0 | 105.7 | 541.7 | 10.5 | 1.0 |
| 3 | South of Market | 881.7 | 93.3 | 379.0 | 9.0 | 0.94 |
| 4 | Bayview Hunters Point | 675.3 | 56.0 | 307.3 | 6.9 | 1.04 |
| 5 | Financial District/South Beach | 558.7 | 35.7 | 369.3 | 5.7 | 0.95 |

## Largest seasonal increase (neighbourhoods averaging at least 20 incidents a month)

| rank | neighbourhood | avg_incidents | avg_persons | avg_property | share_of_city_pct | seasonal_ratio |
|---|---|---|---|---|---|---|
| 1 | Twin Peaks | 60.0 | 2.0 | 41.7 | 0.6 | 1.25 |
| 2 | Portola | 147.7 | 10.7 | 89.0 | 1.5 | 1.22 |
| 3 | North Beach | 350.7 | 19.3 | 268.3 | 3.6 | 1.13 |
| 4 | Castro/Upper Market | 269.3 | 19.0 | 166.7 | 2.8 | 1.13 |
| 5 | Lakeshore | 162.7 | 12.0 | 114.0 | 1.7 | 1.11 |

## Fewest incidents

| rank | neighbourhood | avg_incidents | avg_persons | avg_property | share_of_city_pct | seasonal_ratio |
|---|---|---|---|---|---|---|
| 1 | Presidio | 10.3 | 0.3 | 7.0 | 0.1 | 1.43 |
| 2 | McLaren Park | 10.7 | 1.3 | 5.0 | 0.1 | 0.74 |
| 3 | Seacliff | 12.3 | 0.0 | 10.7 | 0.1 | 0.95 |
| 4 | Lincoln Park | 24.3 | 0.0 | 21.7 | 0.2 | 1.52 |
| 5 | Treasure Island | 31.0 | 5.0 | 14.0 | 0.3 | 0.86 |

## Columns and sources

- `avg_incidents`: average reported incidents in January, 2022–2024; `avg_persons` / `avg_property`: of which crimes against persons / property; `share_of_city_pct`: share of the city's incidents in January; `seasonal_ratio`: January average ÷ average over all months (above 1 = more incidents than usual).
- Data: SFPD Incident Reports, DataSF (https://data.sf.gov/resource/wg3w-h783.json), processed in Task 1 (`outputs/neighbourhood_month.parquet`).
- Summary: openai/gpt-oss-120b via groq, temperature 0, response received 2026-11-30T06:00:54+00:00.
- Generated 2026-11-30T06:12:27+00:00.
