"""Atma Dual-System Soul Tree classifier orchestrator.

Combines fast System-1 discriminative multi-label encoders, Dynamic kNN personal
episodic memory, abstain-aware calibration, hierarchical parent backoff, and
optional selective System-2 tie-breaking into one clean ``SoulTreeClassifier``:

1. System 1 scores candidate Soul Tree nodes with C-HMCNN hierarchy coherence
   (plugs in ``ONNXFlatMultiLabelClassifier``, ``ModernDiscriminativeClassifier``,
   or ANY ``SoulTreeClassifier``).
2. ``DynamicKNNMemory`` blends verified personal/domain examples with adaptive weight
   driven by top-1 neighbor similarity (zero retraining required).
3. Abstain-aware calibration & gating:
   - High confidence + clear margin -> ``auto_tagged`` (1 or 2 paths, cross-root or same-root).
   - Sibling ambiguity with strong shared parent -> Hierarchical Parent Backoff (or System 2).
   - High uncertainty -> escalates ONLY top-K candidate paths (with their ``includes``/
     ``excludes`` rubrics) + top-K nearest kNN verified examples to an optional pluggable
     System-2 tie-breaker (``LLMBranchScorer``, ``DecisionModelScorer``,
     ``HostedClassifierClient``, or custom callable).
   - If still uncertain or no System 2 is configured -> clean ``needs_context`` with
     ``top_candidates`` recorded for 1-tap UI confirmation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable

from .backends import Choice, LevelScorer
from .base import (
    ClassificationResult,
    DrillStep,
    SoulTreeClassifier,
    SoulTreeView,
    TreeNode,
    get_classifier,
    register_classifier,
)
from .calibration import default_calibration_for
from .flat_discriminative import (
    NodeScoringResult,
    ONNXFlatMultiLabelClassifier,
    enforce_hierarchy_coherence,
    select_multilabel_nodes,
)
from .memory import DynamicKNNMemory, KNNQueryResult, MemoryMatch, format_input_text
from .runtime import HostedClassifierClient


@dataclass(frozen=True)
class DualSystemPolicy:
    """Decision thresholds and escalation policy for ``DualSystemClassifier``."""

    auto_tag_threshold: float = 0.78
    secondary_threshold: float = 0.62
    secondary_min_ratio: float = 0.80
    margin_threshold: float = 0.08
    # Optional tree-wide margin against any unselected, unrelated competing branch.
    global_margin_threshold: float = 0.0
    # Hierarchical parent backoff when two children of the same parent are ambiguous.
    sibling_backoff_enabled: bool = True
    sibling_sum_threshold: float = 0.72
    sibling_max_gap: float = 0.12
    # When True and System 2 is available, try System 2 before falling back to parent.
    prefer_system2_over_backoff: bool = False
    # Adaptive Dynamic kNN memory blending.
    knn_min_similarity: float = 0.45
    knn_high_similarity: float = 0.88
    knn_max_weight: float = 0.65
    knn_near_exact_similarity: float = 0.95
    knn_near_exact_weight: float = 0.85
    # System-2 escalation shortlist sizes & blending.
    escalate_top_k: int = 5
    escalate_memory_k: int = 3
    system2_weight: float = 0.75
    system2_auto_threshold: float = 0.72
    # Multi-label and abstention controls.
    max_tags: int = 2
    allow_same_root_multi: bool = True
    specificity_ratio: float = 0.78
    abstain_threshold: float = 0.65
    # Pre-Platt raw score floor: scores below this raw threshold are never inflated
    # by a positive-intercept calibration curve (prevents sub-threshold errands/abstains
    # or background noise from crossing the auto-tag gate).
    min_raw_score_for_calibration: float = 0.37
    ui_top_candidates: int = 4
    # Raw neural retrieval scores need their own selection gate; calibrate only the result.
    calibrate_after_selection: bool = False


@dataclass(frozen=True)
class System2Decision:
    """Structured output from a System-2 tie-breaker over escalated candidate nodes."""

    node_scores: dict[str, float]
    abstain_score: float = 0.0
    reason: str = ""
    source: str = "system2"


@runtime_checkable
class System2TieBreaker(Protocol):
    """Protocol for any pluggable System-2 tie-breaker."""

    def resolve(
        self,
        title: str,
        description: str,
        candidates: Sequence[TreeNode],
        nearest_examples: Sequence[MemoryMatch],
        tree: SoulTreeView,
    ) -> System2Decision | None:
        ...


def _choice_from_node(node: TreeNode) -> Choice:
    """Build a bounded ``Choice`` carrying includes/excludes rubrics when present."""
    desc_parts: list[str] = []
    if node.description:
        desc_parts.append(node.description)
    includes = getattr(node, "includes", None) or ()
    if isinstance(includes, str):
        includes = (includes,)
    if includes:
        desc_parts.append("Includes: " + "; ".join(str(x) for x in includes if str(x).strip()))
    excludes = getattr(node, "excludes", None) or ()
    if isinstance(excludes, str):
        excludes = (excludes,)
    if excludes:
        desc_parts.append("Excludes: " + "; ".join(str(x) for x in excludes if str(x).strip()))
    return Choice(
        id=node.id,
        label=f"{node.category} / {' / '.join(node.path)}",
        description=" ".join(desc_parts),
        outcome=node.outcome,
        examples=node.examples[:3],
        path=node.path,
        is_root=False,
    )


def _format_ra_icl_examples(
    nearest_examples: Sequence[MemoryMatch],
    tree: SoulTreeView,
) -> str:
    if not nearest_examples:
        return ""
    lines = ["Verified similar examples:"]
    for match in nearest_examples:
        if match.entry.expect_abstain:
            target_str = "abstain"
        else:
            labels = []
            for nid in match.node_ids:
                node = tree.get_node(nid)
                labels.append(
                    f"{node.category}/{'/'.join(node.path)}" if node is not None else nid
                )
            target_str = ", ".join(labels) if labels else "abstain"
        lines.append(
            f"- {match.entry.text} -> {target_str} (sim={match.similarity:.2f})"
        )
    return "\n".join(lines)


class LevelScorerSystem2Adapter:
    """Adapts ``LLMBranchScorer`` or ``DecisionModelScorer`` as a System-2 tie-breaker."""

    def __init__(self, scorer: LevelScorer) -> None:
        self.scorer = scorer

    def resolve(
        self,
        title: str,
        description: str,
        candidates: Sequence[TreeNode],
        nearest_examples: Sequence[MemoryMatch],
        tree: SoulTreeView,
    ) -> System2Decision | None:
        if not candidates:
            return None
        choices = [_choice_from_node(node) for node in candidates]
        ra_icl = _format_ra_icl_examples(nearest_examples, tree)
        base_text = format_input_text(title, description)
        task_text = f"{base_text}\n\n{ra_icl}" if ra_icl else base_text
        context: dict[str, Any] = {
            "title": title,
            "description": description,
            "scope": "dual_system_escalation",
            "level": 1,
            "nearest_examples": [m.to_dict() for m in nearest_examples],
        }
        scores = self.scorer.score_choices(task_text, choices, context=context)
        if not scores:
            return None
        abstain_score = max(0.0, min(1.0, float(scores.get("abstain", 0.0))))
        node_scores = {
            c.id: max(0.0, min(1.0, float(scores.get(c.id, 0.0))))
            for c in choices
            if c.id in scores
        }
        return System2Decision(
            node_scores=node_scores,
            abstain_score=abstain_score,
            reason=f"level_scorer:{getattr(self.scorer, 'name', type(self.scorer).__name__)}",
            source=f"system2:{getattr(self.scorer, 'name', 'scorer')}",
        )


class HostedSystem2Adapter:
    """Adapts ``HostedClassifierClient`` as a System-2 tie-breaker."""

    def __init__(self, client: HostedClassifierClient) -> None:
        self.client = client

    def resolve(
        self,
        title: str,
        description: str,
        candidates: Sequence[TreeNode],
        nearest_examples: Sequence[MemoryMatch],
        tree: SoulTreeView,
    ) -> System2Decision | None:
        scores = self.client.score_candidates(
            title,
            description,
            candidates=candidates,
            examples=[m.to_dict() for m in nearest_examples],
            tree=tree,
        )
        if not scores:
            return None
        abstain_score = max(0.0, min(1.0, float(scores.get("abstain", 0.0))))
        node_scores = {
            n.id: max(0.0, min(1.0, float(scores.get(n.id, 0.0))))
            for n in candidates
            if n.id in scores
        }
        return System2Decision(
            node_scores=node_scores,
            abstain_score=abstain_score,
            reason="hosted_tiebreaker",
            source="system2:hosted",
        )


class CallableSystem2Adapter:
    """Adapts a custom Python callable as a System-2 tie-breaker."""

    def __init__(self, fn: Callable[..., Any]) -> None:
        self.fn = fn

    def resolve(
        self,
        title: str,
        description: str,
        candidates: Sequence[TreeNode],
        nearest_examples: Sequence[MemoryMatch],
        tree: SoulTreeView,
    ) -> System2Decision | None:
        out = self.fn(title, description, candidates, nearest_examples, tree)
        if out is None:
            return None
        if isinstance(out, System2Decision):
            return out
        if isinstance(out, Mapping):
            abstain_score = max(0.0, min(1.0, float(out.get("abstain", 0.0))))
            allowed = {n.id for n in candidates}
            node_scores = {
                str(k): max(0.0, min(1.0, float(v)))
                for k, v in out.items()
                if str(k) in allowed
            }
            return System2Decision(
                node_scores=node_scores,
                abstain_score=abstain_score,
                reason="callable_tiebreaker",
                source="system2:custom",
            )
        raise TypeError(
            "Custom system2 callable must return System2Decision, Mapping[str, float], or None."
        )


def _wrap_system2(system2: Any) -> System2TieBreaker | None:
    if system2 is None:
        return None
    if isinstance(system2, System2TieBreaker):
        return system2
    if isinstance(system2, HostedClassifierClient):
        return HostedSystem2Adapter(system2)
    if isinstance(system2, LevelScorer):
        return LevelScorerSystem2Adapter(system2)
    if callable(system2):
        return CallableSystem2Adapter(system2)
    raise TypeError(
        f"Unsupported system2 object {type(system2).__name__}: expected LevelScorer, "
        "HostedClassifierClient, System2TieBreaker, or callable."
    )


def _adapt_system1_result(
    result: ClassificationResult,
    tree: SoulTreeView,
) -> NodeScoringResult:
    """Convert any ``SoulTreeClassifier``'s ``ClassificationResult`` into ``NodeScoringResult``."""
    raw: dict[str, float] = {n.id: 0.0 for n in tree.nodes}
    did_abstain = result.method == "needs_context" or not result.path
    if did_abstain:
        # Harvest any diagnostic candidate scores from trace if present.
        for step in result.trace:
            for k, v in step.scores.items():
                if k in raw:
                    raw[k] = max(raw[k], max(0.0, min(1.0, float(v))))
        abstain_score = max(0.75, float(result.confidence)) if result.abstain_reason else 0.70
        return NodeScoringResult(
            raw_scores=raw,
            coherent_scores=enforce_hierarchy_coherence(raw, tree),
            abstain_score=min(1.0, abstain_score),
            abstain_reason=result.abstain_reason or "system1_abstain",
            candidates_evaluated=result.candidates_evaluated,
            method=result.method,
        )

    # Populate primary + secondary predictions and any trace candidate scores.
    for step in result.trace:
        for k, v in step.scores.items():
            if k in raw:
                raw[k] = max(raw[k], max(0.0, min(1.0, float(v))))
    if result.node_id and result.node_id in raw:
        raw[result.node_id] = max(raw[result.node_id], float(result.confidence))
    for sec in result.secondary:
        if sec.node_id and sec.node_id in raw:
            raw[sec.node_id] = max(raw[sec.node_id], float(sec.confidence))

    return NodeScoringResult(
        raw_scores=raw,
        coherent_scores=enforce_hierarchy_coherence(raw, tree),
        abstain_score=0.0,
        abstain_reason=None,
        candidates_evaluated=result.candidates_evaluated,
        method=result.method,
    )


def _apply_calibration(
    score: float,
    calibration: Any,
    *,
    min_raw_score: float = 0.0,
) -> float:
    val = float(score)
    if val <= 0.0:
        return 0.0
    if calibration is None:
        return min(1.0, val)
    if hasattr(calibration, "apply") and callable(calibration.apply):
        cal_val = max(0.0, min(1.0, float(calibration.apply(val))))
    elif callable(calibration):
        cal_val = max(0.0, min(1.0, float(calibration(val))))
    else:
        cal_val = min(1.0, val)
    if val < float(min_raw_score):
        # Never allow a positive-intercept calibration curve to inflate a sub-threshold
        # raw score above its raw value (preserves ranking for UI suggestions while
        # preventing errands/abstains from crossing the auto-tag gate).
        return min(val, cal_val)
    return cal_val


def _noisy_or(a: float, b: float) -> float:
    """Bounded noisy-OR pooling of two probabilities without saturating to 1.0 on ~0.5/0.5."""
    pa = max(0.0, min(1.0, float(a)))
    pb = max(0.0, min(1.0, float(b)))
    return 1.0 - (1.0 - pa) * (1.0 - pb)


def _is_related(node_a: TreeNode, node_b: TreeNode, tree: SoulTreeView) -> bool:
    """Return True when node_a and node_b are the same node or share an ancestor-descendant link."""
    if node_a.id == node_b.id:
        return True
    cur = node_a.parent
    while cur is not None:
        if cur == node_b.id:
            return True
        parent = tree.get_node(cur)
        cur = parent.parent if parent is not None else None
    cur = node_b.parent
    while cur is not None:
        if cur == node_a.id:
            return True
        parent = tree.get_node(cur)
        cur = parent.parent if parent is not None else None
    return False


def top_candidates_from_result(
    result: ClassificationResult,
    tree: SoulTreeView,
    *,
    limit: int = 4,
) -> list[dict[str, Any]]:
    """Extract 1-tap UI confirmation candidates from a ``DualSystemClassifier`` result."""
    scores_map: dict[str, float] = {}
    for step in reversed(result.trace):
        if (
            step.scope
            in ("dual_decision", "dual_system2", "dual_blend", "flat_multilabel", "coarse_to_fine_rerank")
            and step.scores
        ):
            scores_map = dict(step.scores)
            break
    ranked = sorted(scores_map.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    out: list[dict[str, Any]] = []
    for nid, score in ranked:
        node = tree.get_node(nid)
        if node is None:
            continue
        out.append(
            {
                "node_id": node.id,
                "category": node.category,
                "path": list(node.path),
                "name": node.name,
                "score": round(float(score), 4),
            }
        )
    return out


class DualSystemClassifier:
    """Atma Dual-System classifier orchestrator (System 1 + Dynamic kNN + Parent Backoff + System 2)."""

    name = "dual-system"

    def __init__(
        self,
        system1: SoulTreeClassifier | str | None = None,
        *,
        memory: DynamicKNNMemory | None = None,
        system2: Any | None = None,
        calibration: Any | None = None,
        auto_calibration: bool = True,
        policy: DualSystemPolicy | None = None,
        nlp_dir: str | None = None,
        device: str = "auto",
        name: str | None = None,
    ) -> None:
        if isinstance(system1, str):
            kw: dict[str, Any] = {}
            if nlp_dir is not None:
                kw["nlp_dir"] = nlp_dir
            if device is not None:
                kw["device"] = device
            resolved_s1: SoulTreeClassifier | None = None
            for attempt in (
                kw,
                {k: v for k, v in kw.items() if k != "device"},
                {k: v for k, v in kw.items() if k != "nlp_dir"},
                {},
            ):
                try:
                    resolved_s1 = get_classifier(system1, **attempt)
                    break
                except TypeError:
                    continue
            if resolved_s1 is None:
                resolved_s1 = get_classifier(system1)
            self.system1 = resolved_s1
        elif system1 is not None:
            self.system1 = system1
        else:
            self.system1 = ONNXFlatMultiLabelClassifier(nlp_dir=nlp_dir, device=device)
        self.memory = memory
        self._system2 = _wrap_system2(system2)
        self.calibration = calibration
        self.auto_calibration = bool(auto_calibration)
        self._custom_policy = policy is not None
        self.policy = policy or DualSystemPolicy()
        self._probability_policy = self.policy
        self.last_top_candidates: list[dict[str, Any]] = []
        self.last_system1_diagnostics: dict[str, Any] = {}
        if name:
            self.name = name

    def _resolve_calibration(self, s1_method: str) -> Any:
        if self.calibration is not None:
            return self.calibration
        if not self.auto_calibration:
            return None
        is_neural = getattr(self.system1, "_is_neural_bi_encoder", None)
        if callable(is_neural) and is_neural():
            return default_calibration_for(s1_method)
        return None

    def _compute_knn_alpha(self, top_sim: float) -> float:
        p = self.policy
        if top_sim < p.knn_min_similarity:
            return 0.0
        if top_sim >= p.knn_near_exact_similarity:
            return p.knn_near_exact_weight
        span = max(p.knn_high_similarity - p.knn_min_similarity, 1e-6)
        ratio = max(0.0, min(1.0, (top_sim - p.knn_min_similarity) / span))
        return ratio * p.knn_max_weight

    def _detect_sibling_ambiguity(
        self,
        scores: Mapping[str, float],
        tree: SoulTreeView,
        *,
        policy: DualSystemPolicy | None = None,
    ) -> tuple[TreeNode, list[tuple[TreeNode, float]]] | None:
        """Detect two competing siblings under a strong shared parent node."""
        p = policy or self.policy
        # Gather non-root nodes that have a non-None parent, grouped by parent_id.
        by_parent: dict[str, list[tuple[TreeNode, float]]] = {}
        for node in tree.nodes:
            if node.parent is None:
                continue
            val = float(scores.get(node.id, 0.0))
            if val > 0.0:
                by_parent.setdefault(node.parent, []).append((node, val))

        best_candidate: tuple[float, TreeNode, list[tuple[TreeNode, float]]] | None = None
        for parent_id, kids in by_parent.items():
            if len(kids) < 2:
                continue
            kids.sort(key=lambda item: (-item[1], item[0].id))
            top1_node, top1 = kids[0]
            top2_node, top2 = kids[1]
            # Sibling ambiguity applies when BOTH siblings have moderate support, their gap
            # is narrow, neither dominates clearly above the auto-tag gate with margin,
            # this branch is competitive with the global top score, and their noisy-OR
            # pooled parent support meets sibling_sum_threshold.
            gap = top1 - top2
            if top2 < 0.30:
                continue
            if gap > p.sibling_max_gap:
                continue
            if top1 >= p.auto_tag_threshold and gap >= p.margin_threshold:
                continue
            parent_node = tree.get_node(parent_id)
            if parent_node is None:
                continue
            # Ensure no unrelated branch outscores this ambiguous sibling pair.
            max_unrelated = max(
                (
                    float(scores.get(other.id, 0.0))
                    for other in tree.nodes
                    if not _is_related(other, parent_node, tree)
                ),
                default=0.0,
            )
            if max_unrelated > top1:
                continue
            pooled_support = max(float(scores.get(parent_id, 0.0)), _noisy_or(top1, top2))
            if pooled_support >= p.sibling_sum_threshold:
                if best_candidate is None or pooled_support > best_candidate[0]:
                    best_candidate = (pooled_support, parent_node, [kids[0], kids[1]])

        if best_candidate is None:
            return None
        return best_candidate[1], best_candidate[2]

    def _build_top_candidates_payload(
        self,
        scores: Mapping[str, float],
        tree: SoulTreeView,
    ) -> list[dict[str, Any]]:
        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[: self.policy.ui_top_candidates]
        payload: list[dict[str, Any]] = []
        for nid, sc in ranked:
            node = tree.get_node(nid)
            if node is None or sc <= 0.0:
                continue
            payload.append(
                {
                    "node_id": node.id,
                    "category": node.category,
                    "path": list(node.path),
                    "name": node.name,
                    "score": round(float(sc), 4),
                }
            )
        return payload

    def _select_escalation_shortlist(
        self,
        scores: Mapping[str, float],
        tree: SoulTreeView,
        hint: str | None = None,
    ) -> list[TreeNode]:
        hint_norm = hint.strip().lower() if hint else None
        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
        shortlist: list[TreeNode] = []
        seen: set[str] = set()
        for nid, _ in ranked:
            node = tree.get_node(nid)
            if node is None or node.id in seen:
                continue
            if hint_norm and node.category != hint_norm:
                continue
            seen.add(node.id)
            shortlist.append(node)
            if len(shortlist) >= self.policy.escalate_top_k:
                break
        return shortlist

    def _finalize_auto_tag(
        self,
        selected: Sequence[tuple[TreeNode, float]],
        *,
        method: str,
        trace: list[DrillStep],
        candidates_evaluated: int,
        tree: SoulTreeView,
        calibration: Any | None = None,
    ) -> ClassificationResult:
        if calibration is not None:
            selected = [
                (node, _apply_calibration(
                    score, calibration,
                    min_raw_score=self.policy.min_raw_score_for_calibration,
                ))
                for node, score in selected
            ]
        primary_node, primary_score = selected[0]
        secondary = tuple(
            ClassificationResult(
                category=node.category,
                path=list(node.path),
                node_id=node.id,
                confidence=round(float(score), 4),
                method=method,
                trace=[],
                candidates_evaluated=candidates_evaluated,
                tree_name=tree.name,
            )
            for node, score in selected[1:]
        )
        return ClassificationResult(
            category=primary_node.category,
            path=list(primary_node.path),
            node_id=primary_node.id,
            confidence=round(float(primary_score), 4),
            method=method,
            trace=trace,
            abstain_reason=None,
            candidates_evaluated=candidates_evaluated,
            tree_name=tree.name,
            secondary=secondary,
        )

    def _finalize_needs_context(
        self,
        *,
        reason: str,
        confidence: float,
        scores: Mapping[str, float],
        trace: list[DrillStep],
        candidates_evaluated: int,
        tree: SoulTreeView,
    ) -> ClassificationResult:
        self.last_top_candidates = self._build_top_candidates_payload(scores, tree)
        top_map = {item["node_id"]: item["score"] for item in self.last_top_candidates}
        trace.append(
            DrillStep(
                level=len(trace),
                scope="dual_decision",
                candidates_count=len(self.last_top_candidates),
                chosen=None,
                score=round(float(confidence), 4),
                scores=top_map,
                reason=f"needs_context:{reason}",
            )
        )
        return ClassificationResult(
            category="unclassified",
            path=[],
            node_id=None,
            confidence=round(float(confidence), 4),
            method="needs_context",
            trace=trace,
            abstain_reason=reason,
            candidates_evaluated=candidates_evaluated,
            tree_name=tree.name,
        )

    def classify(
        self,
        title: str,
        description: str = "",
        hint: str | None = None,
        tree: SoulTreeView | None = None,
    ) -> ClassificationResult:
        tree = tree or SoulTreeView.load_default()
        p = self.policy
        trace: list[DrillStep] = []

        # 1. System 1 scoring
        if hasattr(self.system1, "score_nodes") and callable(self.system1.score_nodes):
            s1: NodeScoringResult = self.system1.score_nodes(
                title=title, description=description, hint=hint, tree=tree
            )
        else:
            s1_res = self.system1.classify(
                title=title, description=description, hint=hint, tree=tree
            )
            s1 = _adapt_system1_result(s1_res, tree)

        self.policy = self._probability_policy
        if not self._custom_policy and self.calibration is None and self.auto_calibration:
            from .coarse_to_fine import CoarseToFineGraphClassifier

            if isinstance(self.system1, CoarseToFineGraphClassifier) and self.system1._is_neural_bi_encoder():
                # Selected on real/dev_cal only; the probability-scale defaults above are
                # inappropriate for the coarse retriever's raw similarity scores.
                self.policy = DualSystemPolicy(
                    auto_tag_threshold=0.42, secondary_threshold=0.42,
                    secondary_min_ratio=0.84, margin_threshold=0.04,
                    calibrate_after_selection=True,
                )
        p = self.policy

        candidates_evaluated = s1.candidates_evaluated
        self.last_system1_diagnostics = dict(s1.diagnostics) if s1.diagnostics else {}
        s1_top = dict(
            sorted(s1.coherent_scores.items(), key=lambda kv: (-kv[1], kv[0]))[:6]
        )
        s1_reason = f"{s1.method}"
        if s1.abstain_reason:
            s1_reason += f":abstain={s1.abstain_reason}"
        if "prune_ratio" in self.last_system1_diagnostics:
            s1_reason += f":prune={float(self.last_system1_diagnostics['prune_ratio']):.3f}"
        trace.append(
            DrillStep(
                level=0,
                scope="system1",
                candidates_count=candidates_evaluated,
                chosen=next(iter(s1_top), None),
                score=next(iter(s1_top.values()), 0.0),
                scores=s1_top,
                reason=s1_reason,
            )
        )

        # 2. Dynamic kNN Personal Episodic Memory
        knn_res: KNNQueryResult | None = None
        knn_alpha = 0.0
        if self.memory is not None:
            knn_res = self.memory.query(
                title=title,
                description=description,
                tree=tree,
            )
            knn_alpha = self._compute_knn_alpha(knn_res.top_similarity)
            if knn_res.nearest_examples:
                trace.append(
                    DrillStep(
                        level=len(trace),
                        scope="knn_memory",
                        candidates_count=len(knn_res.nearest_examples),
                        chosen=max(knn_res.knn_probs.items(), key=lambda kv: kv[1])[0]
                        if knn_res.knn_probs
                        else None,
                        score=knn_res.top_similarity,
                        scores=dict(
                            sorted(knn_res.knn_probs.items(), key=lambda kv: (-kv[1], kv[0]))[:6]
                        ),
                        reason=f"alpha={knn_alpha:.2f},indexed={knn_res.total_indexed}",
                    )
                )

        # Blend System-1 raw (pre-coherence) scores with kNN probabilities (adaptive weight),
        # strictly respecting any root ``hint`` filter so memory never leaks across roots.
        hint_norm = hint.strip().lower() if hint else None
        blended_raw: dict[str, float] = {}
        knn_in_hint_probs: dict[str, float] = {}
        for node in tree.nodes:
            if hint_norm and node.category != hint_norm:
                blended_raw[node.id] = 0.0
                continue
            s1_val = float(s1.raw_scores.get(node.id, 0.0))
            knn_val = float(knn_res.knn_probs.get(node.id, 0.0)) if knn_res else 0.0
            if knn_val > 0.0:
                knn_in_hint_probs[node.id] = knn_val
            if knn_alpha > 0.0:
                val = (1.0 - knn_alpha) * s1_val + knn_alpha * knn_val
                # For near-exact personal memory matches, let verified memory cleanly lift
                # a previously missed tag above the auto-tag gate.
                if knn_res and knn_res.top_similarity >= p.knn_near_exact_similarity and knn_val > val:
                    val = knn_alpha * knn_val + (1.0 - knn_alpha) * max(s1_val, knn_val)
            else:
                val = s1_val
            blended_raw[node.id] = max(0.0, min(1.0, val))

        # Blend abstention probability cleanly (abstain-aware!).
        s1_abstain = s1.abstain_score
        if s1.abstain_reason == "ood_below_bi_floor":
            s1_abstain = max(s1_abstain, p.abstain_threshold)
        knn_abstain = knn_res.abstain_prob if knn_res else 0.0
        if knn_alpha > 0.0:
            abstain_score = (1.0 - knn_alpha) * s1_abstain + knn_alpha * knn_abstain
            # If user explicitly verified this near-exact task as a real tag (not abstain)
            # within the allowed root scope, personal memory overrides a false System-1 abstain.
            if (
                knn_res
                and knn_res.top_similarity >= p.knn_near_exact_similarity
                and knn_in_hint_probs
                and knn_abstain < 0.2
            ):
                abstain_score = min(abstain_score, 0.15)
        else:
            abstain_score = s1_abstain

        # Handle explicit abstain / observer / OOD signals cleanly BEFORE Platt calibration
        # inflation so calibration can never distort or lift an abstained query.
        if abstain_score >= p.abstain_threshold:
            reason = s1.abstain_reason or ("memory_abstain" if knn_abstain >= p.abstain_threshold else "abstain")
            raw_coherent = enforce_hierarchy_coherence(blended_raw, tree)
            return self._finalize_needs_context(
                reason=reason,
                confidence=abstain_score,
                scores=raw_coherent,
                trace=trace,
                candidates_evaluated=candidates_evaluated,
                tree=tree,
            )

        # 3. Apply abstain-aware calibration with pre-Platt raw score floor (preserving zeros,
        # masked nodes, and preventing sub-threshold errands/noise from inflating above gate)
        # + C-HMCNN coherence.
        eff_calibration = self._resolve_calibration(s1.method)
        calibrated_raw = {
            nid: _apply_calibration(
                val,
                None if p.calibrate_after_selection else eff_calibration,
                min_raw_score=p.min_raw_score_for_calibration,
            )
            for nid, val in blended_raw.items()
        }
        coherent_scores = enforce_hierarchy_coherence(calibrated_raw, tree)

        # 4. Evaluate candidates, sibling ambiguity, and confidence/margin gate.
        # When using a bundled dev_cal calibration (no custom policy), honor its fitted
        # min_confidence gate so precision stays aligned with dev_cal cross-validation.
        eff_auto_threshold = p.auto_tag_threshold
        if eff_calibration is not None and not self._custom_policy and not p.calibrate_after_selection:
            cal_gate = getattr(eff_calibration, "min_confidence", None)
            if cal_gate is not None:
                eff_auto_threshold = max(eff_auto_threshold, float(cal_gate))

        selected = select_multilabel_nodes(
            coherent_scores,
            tree,
            primary_threshold=eff_auto_threshold,
            secondary_threshold=p.secondary_threshold,
            secondary_min_ratio=p.secondary_min_ratio,
            max_tags=p.max_tags,
            specificity_ratio=p.specificity_ratio,
            allow_same_root_multi=p.allow_same_root_multi,
        )

        # Check margin against top competing non-selected, non-ancestor/descendant candidate.
        sibling_amb = self._detect_sibling_ambiguity(coherent_scores, tree)
        has_clear_auto = False
        if selected:
            primary_node, primary_score = selected[0]
            # Find highest competing sibling of primary_node (if any) to verify margin.
            siblings = [
                c for c in tree.children_of(primary_node.category, primary_node.parent)
                if c.id != primary_node.id
            ]
            best_sibling_score = max(
                (float(coherent_scores.get(c.id, 0.0)) for c in siblings),
                default=0.0,
            )
            sibling_selected = any(s.id in {c.id for c in siblings} for s, _ in selected[1:])
            margin_ok = (primary_score - best_sibling_score >= p.margin_threshold) or sibling_selected
            if margin_ok and p.global_margin_threshold > 0.0:
                sel_nodes = [s for s, _ in selected]
                best_competing = max(
                    (
                        float(coherent_scores.get(n.id, 0.0))
                        for n in tree.nodes
                        if not any(_is_related(n, sn, tree) for sn in sel_nodes)
                    ),
                    default=0.0,
                )
                margin_ok = (primary_score - best_competing) >= p.global_margin_threshold
            if primary_score >= eff_auto_threshold and margin_ok:
                has_clear_auto = True

        if has_clear_auto:
            self.last_top_candidates = self._build_top_candidates_payload(coherent_scores, tree)
            method = "dual:system1+knn" if knn_alpha > 0.0 else "dual:system1"
            trace.append(
                DrillStep(
                    level=len(trace),
                    scope="dual_decision",
                    candidates_count=len(selected),
                    chosen=selected[0][0].id,
                    score=selected[0][1],
                    scores={item["node_id"]: item["score"] for item in self.last_top_candidates},
                    reason=f"auto_tagged:{len(selected)}",
                )
            )
            return self._finalize_auto_tag(
                selected,
                method=method,
                trace=trace,
                candidates_evaluated=candidates_evaluated,
                tree=tree,
                calibration=eff_calibration if p.calibrate_after_selection else None,
            )

        # 5. Sibling ambiguity backoff (when policy prefers immediate parent backoff or no System 2)
        if (
            sibling_amb is not None
            and p.sibling_backoff_enabled
            and (self._system2 is None or not p.prefer_system2_over_backoff)
        ):
            parent_node, competing_kids = sibling_amb
            parent_conf = max(
                float(coherent_scores.get(parent_node.id, 0.0)),
                _noisy_or(competing_kids[0][1], competing_kids[1][1]),
            )
            self.last_top_candidates = self._build_top_candidates_payload(coherent_scores, tree)
            trace.append(
                DrillStep(
                    level=len(trace),
                    scope="dual_decision",
                    candidates_count=len(competing_kids),
                    chosen=parent_node.id,
                    score=parent_conf,
                    scores={n.id: round(sc, 4) for n, sc in competing_kids},
                    reason=f"parent_backoff:{parent_node.id}",
                )
            )
            return self._finalize_auto_tag(
                [(parent_node, parent_conf)],
                method="dual:parent_backoff",
                trace=trace,
                candidates_evaluated=candidates_evaluated,
                tree=tree,
                calibration=eff_calibration if p.calibrate_after_selection else None,
            )

        # 6. Escalate ONLY top-K candidate paths + top-K nearest kNN verified examples to System 2.
        if self._system2 is not None:
            # System 2 returns probabilities. Blend in that scale and retain its
            # probability policy even when System 1 selected on raw similarities.
            p = self._probability_policy
            shortlist = self._select_escalation_shortlist(coherent_scores, tree, hint=hint)
            nearest = (
                knn_res.nearest_examples[: p.escalate_memory_k]
                if knn_res is not None
                else []
            )
            s2_decision = self._system2.resolve(
                title, description, shortlist, nearest, tree
            )
            candidates_evaluated += len(shortlist)
            if s2_decision is not None:
                trace.append(
                    DrillStep(
                        level=len(trace),
                        scope="dual_system2",
                        candidates_count=len(shortlist),
                        chosen=max(s2_decision.node_scores.items(), key=lambda kv: kv[1])[0]
                        if s2_decision.node_scores
                        else None,
                        score=max(s2_decision.node_scores.values(), default=s2_decision.abstain_score),
                        scores={k: round(v, 4) for k, v in s2_decision.node_scores.items()},
                        reason=f"{s2_decision.reason},abstain={s2_decision.abstain_score:.2f}",
                    )
                )
                if s2_decision.abstain_score >= p.abstain_threshold:
                    return self._finalize_needs_context(
                        reason="system2_abstain",
                        confidence=s2_decision.abstain_score,
                        scores=coherent_scores,
                        trace=trace,
                        candidates_evaluated=candidates_evaluated,
                        tree=tree,
                    )

                # Merge System-2 scores onto pre-coherence calibrated_raw (and dampen omitted
                # shortlist nodes) before re-enforcing C-HMCNN coherence so stale propagated
                # parent scores cannot leak as phantom secondary tags.
                shortlist_ids = {n.id for n in shortlist}
                # An unreviewed, below-gate raw candidate must not be promoted by
                # calibration when System 2 rejects the candidates it actually saw.
                merged_s2 = {
                    nid: _apply_calibration(val, eff_calibration, min_raw_score=p.min_raw_score_for_calibration)
                    if self.policy.calibrate_after_selection and nid in shortlist_ids else val
                    for nid, val in calibrated_raw.items()
                }
                w2 = p.system2_weight
                for nid in shortlist_ids | set(s2_decision.node_scores.keys()):
                    if nid in merged_s2:
                        s2_val = float(s2_decision.node_scores.get(nid, 0.0))
                        merged_s2[nid] = (1.0 - w2) * merged_s2[nid] + w2 * s2_val
                coherent_s2 = enforce_hierarchy_coherence(merged_s2, tree)

                s2_selected = select_multilabel_nodes(
                    coherent_s2,
                    tree,
                    primary_threshold=p.system2_auto_threshold,
                    secondary_threshold=p.secondary_threshold,
                    secondary_min_ratio=p.secondary_min_ratio,
                    max_tags=p.max_tags,
                    specificity_ratio=p.specificity_ratio,
                    allow_same_root_multi=p.allow_same_root_multi,
                )
                if s2_selected:
                    self.last_top_candidates = self._build_top_candidates_payload(coherent_s2, tree)
                    trace.append(
                        DrillStep(
                            level=len(trace),
                            scope="dual_decision",
                            candidates_count=len(s2_selected),
                            chosen=s2_selected[0][0].id,
                            score=s2_selected[0][1],
                            scores={item["node_id"]: item["score"] for item in self.last_top_candidates},
                            reason=f"system2_resolved:{len(s2_selected)}",
                        )
                    )
                    return self._finalize_auto_tag(
                        s2_selected,
                        method="dual:system2",
                        trace=trace,
                        candidates_evaluated=candidates_evaluated,
                        tree=tree,
                    )
                # Re-evaluate sibling ambiguity on post-S2 coherent scores (never use stale pre-S2 state).
                sibling_amb = self._detect_sibling_ambiguity(coherent_s2, tree, policy=p)
                if sibling_amb is not None and p.sibling_backoff_enabled:
                    parent_node, competing_kids = sibling_amb
                    parent_conf = max(
                        float(coherent_s2.get(parent_node.id, 0.0)),
                        _noisy_or(competing_kids[0][1], competing_kids[1][1]),
                    )
                    self.last_top_candidates = self._build_top_candidates_payload(coherent_s2, tree)
                    return self._finalize_auto_tag(
                        [(parent_node, parent_conf)],
                        method="dual:parent_backoff",
                        trace=trace,
                        candidates_evaluated=candidates_evaluated,
                        tree=tree,
                    )
                coherent_scores = coherent_s2

        # 7. Still uncertain -> clean needs_context with top_candidates for 1-tap UI confirm.
        top_score = max(coherent_scores.values(), default=0.0)
        reason = "sibling_ambiguity" if sibling_amb is not None else "low_confidence"
        return self._finalize_needs_context(
            reason=reason,
            confidence=top_score,
            scores=coherent_scores,
            trace=trace,
            candidates_evaluated=candidates_evaluated,
            tree=tree,
        )


register_classifier(
    "dual-system",
    lambda **kw: DualSystemClassifier(**kw),
    description="Atma Dual-System orchestrator (System-1 flat multi-label + Dynamic kNN + parent backoff + optional System-2).",
)
