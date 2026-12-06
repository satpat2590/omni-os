# Dual-system score scales and OMNI-65 verification

Neural coarse-to-fine retrieval returns similarities, while the generic dual-system policy expects probabilities. Applying a nonlinear Platt curve before node selection changed specificity and secondary-score ratios; applying the generic confidence/margin gates afterwards rejected many otherwise supported results.

The default neural coarse-backed topology now selects on raw scores, then calibrates selected output confidences. The flat-backed CLI default, non-neural scorers, explicit policies, and explicit calibration overrides retain their existing selection path. System 2 still receives only its bounded shortlist and merges probability-scale scores. Candidates outside that shortlist retain their raw scores so calibration cannot turn rejected or unreviewed background candidates into auto-tags. Near-exact verified memory still overrides uncertainty within the requested root hint. Explicit observer, negation, question, and OOD signals still abstain before calibration.

## Development-only fitting

Only `benchmark_real` cases with `split=dev_cal` selected policy/fit parameters. The selected raw policy is primary/secondary threshold 0.42, secondary ratio 0.84, margin 0.04. No task text, labels, or node IDs are special-cased. The current tree, model assets, and benchmark identities are the OMNI-61 baseline inputs.

Fit Platt on the 129 answered dev_cal outputs using `fit_platt([(case["confidence"], case["passed"]) ...])`. This gives a=1.6062595318, b=1.8255477951. These probabilities estimate primary-path correctness; they do not certify full-set accuracy. Five-fold cross-validation repeated 20 times gives held-out ECE 0.0295 and primary precision 93.00% at gate 0.70 with 90.56% coverage. Gate 0.70 is the highest supported threshold retaining both >=90% coverage and >=93% primary precision. The raw selection policy is the decision gate in this topology; calibrated scores are output probabilities. The router independently retains its default 0.65 confidence gate unless configured otherwise.

To reproduce the fit without holdout leakage, construct `DualSystemClassifier` with `auto_calibration=False` and an explicit `DualSystemPolicy(auto_tag_threshold=0.42, secondary_threshold=0.42, secondary_min_ratio=0.84, margin_threshold=0.04)`, evaluate only real/dev_cal, fit the answered points, and run `cross_validate(points, total_cases=142)`. Use an ONNX-backed `CoarseToFineGraphClassifier` for System 1. System 2 and personal memory are disabled for this benchmark.

## Frozen-policy validation

| Dataset/split | Answered before | Answered after | Wrong before | Wrong after | Abstention after |
|---|---:|---:|---:|---:|---:|
| Real/all | 204/284 | 257/284 (90.49%) | 4.58% | 6.34% | 100% |
| Real/dev_cal | 104/142 | 129/142 | 4.23% | 6.34% | 100% |
| Real/holdout | 100/142 | 128/142 | 4.93% | 6.34% | 100% |
| Curated/all | 32/59 | 42/59 | 0% | 1.69% | 100% |

Real exact-path accuracy rises from 70.74% to 88.52%, full-set strict exact from 66.30% to 83.33%, set F1 from 77.69% to 88.13%, and ECE from 0.0148 to 0.0048. Coverage increases with a modest increase in wrong answers; the 6.34% aggregate remains under the card target of 7%. Both real splits individually have 6.34% wrong answers. Holdout was used to validate the frozen policy, not to tune it. The original card cited a 256-case dataset; the current real benchmark has 284, so the regression enforces both >=230 answered and >=90% coverage.

[Machine-readable verification metrics](benchmarks/dual-system-omni-65.json) include every curated/real split and ranking/graded metric. This fixes the OMNI-65 coverage/error target; strict exact and set F1 still fall short of the broader OMNI-56 promotion targets. No model was retrained and no production settings or services were changed.
