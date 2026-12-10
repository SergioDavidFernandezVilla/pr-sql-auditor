# Evaluation summary

Benchmark `b8a4705f24d64715bca4cf5ee01968bc` used dataset `e1f0558ae7986301667ea5ab57f02475d9b1fb24400630f211bcdd4e233975c7` with concurrency 2.
Configured model tiers were `deepseek/deepseek-flash` (fast) and `deepseek/deepseek-v4-pro` (strong).

| Run | Cases | Errors | Precision | Recall | F1 | Block accuracy | Clean FPR | Tool accuracy | SQL outcome accuracy | p50 ms | p95 ms | Tokens | USD / 100 PRs | Cache hits |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| baseline cold | 5 | 0 | 75.00% | 100.00% | 85.71% | 80.00% | 50.00% | N/A | N/A | 14976.33 | 127120.43 | 14143 | $0.950469 | 0.00% |
| cheap_tools cold | 5 | 0 | 100.00% | 100.00% | 100.00% | 100.00% | 0.00% | 100.00% | 100.00% | 2225.92 | 6628.45 | 7975 | $0.076195 | 0.00% |
| hybrid_cached cold | 5 | 0 | 100.00% | 100.00% | 100.00% | 100.00% | 0.00% | 100.00% | 100.00% | 3527.04 | 4825.28 | 8055 | $0.066826 | 0.00% |
| hybrid_cached warm | 3 | 0 | 100.00% | 100.00% | 100.00% | 100.00% | 0.00% | N/A | 100.00% | 3.60 | 4.20 | 0 | $0.000000 | 100.00% |

## Coverage

| Run | Clean traps | Cases with live tool calls | Known USD | Cases with unknown billing |
| --- | ---: | ---: | ---: | ---: |
| baseline cold | 2 | 0 | $0.047523 | 0 |
| cheap_tools cold | 2 | 5 | $0.003810 | 0 |
| hybrid_cached cold | 2 | 5 | $0.003341 | 0 |
| hybrid_cached warm | 1 | 0 | $0.000000 | 0 |

Finding metrics micro-average per-case catalog sets. A clean trap is a false positive when it has a finding, an unclassified risk, or a block. The error column records execution failures. Tool accuracy covers cases with live static, SQL, or retrieval calls and requires all attempted tools to succeed. Native SQL failures can be valid tool outcomes. SQL outcome accuracy compares observed SQLSTATE with the dataset label and includes replayed outcomes on warm hits. Latency uses linear interpolation over execution times after admission to the concurrency pool. Missing cost or token reports make the corresponding totals unknown.

## Paired Redis re-audit benchmark

| Cases | Cache hit rate | Cold p95 ms | Warm p95 ms | p95 reduction | Cold USD / 100 PRs | Warm USD / 100 PRs | Savings per 100 PRs |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | 100.00% | 4261.76 | 4.20 | 99.90% | $0.048598 | $0.000000 | $0.048598 |
