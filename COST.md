# Cost

**No money was spent: this run used `stub` and nothing else.** There is no cost-per-document figure here, because the offline stub is free and `Rs 0.00 per document` would be the most misleading number in the repo.

What the run does establish is that the accounting works end to end: 16 call(s) over 22 page(s) were recorded, priced and rolled up, so the figure will be there the first time a real provider is used rather than needing to be retrofitted.

| | |
|---|---|
| Model calls recorded | 16 |
| Failed calls | 0 |
| Documents | 8 |
| Pages sent | 22 |
| Median latency | 1.1 ms |
| p90 latency | 2.5 ms |

The latencies are local stub calls, so they measure this machine's file handling and not a model's response time. They are listed because they are what was measured, not because they mean anything about production.

Prices for real models are tabled in `src/tieout/cost.py` as of 2026-11-03, and an unknown model raises rather than pricing at zero — which is the same decision as this file.
