"""OMNI-92: coarse_to_fine selection uses dense/sparse agreement where the dense ranking is weakest.

- A below-gate top-1 is answered only when a trusted content BM25+ hit sits on its branch;
  without one (errands, vague tasks) the classifier still abstains.
- Low-band answers carry their own method, so no coarse_to_fine Platt map lifts them to auto-tag.
- A near-tie across branches goes to the candidate the sparse retriever clearly backs.
"""

from __future__ import annotations

from utils.classifiers.base import SoulTreeView, TreeNode
from utils.classifiers.calibration import CalibratedClassifier, default_calibration_for
from utils.classifiers.coarse_to_fine import LOW_BAND_METHOD, CoarseToFineGraphClassifier
from utils.classifiers.flat_discriminative import NodeScoringResult, enforce_hierarchy_coherence
from utils.classifiers.memory import HashingTextEncoder


def _node(node_id: str, parent: str | None) -> TreeNode:
    category, *rest = node_id.split("/")
    names = tuple(part.replace("-", " ").title() for part in rest)
    return TreeNode(id=node_id, name=names[-1], category=category, parent=parent, path=names)


def _tree() -> SoulTreeView:
    nodes = [
        _node("physical/strength", None),
        _node("physical/strength/squats", "physical/strength"),
        _node("physical/strength/presses", "physical/strength"),
        _node("physical/endurance", None),
        _node("physical/endurance/running", "physical/endurance"),
        _node("physical/endurance/cycling", "physical/endurance"),
        _node("physical/sports", None),
        _node("physical/sports/track", "physical/sports"),
        _node("physical/sports/team", "physical/sports"),
        _node("financial/saving", None),
        _node("financial/saving/emergency", "financial/saving"),
        _node("financial/saving/goals", "financial/saving"),
    ]
    return SoulTreeView(name="sparse-agreement-tree", roots=("physical", "financial"), nodes=nodes)


class _FixedScores(CoarseToFineGraphClassifier):
    """Skips retrieval: ``classify`` selects from the given raw scores and sparse content hits."""

    def __init__(self, raw: dict[str, float], sparse: dict[str, float], *, abstain_reason: str | None,
                 **kwargs) -> None:
        super().__init__(bi_encoder=HashingTextEncoder(), **kwargs)
        self._raw = raw
        self._sparse = sparse
        self._abstain_reason = abstain_reason

    def score_nodes(self, title, description="", hint=None, tree=None):  # type: ignore[override]
        raw = {node.id: float(self._raw.get(node.id, 0.0)) for node in tree.nodes}
        return NodeScoringResult(
            raw_scores=raw,
            coherent_scores=enforce_hierarchy_coherence(raw, tree),
            abstain_reason=self._abstain_reason,
            method="coarse_to_fine:onnx",
            diagnostics={"sparse_content_scores": dict(self._sparse)},
        )


def test_low_band_top1_is_answered_when_sparse_hit_agrees() -> None:
    tree = _tree()
    clf = _FixedScores(
        {"physical/strength": 0.33, "physical/endurance/running": 0.30, "financial/saving": 0.27},
        {"physical/strength": 0.72, "financial/saving": 0.30},
        abstain_reason="ood_below_bi_floor",
    )
    result = clf.classify("get a pump in", tree=tree)
    assert result.node_id == "physical/strength"
    assert result.method == LOW_BAND_METHOD
    assert result.confidence < clf.primary_threshold
    assert result.abstain_reason is None
    assert result.secondary == ()
    assert result.trace[-1].scope == "sparse_agreement"


def test_low_band_sparse_hit_on_a_descendant_counts_as_agreement() -> None:
    tree = _tree()
    clf = _FixedScores(
        {"physical/strength": 0.34, "physical/sports/track": 0.20},
        {"physical/strength/squats": 0.50},
        abstain_reason="low_confidence",
    )
    assert clf.classify("leg session", tree=tree).node_id == "physical/strength"


def test_low_band_without_trusted_sparse_agreement_still_abstains() -> None:
    tree = _tree()
    raw = {"financial/saving/emergency": 0.32, "physical/sports/team": 0.25}
    # No content hit at all (vague task), a weak one, and a strong one on another branch.
    for sparse in ({}, {"financial/saving/emergency": 0.30}, {"physical/sports/team": 0.90}):
        result = _FixedScores(raw, sparse, abstain_reason="low_confidence").classify("buy stamps", tree=tree)
        assert result.method == "needs_context"
        assert result.node_id is None


def test_low_band_respects_floor_explicit_abstention_and_opt_out() -> None:
    tree = _tree()
    sparse = {"physical/strength": 0.9}
    below_floor = _FixedScores({"physical/strength": 0.25}, sparse, abstain_reason="low_confidence")
    assert below_floor.classify("x", tree=tree).node_id is None

    negated = _FixedScores({"physical/strength": 0.33}, sparse, abstain_reason="negated_intent")
    assert negated.classify("no lifting today", tree=tree).node_id is None

    disabled = _FixedScores({"physical/strength": 0.33}, sparse, abstain_reason="low_confidence",
                            low_band_floor=None)
    assert disabled.classify("x", tree=tree).node_id is None


def test_low_band_answer_is_never_lifted_by_coarse_to_fine_calibration() -> None:
    tree = _tree()
    clf = _FixedScores({"physical/strength": 0.36}, {"physical/strength": 0.72}, abstain_reason="low_confidence")
    for scorer in ("coarse_to_fine:onnx", "coarse_to_fine"):
        cal = default_calibration_for(scorer)
        # Applied, this map would lift the raw 0.36 over its own fitted auto-tag gate.
        assert cal is not None and cal.min_confidence is not None and cal.apply(0.36) >= cal.min_confidence
        result = CalibratedClassifier(clf, cal).classify("get a pump in", tree=tree)
        assert result.node_id == "physical/strength"
        assert result.confidence == clf.classify("get a pump in", tree=tree).confidence


def test_near_tie_goes_to_the_branch_the_sparse_retriever_backs() -> None:
    tree = _tree()
    raw = {"physical/sports/track": 0.495, "physical/endurance/running": 0.490, "physical/endurance": 0.35}
    clf = _FixedScores(raw, {"physical/endurance/running": 0.57, "physical/sports/track": 0.36}, abstain_reason=None)
    result = clf.classify("quick jog", tree=tree)
    assert result.node_id == "physical/endurance/running"
    assert result.method == "coarse_to_fine:onnx"
    assert result.confidence == 0.49
    assert [s.node_id for s in result.secondary] == ["physical/sports/track"]
    assert result.trace[-1].reason.startswith("sparse_tiebreak:")


def test_tiebreak_needs_a_real_tie_and_a_clear_sparse_lead() -> None:
    tree = _tree()
    sparse = {"physical/endurance/running": 0.57, "physical/sports/track": 0.36}
    # Not a tie: the dense top-1 leads by more than tie_margin.
    wide = _FixedScores({"physical/sports/track": 0.60, "physical/endurance/running": 0.49}, sparse,
                        abstain_reason=None)
    assert wide.classify("x", tree=tree).node_id == "physical/sports/track"
    # A tie, but the sparse lead is not clear.
    close = _FixedScores({"physical/sports/track": 0.495, "physical/endurance/running": 0.49},
                         {"physical/endurance/running": 0.57, "physical/sports/track": 0.45}, abstain_reason=None)
    assert close.classify("x", tree=tree).node_id == "physical/sports/track"
    # A tie whose rival sparse support is below the trusted threshold.
    weak = _FixedScores({"physical/sports/track": 0.495, "physical/endurance/running": 0.49},
                        {"physical/endurance/running": 0.40}, abstain_reason=None)
    assert weak.classify("x", tree=tree).node_id == "physical/sports/track"
    # The same branch never counts as a rival (child vs its parent).
    same = _FixedScores({"physical/endurance/running": 0.50, "physical/endurance": 0.49},
                        {"physical/endurance": 0.95}, abstain_reason=None)
    assert same.classify("x", tree=tree).node_id == "physical/endurance/running"
