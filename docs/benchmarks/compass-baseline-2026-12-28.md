# Atma Compass baseline — 2026-12-28

Baseline evaluation of `atma/bin/atma tree compass eval --json` against the curated 80-case benchmark ([`compass_benchmark.json`](../../atma/soul_tree/benchmarks/compass_benchmark.json)) over the bundled `omni-soul-tree` (`1,059` nodes, `content_hash: 85fb19f2601afdeb53c2cc10eaa18a2bf2f3975d65428b0b52cb76712a6ec662`).

## Summary

| Backend | Passed / Total | Hit Rate | MRR | Warnings |
|---|---|---|---|---|
| **ONNX (`all-MiniLM-L6-v2`, Tier 0 + Graph)** | **73 / 80** | **91.2%** | **0.757** | 0 |
| **Offline `lexical_fallback` (zero-dep NumPy)** | **64 / 80** | **80.0%** | **0.677** | 0 |

## Breakdown by discovery kind

### ONNX (`all-MiniLM-L6-v2`)

| Kind | Passed / Total | Hit Rate | MRR |
|---|---|---|---|
| `progression` | 23 / 23 | 100.0% | 0.978 |
| `goal_bridge` | 14 / 14 | 100.0% | 0.917 |
| `subspace_siblings` | 17 / 17 | 100.0% | 0.863 |
| `search` | 4 / 4 | 100.0% | 0.667 |
| `cross_domain_sparks` | 15 / 22 | 68.2% | 0.360 |

### Offline `lexical_fallback`

| Kind | Passed / Total | Hit Rate | MRR |
|---|---|---|---|
| `progression` | 23 / 23 | 100.0% | 0.971 |
| `goal_bridge` | 13 / 14 | 92.9% | 0.893 |
| `subspace_siblings` | 16 / 17 | 94.1% | 0.681 |
| `search` | 4 / 4 | 100.0% | 0.661 |
| `cross_domain_sparks` | 8 / 22 | 36.4% | 0.233 |

## Conclusion

Tier 0 (`all-MiniLM-L6-v2`) combined with Soul Tree graph links (`tag_dependencies`, `also_in`, parent/siblings) hits **100%** on `progression`, `goal_bridge`, `subspace_siblings`, and `search` with zero training and zero-shot support for custom Soul Trees. Trained projection or LoRA heads remain unnecessary for Sprint #12 and are deferred unless future real-world usage surfaces a ceiling that graph links + Tier 0 cannot address.

## Reproduce

```bash
atma/bin/atma tree compass eval --nlp-dir .omni-local/nlp --json
atma/bin/atma tree compass eval --nlp-dir /nonexistent/nlp --json
```
