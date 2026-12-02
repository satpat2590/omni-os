"""OMNI-64: guard against hardcoding benchmark cases into the classifier runtime."""
from __future__ import annotations

from pathlib import Path

from utils.classifiers.eval import REAL_BENCHMARK_PATH, load_benchmark

# Classifier + routing runtime that must stay benchmark-agnostic. Deliberately excludes
# taxonomy.py (it loads the activity catalog, task data the benchmark is derived from) and eval.py
# (the harness).
RUNTIME_SOURCE_FILES = (
    "atma/api/utils/classifiers/backends.py",
    "atma/api/utils/classifiers/coarse_to_fine.py",
    "atma/api/utils/classifiers/dual_system.py",
    "atma/api/utils/classifiers/flat_discriminative.py",
    "atma/api/utils/classifiers/hierarchical.py",
    "atma/api/utils/classifiers/hybrid_sparse.py",
    "atma/api/utils/classifiers/memory.py",
    "atma/api/utils/classifiers/runtime.py",
    "atma/api/utils/classifiers/training.py",
    "atma/api/utils/classifiers/calibration.py",
    "atma/api/utils/classifiers/distill.py",
    "atma/api/utils/router.py",
    "atma/api/utils/cadence.py",
    "atma/api/utils/classifiers/errand.py",
    "atma/api/utils/classifiers/errands.yaml",
    "atma/api/utils/semantic.py",
    "atma/api/utils/governance.py",
    "atma/api/utils/daily.py",
)


def test_classifier_runtime_is_benchmark_title_agnostic():
    """No benchmark case title/id may be special-cased in the classifier runtime.

    A classifier that passes the functional suite by hardcoding a case (e.g.
    ``if title == "Read Chapter 1 of Crime and Punishment...":``) defeats the purpose
    of a TDD gate, so any leaked title/id literal in the runtime is a failure.
    """
    repo = Path(__file__).resolve().parents[3]
    cases = load_benchmark(REAL_BENCHMARK_PATH)
    titles = {str(c.get("title") or "").strip() for c in cases}
    ids = {str(c.get("id") or "").strip() for c in cases}

    hits = []
    for rel in RUNTIME_SOURCE_FILES:
        path = repo / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for title in titles:
            if len(title) >= 12 and title in text:
                hits.append((rel, "title", title))
        for cid in ids:
            if len(cid) >= 4 and cid in text:
                hits.append((rel, "id", cid))

    assert not hits, f"benchmark cases hardcoded in classifier runtime: {hits}"
