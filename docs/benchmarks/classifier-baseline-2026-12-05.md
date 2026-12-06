# Classifier baseline — 2026-12-05

OMNI-61. Measured public main at `40ae688c2f0a870d0e6b6382429563aa69d3f4d2`, before OMNI-65. This evaluation does not promote a backend or change production settings.

The tree has 151 nodes. Curated has 59 cases (28 dev_cal, 31 holdout); real has 284 (142 per split). All five backends saw identical inputs and local ONNX assets using CPUExecutionProvider. No personal feedback, paid model, System-2 endpoint, or task database was used. [JSON snapshot](classifier-baseline-2026-12-05.json): full metrics, split counts, target failures, and input/model/artifact SHA-256 hashes.

## Configurations

- local: hierarchical local scorer with available ONNX boost; default single-root CLI behavior.
- onnx_flat: ONNXFlatMultiLabelClassifier defaults.
- coarse_to_fine: CoarseToFineGraphClassifier defaults.
- dual_system: live Atma topology, DualSystemClassifier(system1=CoarseToFineGraphClassifier(...)), bundled calibration, no feedback or System 2. The CLI dual_system alias instead defaults to ONNXFlatMultiLabelClassifier; keep it separate from the live result.
- prototype_head: ModernDiscriminativeClassifier(mode=prototype_head), existing prototype_head_wave1 artifact and default gate. Its trained tree differs from the current tree; this is a historical-artifact baseline, not evidence of current-tree training. No retraining or benchmark-label fitting was performed.

## Aggregate results

Exact/strict exact use classifiable cases; wrong answers and coverage use all cases; abstention uses expected-abstain cases. Strict exact requires the full tag set. Auto precision is full-set precision at the live router default gate 0.65 (unavailable when nothing crosses it).

| Dataset | Backend | Answered | Exact | Strict exact | Set F1 | Wrong | Abstain | Auto precision | ECE |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| curated | local | 39/59 | 70.59% | 64.71% | 75.79% | 5.08% | 100.00% | 100.00% | 0.4283 |
| curated | onnx_flat | 47/59 | 76.47% | 60.78% | 74.55% | 13.56% | 87.50% | 90.91% | 0.3028 |
| curated | coarse_to_fine | 48/59 | 88.24% | 76.47% | 86.79% | 5.08% | 87.50% | 100.00% | 0.3543 |
| curated | dual_system | 32/59 | 62.75% | 54.90% | 71.91% | 0.00% | 100.00% | 87.50% | 0.0650 |
| curated | prototype_head | 38/59 | 62.75% | 56.86% | 68.04% | 10.17% | 87.50% | 81.82% | 0.1931 |
| real | local | 230/284 | 73.33% | 71.48% | 77.65% | 11.27% | 78.57% | 94.12% | 0.3349 |
| real | onnx_flat | 253/284 | 84.44% | 80.00% | 85.25% | 8.80% | 92.86% | 95.24% | 0.3129 |
| real | coarse_to_fine | 267/284 | 90.74% | 84.81% | 88.22% | 7.75% | 92.86% | 93.80% | 0.2872 |
| real | dual_system | 204/284 | 70.74% | 66.30% | 77.69% | 4.58% | 100.00% | 87.75% | 0.0148 |
| real | prototype_head | 248/284 | 77.78% | 71.85% | 77.82% | 13.38% | 92.86% | 81.12% | 0.0492 |

Every backend misses at least one OMNI-56 target: strict exact >=87%, set F1 >=90%, abstention >=95%, auto precision >=93%, OOD false positives <5%. None qualifies for promotion. The live wrapper answers 204/284 real cases (71.83%), versus 267/284 for its own System 1. OMNI-65 addresses that additional loss. The card originally cited an older 256-case snapshot and 6% coverage; those are not current measurements.

## Split results

| Dataset/split | Backend | Answered | Strict exact | Set F1 | Wrong | Abstain |
|---|---|---:|---:|---:|---:|---:|
| curated/dev_cal | local | 19/28 | 62.50% | 73.91% | 7.14% | 100.00% |
| curated/dev_cal | onnx_flat | 25/28 | 58.33% | 73.68% | 21.43% | 75.00% |
| curated/dev_cal | coarse_to_fine | 24/28 | 75.00% | 86.79% | 7.14% | 75.00% |
| curated/dev_cal | dual_system | 17/28 | 62.50% | 77.27% | 0.00% | 100.00% |
| curated/dev_cal | prototype_head | 19/28 | 58.33% | 65.31% | 14.29% | 75.00% |
| curated/holdout | local | 20/31 | 66.67% | 77.55% | 3.23% | 100.00% |
| curated/holdout | onnx_flat | 22/31 | 62.96% | 75.47% | 6.45% | 100.00% |
| curated/holdout | coarse_to_fine | 24/31 | 77.78% | 86.79% | 3.23% | 100.00% |
| curated/holdout | dual_system | 15/31 | 48.15% | 66.67% | 0.00% | 100.00% |
| curated/holdout | prototype_head | 19/31 | 55.56% | 70.83% | 6.45% | 100.00% |
| real/dev_cal | local | 120/142 | 74.07% | 79.23% | 11.97% | 71.43% |
| real/dev_cal | onnx_flat | 125/142 | 78.52% | 84.78% | 7.75% | 100.00% |
| real/dev_cal | coarse_to_fine | 133/142 | 85.19% | 87.32% | 7.75% | 100.00% |
| real/dev_cal | dual_system | 104/142 | 66.67% | 77.95% | 4.23% | 100.00% |
| real/dev_cal | prototype_head | 128/142 | 78.52% | 81.85% | 11.27% | 85.71% |
| real/holdout | local | 110/142 | 68.89% | 76.00% | 10.56% | 85.71% |
| real/holdout | onnx_flat | 128/142 | 81.48% | 85.71% | 9.86% | 85.71% |
| real/holdout | coarse_to_fine | 134/142 | 84.44% | 89.12% | 7.75% | 85.71% |
| real/holdout | dual_system | 100/142 | 65.93% | 77.42% | 4.93% | 100.00% |
| real/holdout | prototype_head | 120/142 | 65.19% | 73.61% | 15.49% | 100.00% |

## Retrieval and graded scores

| Dataset | Backend | Graded | Recall@1 | Recall@3 | Recall@5 | MRR | nDCG@5 |
|---|---|---:|---:|---:|---:|---:|---:|
| curated | local | 0.7643 | 70.59% | 70.59% | 71.57% | 0.7451 | 0.7194 |
| curated | onnx_flat | 0.8197 | 74.51% | 89.22% | 95.10% | 0.8732 | 0.8701 |
| curated | coarse_to_fine | 0.8774 | 87.25% | 95.10% | 97.06% | 0.9608 | 0.9424 |
| curated | dual_system | 0.7064 | 67.65% | 93.14% | 95.10% | 0.8480 | 0.8552 |
| curated | prototype_head | 0.7199 | 62.75% | 73.53% | 88.24% | 0.7405 | 0.7612 |
| real | local | 0.7794 | 75.74% | 77.41% | 80.00% | 0.7833 | 0.7807 |
| real | onnx_flat | 0.8855 | 83.52% | 94.26% | 97.59% | 0.9019 | 0.9157 |
| real | coarse_to_fine | 0.9330 | 89.07% | 96.48% | 97.22% | 0.9373 | 0.9394 |
| real | dual_system | 0.7727 | 72.78% | 96.11% | 97.04% | 0.8395 | 0.8701 |
| real | prototype_head | 0.8394 | 76.11% | 85.93% | 88.15% | 0.8205 | 0.8307 |

## Hard cases on the live topology

All three hard cases are pending (needs_context), rather than committed to a wrong tag. They still need confirmation. The JSON records their expected paths and candidate rankings.

| Task | Method | Reason |
|---|---|---|
| Scale a part of the Appalachian Mountains | needs_context | low_confidence |
| Get a pump in | needs_context | ood_below_bi_floor |
| Read Chapter 1 of Crime and Punishment by Fyodor Dostoevsky | needs_context | low_confidence |

## Repeat the evaluation

Set `NLP_DIR` to the local encoder/verifier directory, `PROTOTYPE_DIR` to the prototype artifact directory, and `ATMA_PYTHON` to the API environment interpreter. Compare input/artifact hashes before comparing scores. Save this snippet outside the checkout and set `BASELINE_SCRIPT` to its absolute path, then run from the repository root:

```sh
for backend in local onnx_flat coarse_to_fine dual_system prototype_head; do
  PYTHONPATH=atma/api:lib/src ATMA_ONNX_PROVIDERS=CPUExecutionProvider "$ATMA_PYTHON" "$BASELINE_SCRIPT" "$backend"
done
```

```python
import json,sys,time,os
from pathlib import Path
from utils.classifiers import get_classifier, SoulTreeView
from utils.classifiers.coarse_to_fine import CoarseToFineGraphClassifier
from utils.classifiers.dual_system import DualSystemClassifier
from utils.classifiers.flat_discriminative import ModernDiscriminativeClassifier
from utils.classifiers.eval import evaluate,load_benchmark
backend=sys.argv[1]
nlp=os.environ["NLP_DIR"]
artifact=Path(os.environ["PROTOTYPE_DIR"])
tree=SoulTreeView.load_default()
if backend=="dual_system": cls=DualSystemClassifier(system1=CoarseToFineGraphClassifier(nlp_dir=nlp))
elif backend=="prototype_head": cls=ModernDiscriminativeClassifier(mode="prototype_head",artifact_dir=artifact,nlp_dir=nlp)
else: cls=get_classifier(backend,nlp_dir=nlp)
class Cached:
 name=backend
 def __init__(self): self.cache={}
 def classify(self,**kw):
  key=tuple(kw.get(k) for k in ("title","description","hint"))
  if key not in self.cache: self.cache[key]=cls.classify(**kw)
  return self.cache[key]
cache=Cached()
reports={}
for dataset in ("curated","real"):
 cases=load_benchmark(dataset)
 for split in ("all","dev_cal","holdout"):
  selected=cases if split=="all" else [c for c in cases if c.get("split")==split]
  if not selected: continue
  t=time.monotonic();r=evaluate(cache,tree=tree,cases=selected)
  reports[dataset+"/"+split]=r
  print(backend,dataset,split,r["answered_cases"],r["total_cases"],r["strict_exact_match"],round(time.monotonic()-t,1),flush=True)
reports["combined/all"]=evaluate(cache,tree=tree,cases=load_benchmark("curated")+load_benchmark("real"))
Path("baseline-"+backend+".json").write_text(json.dumps(reports,indent=2))
```

For CLI-default comparisons, use `scripts/atma-classify eval --backend NAME --benchmark curated,real --nlp-dir "$NLP_DIR" --json`. Its flat-backed dual alias is distinct from the coarse-backed live topology above. Record a new commit ID for each rerun; retain this pre-fix baseline.
