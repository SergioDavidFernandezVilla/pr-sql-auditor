# Evaluation summary

Benchmark `2246cc0b12fc4f5abc566dc7c9d37844` used dataset `e1f0558ae7986301667ea5ab57f02475d9b1fb24400630f211bcdd4e233975c7` with concurrency 2.
Configured model tiers were `deepseek/deepseek-flash` (fast) and `deepseek/deepseek-v4-pro` (strong).

| Run | Cases | Errors | Precision | Recall | F1 | Block accuracy | Clean FPR | Tool accuracy | SQL outcome accuracy | p50 ms | p95 ms | Tokens | USD / 100 PRs | Cache hits |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| baseline cold | 50 | 0 | 79.41% | 100.00% | 88.52% | 94.00% | 6.67% | N/A | N/A | 10381.01 | 59245.41 | 83536 | $0.457959 | 0.00% |
| cheap_tools cold | 50 | 0 | 81.82% | 100.00% | 90.00% | 94.00% | 20.00% | 100.00% | 100.00% | 2369.66 | 6727.65 | 86927 | $0.094576 | 0.00% |
| hybrid_cached cold | 50 | 0 | 90.00% | 100.00% | 94.74% | 98.00% | 6.67% | 100.00% | 100.00% | 2455.85 | 20805.42 | 98975 | $0.109267 | 0.00% |
| hybrid_cached warm | 10 | 0 | 85.71% | 100.00% | 92.31% | 90.00% | 25.00% | N/A | 100.00% | 3.69 | 4.77 | 0 | $0.000000 | 100.00% |

## Coverage

| Run | Clean traps | Cases with live tool calls | Known USD | Cases with unknown billing |
| --- | ---: | ---: | ---: | ---: |
| baseline cold | 15 | 0 | $0.228980 | 0 |
| cheap_tools cold | 15 | 50 | $0.047288 | 0 |
| hybrid_cached cold | 15 | 50 | $0.054633 | 0 |
| hybrid_cached warm | 4 | 0 | $0.000000 | 0 |

Finding metrics micro-average per-case catalog sets. A clean trap is a false positive when it has a finding, an unclassified risk, or a block. The error column records execution failures. Tool accuracy covers cases with live static, SQL, or retrieval calls and requires all attempted tools to succeed. Native SQL failures can be valid tool outcomes. SQL outcome accuracy compares observed SQLSTATE with the dataset label and includes replayed outcomes on warm hits. Latency uses linear interpolation over execution times after admission to the concurrency pool. Missing cost or token reports make the corresponding totals unknown.

## Run provenance

The benchmark resumed from completed profile artifacts. The retained observations keep their original source fingerprints.

- baseline cold: `2e06532+5897ae8a183fd415394ab46b440116bb5584b1d9a4051204dca02bfc20c2e358`, provider client timeout only.
- cheap_tools cold: `2e06532+5897ae8a183fd415394ab46b440116bb5584b1d9a4051204dca02bfc20c2e358`, provider client timeout only.
- hybrid_cached cold: `2e06532+1617bc9a1c7935e972fa6fa50e49ab66ff314cd4e87b5260ffabf5873edfd4fb`, 180 s per model call.
- hybrid_cached warm: `2e06532+1617bc9a1c7935e972fa6fa50e49ab66ff314cd4e87b5260ffabf5873edfd4fb`, 180 s per model call.

## Paired Redis re-audit benchmark

| Cases | Cache hit rate | Cold p95 ms | Warm p95 ms | p95 reduction | Cold USD / 100 PRs | Warm USD / 100 PRs | Savings per 100 PRs |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10 | 100.00% | 14730.40 | 4.77 | 99.97% | $0.107345 | $0.000000 | $0.107345 |

The warm sample includes 4 clean traps among 10 cases. Warm clean-trap FPR is 1/4 (25.00%). The same cases in the cold hybrid run had 1/4 false positives (25.00%).
All warm cases replayed their cold verdicts from Redis.
