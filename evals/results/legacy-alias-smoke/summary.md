# Evaluation summary

Benchmark `a40a637ba56d4950aaa314b028980256` used dataset `e1f0558ae7986301667ea5ab57f02475d9b1fb24400630f211bcdd4e233975c7` with concurrency 2.
Configured model tiers were `deepseek/deepseek-chat` (fast) and `deepseek/deepseek-reasoner` (strong).

| Run | Cases | Errors | Precision | Recall | F1 | Block accuracy | Clean FPR | Tool accuracy | SQL outcome accuracy | p50 ms | p95 ms | Tokens | USD / 100 PRs | Cache hits |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| baseline cold | 5 | 0 | 100.00% | 100.00% | 100.00% | 100.00% | 0.00% | N/A | N/A | 2056.55 | 6422.95 | 4975 | $0.067566 | 0.00% |
| cheap_tools cold | 5 | 0 | 100.00% | 100.00% | 100.00% | 100.00% | 0.00% | 100.00% | 100.00% | 1163.83 | 1389.13 | 5595 | $0.031862 | 0.00% |
| hybrid_cached cold | 5 | 0 | 100.00% | 100.00% | 100.00% | 100.00% | 0.00% | 100.00% | 100.00% | 1003.16 | 6923.28 | 8061 | $0.045455 | 0.00% |
| hybrid_cached warm | 3 | 0 | 100.00% | 100.00% | 100.00% | 100.00% | 0.00% | N/A | 100.00% | 5.21 | 6.12 | 0 | $0.000000 | 100.00% |

## Coverage

| Run | Clean traps | Cases with live tool calls | Known USD | Cases with unknown billing |
| --- | ---: | ---: | ---: | ---: |
| baseline cold | 2 | 0 | $0.003378 | 0 |
| cheap_tools cold | 2 | 5 | $0.001593 | 0 |
| hybrid_cached cold | 2 | 5 | $0.002273 | 0 |
| hybrid_cached warm | 1 | 0 | $0.000000 | 0 |

Finding metrics micro-average per-case catalog sets. A clean trap is a false positive when it has a finding, an unclassified risk, or a block. The error column records execution failures. Tool accuracy covers cases with live static, SQL, or retrieval calls and requires all attempted tools to succeed. Native SQL failures can be valid tool outcomes. SQL outcome accuracy compares observed SQLSTATE with the dataset label and includes replayed outcomes on warm hits. Latency uses linear interpolation over execution times after admission to the concurrency pool. Missing cost or token reports make the corresponding totals unknown.

## Paired Redis re-audit benchmark

| Cases | Cache hit rate | Cold p95 ms | Warm p95 ms | p95 reduction | Cold USD / 100 PRs | Warm USD / 100 PRs | Savings per 100 PRs |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 3 | 100.00% | 7547.02 | 6.12 | 99.92% | $0.068800 | $0.000000 | $0.068800 |
