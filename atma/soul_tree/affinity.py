"""Prototype Soul-Search person-affinity graph over Schema v3 nodes and facets (OMNI-91).

Models each person as a weighted set of Soul Tree nodes plus typed facets (``genre``, ``subject``,
``medium``, ``value``, ``relationship``), expands weights along parent ancestry and
``tag_dependencies`` cross-links, and computes interpretable compatibility scores with optional
dense embedding similarity blending.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence, Union

from .schema import SoulTree, VALID_FACET_KEYS

DEFAULT_AFFINITY_BENCHMARK_PATH = (
    Path(__file__).resolve().parent / "benchmarks" / "affinity_benchmark.json"
)


@dataclass(frozen=True)
class PersonSoulProfile:
    """Weighted Soul Tree nodes and typed facets describing a person's growth profile."""

    person_id: str
    node_weights: dict[str, float]
    facets: dict[str, list[str]] = field(default_factory=dict)

    def validate(self, tree: SoulTree) -> list[str]:
        errors: list[str] = []
        nodes = tree.node_map()
        if not self.person_id or not isinstance(self.person_id, str):
            errors.append("person_id must be a non-empty string.")
        if not self.node_weights:
            errors.append(f"profile {self.person_id!r}: node_weights must not be empty.")
        for nid, weight in self.node_weights.items():
            if nid not in nodes:
                errors.append(f"profile {self.person_id!r}: unknown node_id {nid!r}.")
            if not isinstance(weight, (int, float)) or isinstance(weight, bool) or weight <= 0:
                errors.append(f"profile {self.person_id!r}: weight for {nid!r} must be > 0.")
        for fk, vals in self.facets.items():
            if fk not in VALID_FACET_KEYS:
                errors.append(
                    f"profile {self.person_id!r}: invalid facet key {fk!r}; "
                    f"allowed: {', '.join(VALID_FACET_KEYS)}."
                )
            if not isinstance(vals, list) or any(not isinstance(v, str) or not v.strip() for v in vals):
                errors.append(f"profile {self.person_id!r}: facets[{fk!r}] must be non-empty strings.")
        return errors

    def to_dict(self) -> dict[str, Any]:
        return {
            "person_id": self.person_id,
            "node_weights": {k: float(v) for k, v in sorted(self.node_weights.items())},
            "facets": {k: list(v) for k, v in sorted(self.facets.items()) if v},
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "PersonSoulProfile":
        if not isinstance(raw, Mapping):
            raise ValueError("PersonSoulProfile must be a mapping.")
        node_weights_raw = raw.get("node_weights") or {}
        if not isinstance(node_weights_raw, Mapping):
            raise ValueError("node_weights must be a mapping.")
        facets_raw = raw.get("facets") or {}
        if not isinstance(facets_raw, Mapping):
            raise ValueError("facets must be a mapping.")
        return cls(
            person_id=str(raw.get("person_id") or "").strip(),
            node_weights={str(k): float(v) for k, v in node_weights_raw.items()},
            facets={str(k): [str(item) for item in vals] for k, vals in facets_raw.items()},
        )


def expand_profile_weights(
    tree: SoulTree,
    profile: PersonSoulProfile,
    *,
    ancestor_decay: float = 0.5,
    dep_decay: float = 0.35,
) -> dict[str, float]:
    """Expand a profile's weights up parent ancestry and across ``tag_dependencies`` cross-links."""
    nodes = tree.node_map()
    expanded: dict[str, float] = {}

    def _keep_max(nid: str, value: float) -> None:
        if value > expanded.get(nid, 0.0):
            expanded[nid] = value

    for nid, weight in profile.node_weights.items():
        node = nodes.get(nid)
        if node is None or weight <= 0:
            continue
        _keep_max(nid, float(weight))
        # Direct cross-links share signal without drifting indefinitely
        for dep in node.tag_dependencies:
            if dep in nodes:
                _keep_max(dep, float(weight) * dep_decay)
        # Ancestry propagation with exponential decay
        depth = 1
        current = node.parent
        seen: set[str] = {nid}
        while current is not None and current not in seen:
            seen.add(current)
            parent_node = nodes.get(current)
            if parent_node is None:
                break
            _keep_max(current, float(weight) * (ancestor_decay ** depth))
            current = parent_node.parent
            depth += 1
    return expanded


def profile_facets(tree: SoulTree, profile: PersonSoulProfile) -> dict[str, set[str]]:
    """Merge explicit profile facets with facets inherited from its weighted Soul Tree nodes."""
    nodes = tree.node_map()
    merged: dict[str, set[str]] = {k: set() for k in VALID_FACET_KEYS}
    for fk, vals in profile.facets.items():
        if fk in merged:
            merged[fk].update(v.strip().casefold() for v in vals if v.strip())
    for nid in profile.node_weights:
        node = nodes.get(nid)
        if node is None:
            continue
        for fk, vals in node.facets.items():
            if fk in merged:
                merged[fk].update(v.strip().casefold() for v in vals if v.strip())
    return {k: v for k, v in merged.items() if v}


def _weighted_cosine(vec_a: Mapping[str, float], vec_b: Mapping[str, float]) -> float:
    if not vec_a or not vec_b:
        return 0.0
    shared = set(vec_a) & set(vec_b)
    if not shared:
        return 0.0
    dot = sum(vec_a[k] * vec_b[k] for k in shared)
    norm_a = math.sqrt(sum(v * v for v in vec_a.values()))
    norm_b = math.sqrt(sum(v * v for v in vec_b.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_a * norm_b)))


def _embedding_centroid(
    weights: Mapping[str, float],
    embeddings: Mapping[str, Sequence[float]],
) -> Optional[list[float]]:
    dim = 0
    acc: Optional[list[float]] = None
    total_w = 0.0
    for nid, w in weights.items():
        vec = embeddings.get(nid)
        if vec is None or w <= 0:
            continue
        if acc is None:
            dim = len(vec)
            acc = [0.0] * dim
        if len(vec) != dim:
            continue
        for i in range(dim):
            acc[i] += float(vec[i]) * float(w)
        total_w += float(w)
    if acc is None or total_w == 0.0:
        return None
    norm = math.sqrt(sum(x * x for x in acc))
    if norm == 0.0:
        return None
    return [x / norm for x in acc]


def compute_affinity(
    tree: SoulTree,
    profile_a: PersonSoulProfile,
    profile_b: PersonSoulProfile,
    *,
    embeddings: Optional[Mapping[str, Sequence[float]]] = None,
    node_weight: float = 0.65,
    facet_weight: float = 0.35,
    embedding_blend: float = 0.5,
    ancestor_decay: float = 0.5,
    dep_decay: float = 0.35,
) -> dict[str, Any]:
    """Compute an interpretable affinity score in ``[0, 1]`` between two person profiles."""
    exp_a = expand_profile_weights(tree, profile_a, ancestor_decay=ancestor_decay, dep_decay=dep_decay)
    exp_b = expand_profile_weights(tree, profile_b, ancestor_decay=ancestor_decay, dep_decay=dep_decay)
    graph_sim = _weighted_cosine(exp_a, exp_b)

    embed_sim: Optional[float] = None
    combined_node_sim = graph_sim
    if embeddings is not None:
        ca = _embedding_centroid(profile_a.node_weights, embeddings)
        cb = _embedding_centroid(profile_b.node_weights, embeddings)
        if ca is not None and cb is not None:
            raw_dot = sum(x * y for x, y in zip(ca, cb))
            embed_sim = max(0.0, min(1.0, raw_dot))
            alpha = max(0.0, min(1.0, embedding_blend))
            combined_node_sim = (1.0 - alpha) * graph_sim + alpha * embed_sim

    facets_a = profile_facets(tree, profile_a)
    facets_b = profile_facets(tree, profile_b)
    shared_facets: dict[str, list[str]] = {}
    facet_scores: list[float] = []
    for fk in VALID_FACET_KEYS:
        sa = facets_a.get(fk, set())
        sb = facets_b.get(fk, set())
        if not sa and not sb:
            continue
        inter = sorted(sa & sb)
        if inter:
            shared_facets[fk] = inter
        union = sa | sb
        facet_scores.append(len(inter) / len(union) if union else 0.0)
    facet_sim = sum(facet_scores) / len(facet_scores) if facet_scores else 0.0

    # When neither profile supplies facets, score purely on node similarity.
    if not facet_scores:
        score = combined_node_sim
    else:
        total_w = node_weight + facet_weight
        score = (node_weight * combined_node_sim + facet_weight * facet_sim) / total_w if total_w > 0 else 0.0

    shared_nodes = sorted(set(exp_a) & set(exp_b), key=lambda nid: (-(exp_a[nid] * exp_b[nid]), nid))
    shared_branches = sorted({nid.split("/", 2)[:2] and "/".join(nid.split("/")[:2]) for nid in shared_nodes})

    return {
        "person_a": profile_a.person_id,
        "person_b": profile_b.person_id,
        "score": round(score, 4),
        "graph_similarity": round(graph_sim, 4),
        "embedding_similarity": round(embed_sim, 4) if embed_sim is not None else None,
        "facet_similarity": round(facet_sim, 4),
        "shared_nodes": shared_nodes[:12],
        "shared_branches": shared_branches[:8],
        "shared_facets": shared_facets,
    }


def rank_matches(
    tree: SoulTree,
    target: PersonSoulProfile,
    candidates: Sequence[PersonSoulProfile],
    *,
    embeddings: Optional[Mapping[str, Sequence[float]]] = None,
    top_k: int = 10,
) -> list[dict[str, Any]]:
    """Rank candidate profiles by descending affinity score against ``target``."""
    scored = [
        compute_affinity(tree, target, cand, embeddings=embeddings)
        for cand in candidates
        if cand.person_id != target.person_id
    ]
    scored.sort(key=lambda item: (-item["score"], item["person_b"]))
    return scored[:top_k]


def evaluate_affinity_benchmark(
    tree: SoulTree,
    benchmark_data: Mapping[str, Any],
    *,
    embeddings: Optional[Mapping[str, Sequence[float]]] = None,
) -> dict[str, Any]:
    """Evaluate pairwise ranking assertions from a curated compatibility benchmark."""
    profiles = {
        raw["person_id"]: PersonSoulProfile.from_dict(raw)
        for raw in (benchmark_data.get("profiles") or [])
    }
    validation_errors: list[str] = []
    for prof in profiles.values():
        validation_errors.extend(prof.validate(tree))
    if validation_errors:
        raise ValueError("Invalid affinity benchmark:\n- " + "\n- ".join(validation_errors))

    assertions = list(benchmark_data.get("assertions") or [])
    results: list[dict[str, Any]] = []
    passed = 0
    for idx, item in enumerate(assertions):
        anchor = profiles[str(item["anchor"])]
        higher = profiles[str(item["higher"])]
        lower = profiles[str(item["lower"])]
        s_high = compute_affinity(tree, anchor, higher, embeddings=embeddings)
        s_low = compute_affinity(tree, anchor, lower, embeddings=embeddings)
        ok = s_high["score"] > s_low["score"]
        if ok:
            passed += 1
        results.append(
            {
                "id": str(item.get("id") or f"assertion-{idx}"),
                "kind": str(item.get("kind") or "ranking"),
                "anchor": anchor.person_id,
                "higher": higher.person_id,
                "lower": lower.person_id,
                "higher_score": s_high["score"],
                "lower_score": s_low["score"],
                "margin": round(s_high["score"] - s_low["score"], 4),
                "passed": ok,
            }
        )
    total = len(assertions)
    return {
        "profile_count": len(profiles),
        "assertion_count": total,
        "passed_count": passed,
        "failed_count": total - passed,
        "accuracy": round(passed / total, 4) if total else 0.0,
        "used_embeddings": embeddings is not None,
        "results": results,
    }


def load_affinity_benchmark(path: Optional[Union[str, Path]] = None) -> dict[str, Any]:
    target = Path(path) if path is not None else DEFAULT_AFFINITY_BENCHMARK_PATH
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Affinity benchmark must be a JSON object: {target}")
    return data
