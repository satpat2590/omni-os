"""Two-stage hierarchical Soul Tree classifier and pure task remapping."""

from __future__ import annotations

from copy import deepcopy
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
        top_examples = tuple(
            ex for child in top_children for ex in child.examples[:1]
        )[:4]
        local_hints: list[str] = []
        for node in descendants:
            local_hints.append(node.name)
            if node.description:
                local_hints.append(node.description)
            local_hints.extend(node.examples)
        choices.append(
            Choice(
                id=root,
                label=root,
                description=desc,
                outcome=outcome,
                examples=top_examples,
                path=(root,),
                local_hints=tuple(local_hints),
                is_root=True,
            )
        )
    return choices


def _build_child_choices(tree: SoulTreeView, category: str, parent_id: str | None) -> list[Choice]:
    children = tree.children_of(category, parent_id)
    choices: list[Choice] = []
    for node in children:
        descendants = tree.descendants_of(category, node.id)
        local_hints: list[str] = []
        for desc_node in descendants:
            local_hints.append(desc_node.name)
            if desc_node.description:
                local_hints.append(desc_node.description)
            local_hints.extend(desc_node.examples)
        choices.append(
            Choice(
                id=node.id,
                label=node.name,
                description=node.description,
                outcome=node.outcome,
                examples=node.examples,
                path=node.path,
                local_hints=tuple(local_hints),
                is_root=False,
            )
        )
    return choices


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
        root_probe_margin: float = 0.12,
        max_roots_to_probe: int = 2,
        abstain_threshold: float = 0.45,
        enable_catalog_fastpath: bool = True,
        fallback_scorer: LevelScorer | None = None,
        multi_root: bool = False,
        multi_min_score: float = 0.45,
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

    def _drill_branch(
        self,
        tree: SoulTreeView,
        root: str,
        task_text: str,
        title: str,
        description: str,
    ) -> tuple[TreeNode | None, float, list[DrillStep], int, str | None, str]:
        """Walk level-by-level inside a single root branch."""
        current_node: TreeNode | None = None
        current_score = 0.0
        steps: list[DrillStep] = []
        evaluated = 0
        stop_reason: str | None = None
        used_backend = self.scorer.name
        level = 1

        while True:
            parent_id = current_node.id if current_node is not None else None
            child_choices = _build_child_choices(tree, root, parent_id)
            if not child_choices:
                break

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
                break

            abstain_score = float(scores.get("abstain", 0.0))
            child_ids = {c.id for c in child_choices}
            ranked = sorted(
                ((cid, float(scores.get(cid, 0.0))) for cid in child_ids),
                key=lambda kv: (-kv[1], kv[0]),
            )
            best_id, best_score = ranked[0]
            second_score = ranked[1][1] if len(ranked) > 1 else 0.0
            step_scores = {cid: score for cid, score in ranked}
            if "abstain" in scores:
                step_scores["abstain"] = abstain_score

            # Stop if backend explicitly abstains at this level.
            if abstain_score >= self.abstain_threshold and abstain_score >= best_score:
                steps.append(
                    DrillStep(
                        level=level,
                        scope=scope,
                        candidates_count=len(child_choices),
                        chosen=None,
                        score=best_score,
                        scores=step_scores,
                        reason="abstain_at_level",
                    )
                )
                stop_reason = "abstain_at_level"
                break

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
                break

            # Stop at parent when two siblings tie tightly (ambiguous child choice).
            if len(ranked) > 1 and (best_score - second_score) < self.tie_margin:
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
                break

            # Clear winner: step down into this node.
            current_node = tree.get_node(best_id)
            current_score = best_score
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

        return current_node, current_score, steps, evaluated, stop_reason, used_backend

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
        if norm_hint is not None:
            shortlisted_roots: list[tuple[str, float]] = [(norm_hint, 1.0)]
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
        probed: list[tuple[float, str, TreeNode, float, list[DrillStep], str]] = []
        last_stop_reason: str | None = None

        for root_name, root_score in shortlisted_roots:
            node, node_score, branch_steps, eval_count, stop_reason, branch_backend = self._drill_branch(
                tree, root_name, task_text, title_clean, desc_clean
            )
            candidates_evaluated += eval_count
            trace.extend(branch_steps)
            used_backend = branch_backend
            if node is not None:
                combined_score = 0.40 * root_score + 0.60 * node_score
                probed.append((combined_score, root_name, node, node_score, branch_steps, branch_backend))
            else:
                last_stop_reason = stop_reason

        if not probed:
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

        probed.sort(key=lambda item: (-item[0], -len(item[2].path), item[2].id))
        secondary: tuple[ClassificationResult, ...] = ()
        if self.multi_root and len(probed) > 1 and probed[1][0] >= self.multi_min_score:
            s_combined, s_root, s_node, _, _, s_backend = probed[1]
            secondary = (
                ClassificationResult(
                    category=s_root,
                    path=list(s_node.path),
                    node_id=s_node.id,
                    confidence=round(max(0.0, min(1.0, s_combined)), 4),
                    method=f"hierarchical:{s_backend}",
                    tree_name=tree.name,
                ),
            )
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

        best_combined, chosen_root, chosen_node, _, _, winner_backend = probed[0]
        return ClassificationResult(
            category=chosen_root,
            path=list(chosen_node.path),
            node_id=chosen_node.id,
            confidence=round(max(0.0, min(1.0, best_combined)), 4),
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
