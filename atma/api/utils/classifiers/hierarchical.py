"""Two-stage hierarchical Soul Tree classifier and pure task remapping."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import math
from typing import Any, Iterable, Sequence

from .backends import (
    Choice,
    DecisionModelScorer,
    LLMBranchScorer,
    LevelScorer,
    LocalHybridScorer,
    detect_abstention_signal,
)
from .base import (
    ClassificationResult,
    DrillStep,
    SoulTreeClassifier,
    SoulTreeView,
    TreeNode,
    register_classifier,
)


def _build_root_choices(tree: SoulTreeView) -> list[Choice]:
    choices: list[Choice] = []
    for root in tree.roots:
        desc, outcome = tree.root_profile(root)
        top_children = tree.children_of(root, None)
        descendants = tree.descendants_of(root, None)
        child_names = tuple(child.name for child in top_children)
        # Take one representative example from every direct top-level branch (never truncate sub-branches).
        top_examples = tuple(
            child.examples[0] for child in top_children if child.examples
        )
        local_hints: list[str] = []
        for node in descendants:
            local_hints.append(node.name)
            if node.description:
                local_hints.append(node.description)
            local_hints.extend(node.includes)
            local_hints.extend(node.examples)
        choices.append(
            Choice(
                id=root,
                label=root,
                description=desc,
                outcome=outcome,
                examples=top_examples,
                path=(root,),
                child_names=child_names,
                local_hints=tuple(local_hints),
                is_root=True,
            )
        )
    return choices


def _build_child_choices(tree: SoulTreeView, category: str, parent_id: str | None) -> list[Choice]:
    children = tree.children_of(category, parent_id)
    choices: list[Choice] = []
    for node in children:
        direct_children = tree.children_of(category, node.id)
        child_names = tuple(ch.name for ch in direct_children)
        descendants = tree.descendants_of(category, node.id)
        local_hints: list[str] = []
        for desc_node in descendants:
            local_hints.append(desc_node.name)
            if desc_node.description:
                local_hints.append(desc_node.description)
            local_hints.extend(desc_node.includes)
            local_hints.extend(desc_node.examples)
        choices.append(
            Choice(
                id=node.id,
                label=node.name,
                description=node.description,
                outcome=node.outcome,
                examples=node.examples,
                path=node.path,
                child_names=child_names,
                includes=node.includes,
                excludes=node.excludes,
                local_hints=tuple(local_hints),
                is_root=False,
            )
        )
    return choices


def _aggregate_path_confidence(step_probs: Sequence[float]) -> float:
    """Aggregate all hop probabilities along a chosen path into a conservative path confidence.

    Combines the geometric mean and minimum of all step probabilities (root selection,
    every intermediate/leaf selection hop, and the stop-at-parent probability when stopping
    at an internal node):

        conf = 0.5 * geom_mean(p) + 0.5 * min(p)

    Properties:
    - Depth-invariant for uniform confidence: ``agg([p, p, p]) == p``.
    - Strictly reflects intermediate uncertainty: ``min(p) <= conf <= geom_mean(p)``, so a
      weak intermediate hop (e.g. ``0.35``) cannot be masked by a strong leaf score (``0.95``).
    - Monotone in every step probability and bounded in ``[0.0, 1.0]``.
    """
    if not step_probs:
        return 0.0
    clamped = [max(0.0, min(1.0, float(p))) for p in step_probs]
    min_p = min(clamped)
    if min_p <= 0.0:
        return 0.0
    geom_p = math.exp(sum(math.log(p) for p in clamped) / len(clamped))
    return max(0.0, min(1.0, 0.5 * geom_p + 0.5 * min_p))


def _is_simplex_scores(step_scores: dict[str, float]) -> bool:
    if not step_scores:
        return False
    total = sum(step_scores.values())
    return ("abstain" in step_scores and total <= 1.05) or (0.95 <= total <= 1.05)


def _conditional_pair_scores(
    step_scores: dict[str, float],
    id_a: str,
    id_b: str,
) -> tuple[float, float]:
    """Re-normalize two co-selected options against all non-selected mass (including abstain).

    In a probability-simplex choice distribution (softmax over siblings/roots + abstain),
    a genuine two-tag task splits mass (~0.50 / ~0.50) across the two selected branches.
    Scoring each selected branch conditional on excluding its co-selected partner
    (``p_a / (p_a + residual)``) prevents legitimate two-tag splits from collapsing into
    artificially low confidence while still penalizing mass on ``abstain`` or other choices.
    Independent non-simplex similarity scorers keep their raw scores unchanged.
    """
    sa = max(0.0, min(1.0, float(step_scores.get(id_a, 0.0))))
    sb = max(0.0, min(1.0, float(step_scores.get(id_b, 0.0))))
    if not _is_simplex_scores(step_scores):
        return sa, sb
    total = sum(step_scores.values())
    residual = max(0.0, max(total, 1.0) - sa - sb)
    eff_a = sa / (sa + residual) if (sa + residual) > 0.0 else sa
    eff_b = sb / (sb + residual) if (sb + residual) > 0.0 else sb
    return max(0.0, min(1.0, eff_a)), max(0.0, min(1.0, eff_b))


@dataclass(frozen=True)
class _BranchCandidate:
    root: str
    node: TreeNode
    step_probs: tuple[float, ...]
    backend: str


def _resolve_scorer(scorer: LevelScorer | str, kwargs: dict[str, Any]) -> LevelScorer:
    if not isinstance(scorer, str):
        return scorer
    key = scorer.strip().lower()
    if key == "local":
        return LocalHybridScorer(**kwargs)
    if key == "decision":
        return DecisionModelScorer(**kwargs)
    if key == "llm":
        return LLMBranchScorer(**kwargs)
    raise ValueError(f"Unknown scorer backend '{scorer}'. Choose one of: local, decision, llm.")


class HierarchicalClassifier:
    """Two-stage hierarchical classifier keeping candidate context O(branch_width).

    Stage 0: Exact standalone catalog/example fast-path (when description is empty).
    Stage 1: Root category routing across the Soul Tree roots (top-1 or top-2 probe).
    Stage 2: Iterative level-by-level subtree drill-down with internal-node stop and abstention.
    """

    def __init__(
        self,
        scorer: LevelScorer | str = "local",
        *,
        name: str | None = None,
        root_threshold: float = 0.28,
        child_threshold: float = 0.30,
        tie_margin: float = 0.06,
        root_probe_margin: float = 0.35,
        max_roots_to_probe: int = 2,
        abstain_threshold: float = 0.45,
        enable_catalog_fastpath: bool = True,
        fallback_scorer: LevelScorer | None = None,
        multi_root: bool = False,
        multi_min_score: float = 0.45,
        secondary_min_ratio: float = 0.85,
        max_secondary: int = 1,
        **scorer_kwargs: Any,
    ) -> None:
        self.scorer: LevelScorer = _resolve_scorer(scorer, scorer_kwargs)
        self.fallback_scorer = fallback_scorer
        self.name = name or f"hierarchical:{self.scorer.name}"
        self.root_threshold = float(root_threshold)
        self.child_threshold = float(child_threshold)
        self.tie_margin = float(tie_margin)
        self.root_probe_margin = float(root_probe_margin)
        self.max_roots_to_probe = max(1, int(max_roots_to_probe))
        self.abstain_threshold = float(abstain_threshold)
        self.enable_catalog_fastpath = bool(enable_catalog_fastpath)
        # multi_root: when both probed roots reach a node scoring at least multi_min_score, the task
        # carries both tags (for example a skill and a venture) instead of abstaining on the tie.
        self.multi_root = bool(multi_root)
        self.multi_min_score = float(multi_min_score)
        self.secondary_min_ratio = float(secondary_min_ratio)
        self.max_secondary = max(0, int(max_secondary))

    def _score(
        self,
        task_text: str,
        choices: Sequence[Choice],
        context: dict[str, Any],
    ) -> tuple[dict[str, float] | None, str]:
        scores = self.scorer.score_choices(task_text, choices, context=context)
        if scores is not None:
            return scores, self.scorer.name
        if self.fallback_scorer is not None:
            fallback_scores = self.fallback_scorer.score_choices(task_text, choices, context=context)
            if fallback_scores is not None:
                return fallback_scores, self.fallback_scorer.name
        return None, self.scorer.name

    def _should_probe_sibling_pair(
        self,
        step_scores: dict[str, float],
        best_score: float,
        second_score: float,
    ) -> bool:
        if not self.multi_root or second_score < self.child_threshold:
            return False
        if _is_simplex_scores(step_scores):
            return (
                (best_score - second_score) <= self.root_probe_margin
                and second_score >= 0.45 * best_score
            )
        return (
            second_score >= self.multi_min_score
            and (best_score - second_score) <= max(self.tie_margin, 0.12)
        )

    def _drill_subtree(
        self,
        tree: SoulTreeView,
        root: str,
        current_node: TreeNode | None,
        level: int,
        step_probs: tuple[float, ...],
        task_text: str,
        title: str,
        description: str,
        *,
        allow_split: bool,
        allow_tie_probe: bool = True,
        used_backend: str,
        parent_score: float | None = None,
    ) -> tuple[list[_BranchCandidate], list[DrillStep], int, str | None, str]:
        """Recursively walk inside a root branch, tracking all step probabilities and optional same-root splits."""
        steps: list[DrillStep] = []
        evaluated = 0
        stop_reason: str | None = None

        while True:
            parent_id = current_node.id if current_node is not None else None
            child_choices = _build_child_choices(tree, root, parent_id)
            if not child_choices:
                if current_node is not None:
                    return (
                        [_BranchCandidate(root=root, node=current_node, step_probs=step_probs, backend=used_backend)],
                        steps,
                        evaluated,
                        stop_reason,
                        used_backend,
                    )
                return [], steps, evaluated, stop_reason, used_backend

            scope = parent_id or root
            ctx = {
                "level": level,
                "scope": scope,
                "root": root,
                "parent": current_node.name if current_node is not None else None,
                "parent_id": parent_id,
                "title": title,
                "description": description,
            }
            scores, used_backend = self._score(task_text, child_choices, ctx)
            evaluated += len(child_choices)

            if scores is None:
                steps.append(
                    DrillStep(
                        level=level,
                        scope=scope,
                        candidates_count=len(child_choices),
                        chosen=None,
                        score=0.0,
                        scores={},
                        reason="backend_unavailable",
                    )
                )
                stop_reason = "backend_unavailable"
                if current_node is not None:
                    return (
                        [_BranchCandidate(root=root, node=current_node, step_probs=step_probs, backend=used_backend)],
                        steps,
                        evaluated,
                        stop_reason,
                        used_backend,
                    )
                return [], steps, evaluated, stop_reason, used_backend

            abstain_score = float(scores.get("abstain", 0.0))
            child_ids = {c.id for c in child_choices}
            ranked = sorted(
                ((cid, float(scores.get(cid, 0.0))) for cid in child_ids),
                key=lambda kv: (-kv[1], kv[0]),
            )
            best_id, best_score = ranked[0]
            second_id, second_score = ranked[1] if len(ranked) > 1 else (None, 0.0)
            step_scores = {cid: score for cid, score in ranked}
            if "abstain" in scores:
                step_scores["abstain"] = abstain_score

            # Stop if backend explicitly abstains (STOP HERE at parent) at this level.
            if abstain_score >= self.abstain_threshold and abstain_score >= best_score:
                steps.append(
                    DrillStep(
                        level=level,
                        scope=scope,
                        candidates_count=len(child_choices),
                        chosen=None,
                        score=abstain_score,
                        scores=step_scores,
                        reason="abstain_at_level",
                    )
                )
                stop_reason = "abstain_at_level"
                if current_node is not None:
                    parent_evidence = (
                        parent_score
                        if parent_score is not None
                        else (step_probs[-1] if step_probs else abstain_score)
                    )
                    effective_stop = max(0.0, min(1.0, min(abstain_score, parent_evidence)))
                    return (
                        [
                            _BranchCandidate(
                                root=root,
                                node=current_node,
                                step_probs=(*step_probs, effective_stop),
                                backend=used_backend,
                            )
                        ],
                        steps,
                        evaluated,
                        stop_reason,
                        used_backend,
                    )
                return [], steps, evaluated, stop_reason, used_backend

            # Stop at parent when no child clears the minimum confidence threshold.
            if best_score < self.child_threshold:
                reason = "stop_at_parent" if current_node is not None else "below_child_threshold"
                steps.append(
                    DrillStep(
                        level=level,
                        scope=scope,
                        candidates_count=len(child_choices),
                        chosen=None,
                        score=best_score,
                        scores=step_scores,
                        reason=reason,
                    )
                )
                stop_reason = reason
                if current_node is not None:
                    parent_evidence = (
                        parent_score
                        if parent_score is not None
                        else (step_probs[-1] if step_probs else 1.0)
                    )
                    if "abstain" in scores:
                        stop_prob = max(0.0, min(1.0, min(abstain_score, parent_evidence)))
                    else:
                        # Absence of matching children must never inflate a weak parent match
                        # past the auto-tag gate: scale stop evidence by parent support.
                        raw_stop = max(0.0, min(1.0, 1.0 - best_score))
                        stop_prob = max(0.0, min(1.0, parent_evidence * raw_stop))
                    return (
                        [
                            _BranchCandidate(
                                root=root,
                                node=current_node,
                                step_probs=(*step_probs, stop_prob),
                                backend=used_backend,
                            )
                        ],
                        steps,
                        evaluated,
                        stop_reason,
                        used_backend,
                    )
                return [], steps, evaluated, stop_reason, used_backend

            # Same-root multi-tag: when enabled and two siblings share strong support, probe both.
            if (
                allow_split
                and second_id is not None
                and self._should_probe_sibling_pair(step_scores, best_score, second_score)
            ):
                first_node = tree.get_node(best_id)
                second_node = tree.get_node(second_id)
                eff_a, eff_b = _conditional_pair_scores(step_scores, best_id, second_id)
                steps.append(
                    DrillStep(
                        level=level,
                        scope=scope,
                        candidates_count=len(child_choices),
                        chosen=best_id,
                        score=best_score,
                        scores=step_scores,
                        reason="shortlisted_top_2_siblings",
                    )
                )
                cands_a, steps_a, eval_a, stop_a, backend_a = self._drill_subtree(
                    tree,
                    root,
                    first_node,
                    level + 1,
                    (),
                    task_text,
                    title,
                    description,
                    allow_split=False,
                    allow_tie_probe=False,
                    used_backend=used_backend,
                    parent_score=eff_a,
                )
                cands_b, steps_b, eval_b, stop_b, backend_b = self._drill_subtree(
                    tree,
                    root,
                    second_node,
                    level + 1,
                    (),
                    task_text,
                    title,
                    description,
                    allow_split=False,
                    allow_tie_probe=False,
                    used_backend=used_backend,
                    parent_score=eff_b,
                )
                steps.extend(steps_a)
                steps.extend(steps_b)
                evaluated += eval_a + eval_b

                if cands_a and cands_b:
                    cand_a = cands_a[0]
                    cand_b = cands_b[0]
                    probs_a = (*step_probs, eff_a, *cand_a.step_probs)
                    probs_b = (*step_probs, eff_b, *cand_b.step_probs)
                    conf_b = _aggregate_path_confidence(probs_b)
                    sub_b_ok = (not cand_b.step_probs) or (_aggregate_path_confidence(cand_b.step_probs) >= self.multi_min_score)
                    if conf_b >= self.multi_min_score and sub_b_ok:
                        return (
                            [
                                _BranchCandidate(root=root, node=cand_a.node, step_probs=probs_a, backend=backend_a),
                                _BranchCandidate(root=root, node=cand_b.node, step_probs=probs_b, backend=backend_b),
                            ],
                            steps,
                            evaluated,
                            None,
                            backend_a,
                        )
                    # Second sibling did not clear multi_min_score; keep first with raw score unless tight tie.
                    if (best_score - second_score) < self.tie_margin and current_node is not None:
                        return (
                            [_BranchCandidate(root=root, node=current_node, step_probs=step_probs, backend=used_backend)],
                            steps,
                            evaluated,
                            "ambiguous_children_tie",
                            used_backend,
                        )
                    return (
                        [
                            _BranchCandidate(
                                root=root,
                                node=cand_a.node,
                                step_probs=(*step_probs, best_score, *cand_a.step_probs),
                                backend=backend_a,
                            )
                        ],
                        steps,
                        evaluated,
                        stop_a,
                        backend_a,
                    )
                if cands_a:
                    cand_a = cands_a[0]
                    return (
                        [
                            _BranchCandidate(
                                root=root,
                                node=cand_a.node,
                                step_probs=(*step_probs, best_score, *cand_a.step_probs),
                                backend=backend_a,
                            )
                        ],
                        steps,
                        evaluated,
                        stop_a,
                        backend_a,
                    )
                if cands_b:
                    cand_b = cands_b[0]
                    return (
                        [
                            _BranchCandidate(
                                root=root,
                                node=cand_b.node,
                                step_probs=(*step_probs, second_score, *cand_b.step_probs),
                                backend=backend_b,
                            )
                        ],
                        steps,
                        evaluated,
                        stop_b,
                        backend_b,
                    )
                return [], steps, evaluated, stop_a or stop_b, used_backend

            # When two internal sibling branches tie tightly, probe one level deeper (bounded
            # once per branch) before giving up: large multi-child pillars often tie on coarse
            # descendant hints even when one branch has a decisive child match.
            if len(ranked) > 1 and (best_score - second_score) < self.tie_margin:
                if (
                    allow_tie_probe
                    and second_id is not None
                    and (
                        bool(tree.children_of(root, best_id))
                        or bool(tree.children_of(root, second_id))
                    )
                ):
                    first_node = tree.get_node(best_id)
                    second_node = tree.get_node(second_id)
                    cands_a, steps_a, eval_a, stop_a, backend_a = self._drill_subtree(
                        tree,
                        root,
                        first_node,
                        level + 1,
                        (),
                        task_text,
                        title,
                        description,
                        allow_split=False,
                        allow_tie_probe=False,
                        used_backend=used_backend,
                        parent_score=best_score,
                    )
                    cands_b, steps_b, eval_b, stop_b, backend_b = self._drill_subtree(
                        tree,
                        root,
                        second_node,
                        level + 1,
                        (),
                        task_text,
                        title,
                        description,
                        allow_split=False,
                        allow_tie_probe=False,
                        used_backend=used_backend,
                        parent_score=second_score,
                    )
                    evaluated += eval_a + eval_b
                    cand_a = cands_a[0] if cands_a else None
                    cand_b = cands_b[0] if cands_b else None
                    conf_a = (
                        _aggregate_path_confidence((best_score, *cand_a.step_probs))
                        if cand_a is not None
                        else 0.0
                    )
                    conf_b = (
                        _aggregate_path_confidence((second_score, *cand_b.step_probs))
                        if cand_b is not None
                        else 0.0
                    )
                    winner: tuple[str, float, _BranchCandidate, list[DrillStep], str | None, str] | None = None
                    if cand_a is not None and (cand_b is None or (conf_a - conf_b) >= self.tie_margin):
                        winner = (best_id, best_score, cand_a, steps_a, stop_a, backend_a)
                    elif cand_b is not None and (cand_a is None or (conf_b - conf_a) >= self.tie_margin):
                        winner = (second_id, second_score, cand_b, steps_b, stop_b, backend_b)
                    if winner is not None:
                        win_id, win_score, win_cand, win_steps, win_stop, win_backend = winner
                        steps.append(
                            DrillStep(
                                level=level,
                                scope=scope,
                                candidates_count=len(child_choices),
                                chosen=win_id,
                                score=win_score,
                                scores=step_scores,
                                reason="disambiguated_tie",
                            )
                        )
                        steps.extend(win_steps)
                        return (
                            [
                                _BranchCandidate(
                                    root=root,
                                    node=win_cand.node,
                                    step_probs=(*step_probs, win_score, *win_cand.step_probs),
                                    backend=win_backend,
                                )
                            ],
                            steps,
                            evaluated,
                            win_stop,
                            win_backend,
                        )

                reason = "ambiguous_children_tie"
                steps.append(
                    DrillStep(
                        level=level,
                        scope=scope,
                        candidates_count=len(child_choices),
                        chosen=None,
                        score=best_score,
                        scores=step_scores,
                        reason=reason,
                    )
                )
                stop_reason = reason
                if current_node is not None:
                    return (
                        [_BranchCandidate(root=root, node=current_node, step_probs=step_probs, backend=used_backend)],
                        steps,
                        evaluated,
                        stop_reason,
                        used_backend,
                    )
                return [], steps, evaluated, stop_reason, used_backend

            # Clear winner: step down into this node and preserve its step probability.
            current_node = tree.get_node(best_id)
            parent_score = best_score
            step_probs = (*step_probs, best_score)
            steps.append(
                DrillStep(
                    level=level,
                    scope=scope,
                    candidates_count=len(child_choices),
                    chosen=best_id,
                    score=best_score,
                    scores=step_scores,
                    reason="selected",
                )
            )
            level += 1

    def _drill_branch(
        self,
        tree: SoulTreeView,
        root: str,
        task_text: str,
        title: str,
        description: str,
    ) -> tuple[list[_BranchCandidate], list[DrillStep], int, str | None, str]:
        """Walk level-by-level inside a single root branch (supporting same-root multi-tag when enabled)."""
        return self._drill_subtree(
            tree=tree,
            root=root,
            current_node=None,
            level=1,
            step_probs=(),
            task_text=task_text,
            title=title,
            description=description,
            allow_split=self.multi_root,
            used_backend=self.scorer.name,
        )

    def classify(
        self,
        title: str,
        description: str = "",
        hint: str | None = None,
        tree: SoulTreeView | None = None,
    ) -> ClassificationResult:
        if not title or not title.strip():
            raise ValueError("Enter a task title.")

        title_clean = title.strip()
        desc_clean = (description or "").strip()
        tree = tree or SoulTreeView.load_default()

        norm_hint: str | None = None
        if hint is not None and str(hint).strip():
            norm_hint = str(hint).strip().lower()
            if norm_hint not in tree.roots:
                raise ValueError(f"Unknown root hint '{hint}'. Expected one of {list(tree.roots)}.")

        # Stage 0: Exact standalone catalog/example fast-path.
        if self.enable_catalog_fastpath and not desc_clean:
            exact = tree.exact_activity_match(title_clean, hint=norm_hint)
            if exact is not None:
                return ClassificationResult(
                    category=exact.category,
                    path=list(exact.path),
                    node_id=exact.id,
                    confidence=1.0,
                    method="catalog",
                    trace=[
                        DrillStep(
                            level=0,
                            scope="catalog",
                            candidates_count=1,
                            chosen=exact.id,
                            score=1.0,
                            scores={exact.id: 1.0},
                            reason="exact_example_match",
                        )
                    ],
                    abstain_reason=None,
                    candidates_evaluated=1,
                    tree_name=tree.name,
                )

        task_text = f"{title_clean}. {desc_clean}" if desc_clean else title_clean
        trace: list[DrillStep] = []
        candidates_evaluated = 0
        used_backend = self.scorer.name

        # Stage 1: Root Category Routing.
        root_step_scores: dict[str, float] = {}
        if norm_hint is not None:
            shortlisted_roots: list[tuple[str, float]] = [(norm_hint, 1.0)]
            root_step_scores = {norm_hint: 1.0}
            candidates_evaluated += 1
            trace.append(
                DrillStep(
                    level=0,
                    scope="roots",
                    candidates_count=1,
                    chosen=norm_hint,
                    score=1.0,
                    scores={norm_hint: 1.0},
                    reason="explicit_hint",
                )
            )
        else:
            root_choices = _build_root_choices(tree)
            root_ctx = {
                "level": 0,
                "scope": "roots",
                "title": title_clean,
                "description": desc_clean,
            }
            root_scores, used_backend = self._score(task_text, root_choices, root_ctx)
            candidates_evaluated += len(root_choices)

            if root_scores is None:
                trace.append(
                    DrillStep(
                        level=0,
                        scope="roots",
                        candidates_count=len(root_choices),
                        chosen=None,
                        score=0.0,
                        scores={},
                        reason="backend_unavailable",
                    )
                )
                return ClassificationResult(
                    category="unclassified",
                    path=[],
                    node_id=None,
                    confidence=0.0,
                    method="needs_context",
                    trace=trace,
                    abstain_reason="backend_unavailable",
                    candidates_evaluated=candidates_evaluated,
                    tree_name=tree.name,
                )

            abstain_score = float(root_scores.get("abstain", 0.0))
            ranked_roots = sorted(
                ((r, float(root_scores.get(r, 0.0))) for r in tree.roots),
                key=lambda kv: (-kv[1], kv[0]),
            )
            best_root, best_root_score = ranked_roots[0]
            step_scores = {r: s for r, s in ranked_roots}
            if "abstain" in root_scores:
                step_scores["abstain"] = abstain_score
            root_step_scores = step_scores

            if abstain_score >= self.abstain_threshold and abstain_score >= best_root_score:
                signal = detect_abstention_signal(title_clean, desc_clean) or "abstain_at_root"
                trace.append(
                    DrillStep(
                        level=0,
                        scope="roots",
                        candidates_count=len(root_choices),
                        chosen=None,
                        score=best_root_score,
                        scores=step_scores,
                        reason=signal,
                    )
                )
                return ClassificationResult(
                    category="unclassified",
                    path=[],
                    node_id=None,
                    confidence=0.0,
                    method="needs_context",
                    trace=trace,
                    abstain_reason=signal,
                    candidates_evaluated=candidates_evaluated,
                    tree_name=tree.name,
                )

            if best_root_score < self.root_threshold:
                trace.append(
                    DrillStep(
                        level=0,
                        scope="roots",
                        candidates_count=len(root_choices),
                        chosen=None,
                        score=best_root_score,
                        scores=step_scores,
                        reason="low_root_confidence",
                    )
                )
                return ClassificationResult(
                    category="unclassified",
                    path=[],
                    node_id=None,
                    confidence=round(best_root_score, 4),
                    method="needs_context",
                    trace=trace,
                    abstain_reason="low_root_confidence",
                    candidates_evaluated=candidates_evaluated,
                    tree_name=tree.name,
                )

            # Shortlist top-1 root, or top-2 when the runner-up is within root_probe_margin.
            shortlisted_roots = [(best_root, best_root_score)]
            if (
                self.max_roots_to_probe >= 2
                and len(ranked_roots) > 1
                and ranked_roots[1][1] >= self.root_threshold
                and (best_root_score - ranked_roots[1][1]) <= self.root_probe_margin
            ):
                shortlisted_roots.append(ranked_roots[1])

            trace.append(
                DrillStep(
                    level=0,
                    scope="roots",
                    candidates_count=len(root_choices),
                    chosen=best_root,
                    score=best_root_score,
                    scores=step_scores,
                    reason="shortlisted_top_2" if len(shortlisted_roots) > 1 else "selected",
                )
            )

        # Stage 2: Iterative subtree drill-down inside shortlisted root(s).
        by_root: dict[str, list[_BranchCandidate]] = {}
        root_raw_scores: dict[str, float] = {r: s for r, s in shortlisted_roots}
        last_stop_reason: str | None = None

        for root_name, _ in shortlisted_roots:
            branch_cands, branch_steps, eval_count, stop_reason, branch_backend = self._drill_branch(
                tree, root_name, task_text, title_clean, desc_clean
            )
            candidates_evaluated += eval_count
            trace.extend(branch_steps)
            used_backend = branch_backend
            if branch_cands:
                by_root[root_name] = branch_cands
            else:
                last_stop_reason = stop_reason

        if not by_root:
            return ClassificationResult(
                category=norm_hint or "unclassified",
                path=[],
                node_id=None,
                confidence=0.0,
                method="needs_context",
                trace=trace,
                abstain_reason=last_stop_reason or "no_supported_branch",
                candidates_evaluated=candidates_evaluated,
                tree_name=tree.name,
            )

        # Compute effective root scores: if multi_root co-selects two valid roots, evaluate each
        # root conditional on excluding its co-selected partner so ~0.50/0.50 simplex splits are
        # not artificially crushed before calibration.
        effective_root_scores: dict[str, float] = dict(root_raw_scores)
        active_roots = [r for r, _ in shortlisted_roots if r in by_root]
        if self.multi_root and len(active_roots) >= 2:
            r1, r2 = active_roots[0], active_roots[1]
            eff_r1, eff_r2 = _conditional_pair_scores(root_step_scores, r1, r2)
            best_r1_branch = max(_aggregate_path_confidence(c.step_probs) for c in by_root[r1])
            best_r2_branch = max(_aggregate_path_confidence(c.step_probs) for c in by_root[r2])
            best_r1_cond = max(_aggregate_path_confidence((eff_r1, *c.step_probs)) for c in by_root[r1])
            best_r2_cond = max(_aggregate_path_confidence((eff_r2, *c.step_probs)) for c in by_root[r2])
            if (
                best_r1_branch >= self.multi_min_score
                and best_r2_branch >= self.multi_min_score
                and best_r1_cond >= self.multi_min_score
                and best_r2_cond >= self.multi_min_score
            ):
                effective_root_scores[r1] = eff_r1
                effective_root_scores[r2] = eff_r2

        probed: list[tuple[float, str, TreeNode, str]] = []
        seen_node_ids: set[str] = set()
        for root_name in active_roots:
            root_prob = effective_root_scores[root_name]
            for cand in by_root[root_name]:
                if cand.node.id in seen_node_ids:
                    continue
                seen_node_ids.add(cand.node.id)
                path_conf = _aggregate_path_confidence((root_prob, *cand.step_probs))
                probed.append((path_conf, root_name, cand.node, cand.backend))

        probed.sort(key=lambda item: (-item[0], -len(item[2].path), item[2].id))
        primary_conf = probed[0][0]
        min_secondary_conf = max(self.multi_min_score, self.secondary_min_ratio * primary_conf)
        secondary_list: list[ClassificationResult] = []
        if self.multi_root and len(probed) > 1 and self.max_secondary > 0:
            for s_conf, s_root, s_node, s_backend in probed[1:]:
                if len(secondary_list) >= self.max_secondary:
                    break
                if s_conf >= min_secondary_conf:
                    secondary_list.append(
                        ClassificationResult(
                            category=s_root,
                            path=list(s_node.path),
                            node_id=s_node.id,
                            confidence=round(max(0.0, min(1.0, s_conf)), 4),
                            method=f"hierarchical:{s_backend}",
                            tree_name=tree.name,
                        )
                    )
        secondary = tuple(secondary_list)
        if not secondary and len(probed) > 1 and (probed[0][0] - probed[1][0]) < self.tie_margin:
            return ClassificationResult(
                category=norm_hint or "unclassified",
                path=[],
                node_id=None,
                confidence=round(probed[0][0], 4),
                method="needs_context",
                trace=trace,
                abstain_reason="ambiguous_roots_tie",
                candidates_evaluated=candidates_evaluated,
                tree_name=tree.name,
            )

        best_conf, chosen_root, chosen_node, winner_backend = probed[0]
        return ClassificationResult(
            category=chosen_root,
            path=list(chosen_node.path),
            node_id=chosen_node.id,
            confidence=round(max(0.0, min(1.0, best_conf)), 4),
            method=f"hierarchical:{winner_backend}",
            trace=trace,
            abstain_reason=None,
            candidates_evaluated=candidates_evaluated,
            tree_name=tree.name,
            secondary=secondary,
        )


def remap_tasks(
    tasks: Iterable[dict[str, Any]],
    tree: SoulTreeView,
    classifier: SoulTreeClassifier,
    *,
    preserve_hint: bool = False,
) -> list[dict[str, Any]]:
    """Pure dry-run remapping of any task list onto a target Soul Tree.

    Never mutates the input task records (whether completed, pending, or active),
    demonstrating clean decoupling between task history and Soul Tree taxonomies.
    """
    proposals: list[dict[str, Any]] = []
    for task in tasks:
        # Defensive copy of previous metadata so callers cannot mutate inputs via the result.
        prev_path = list(task.get("path") or [])
        prev_category = task.get("category")
        prev_node_id = task.get("node_id")

        title = str(task.get("title") or "")
        description = str(task.get("description") or "")
        hint = None
        if preserve_hint and task.get("category") in tree.roots:
            hint = task.get("category")

        result = classifier.classify(
            title=title,
            description=description,
            hint=hint,
            tree=tree,
        )
        changed = (prev_category != result.category) or (prev_path != list(result.path))
        proposals.append(
            {
                "task_id": task.get("id"),
                "title": title,
                "status": task.get("status"),
                "previous": deepcopy(
                    {
                        "category": prev_category,
                        "path": prev_path,
                        "node_id": prev_node_id,
                    }
                ),
                "proposed": {
                    "category": result.category,
                    "path": list(result.path),
                    "node_id": result.node_id,
                    "confidence": result.confidence,
                    "method": result.method,
                    "abstain_reason": result.abstain_reason,
                },
                "changed": changed,
                "candidates_evaluated": result.candidates_evaluated,
                "tree_name": tree.name,
            }
        )
    return proposals


def register_builtin_classifiers() -> None:
    """Register the built-in hierarchical classifier backends."""
    register_classifier(
        "local",
        lambda **kw: HierarchicalClassifier("local", **kw),
        description="Zero-cost offline two-stage hierarchical classifier (lexical/stem/n-gram + optional ONNX).",
    )
    register_classifier(
        "decision",
        lambda **kw: HierarchicalClassifier("decision", **kw),
        description="Bounded-choice two-stage decision-model classifier via omnikit.jev (Clef/Jev compatible).",
    )
    register_classifier(
        "llm",
        lambda **kw: HierarchicalClassifier("llm", **kw),
        description="Branch-scoped two-stage LLM classifier via omnikit.providers.complete.",
    )
    register_classifier(
        "hierarchical",
        lambda **kw: HierarchicalClassifier(**kw),
        description="Configurable two-stage hierarchical classifier (pass scorer='local'|'decision'|'llm').",
    )


register_builtin_classifiers()
