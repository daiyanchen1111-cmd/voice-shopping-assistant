# RAG evaluation — judged

Generated 2026-11-25 21:20 UTC · k=5 · graded relevance: judged 0–2 per hit (cached).

## Configs

| Config | Status | Constraint P@3 | Empty results | nDCG@5 | P@5 | p50 ms |
| --- | --- | --- | --- | --- | --- | --- |
| dense | ok | 0.950 | 5% | 0.827 | 0.820 | 107.5 |
| hybrid | ok | 0.950 | 5% | 0.831 | 0.820 | 60.0 |
| hybrid+rerank | ok | 0.950 | 5% | 0.845 | 0.820 | 191.5 |
| hybrid (no filters) | ok | 0.200 | 0% | 0.860 | 0.920 | 48.5 |

![Constraint Precision@3 by config](rag_eval_judged.png)

## Lowest constraint precision

| Config | Query | Constraint P@3 | Hits |
| --- | --- | --- | --- |
| dense | grill_1 | 0.000 | 0 |
| dense | marble_1 | 0.000 | 0 |
| hybrid | grill_1 | 0.000 | 0 |
| hybrid | marble_1 | 0.000 | 0 |
| hybrid (no filters) | carpet_1 | 0.000 | 5 |
| hybrid (no filters) | carpet_3 | 0.000 | 5 |
| hybrid (no filters) | floor_1 | 0.000 | 5 |
| hybrid (no filters) | floor_2 | 0.000 | 5 |
| hybrid (no filters) | glass_1 | 0.000 | 5 |
| hybrid (no filters) | glass_2 | 0.000 | 5 |
