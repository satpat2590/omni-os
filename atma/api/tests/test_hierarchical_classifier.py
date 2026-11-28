"""Comprehensive tests for Atma's swappable two-stage hierarchical classifier."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from utils.classifiers import (
    ClassificationResult,
    DecisionModelScorer,
    DrillStep,
    HierarchicalClassifier,
    LLMBranchScorer,
    LocalHybridScorer,
    SoulTreeView,
    get_classifier,
    list_classifiers,
    register_classifier,
    remap_tasks,
)
from utils.classifiers.base import _fallback_parse_soul_tree_yaml
from utils.classifiers.eval import evaluate, load_benchmark


SAMPLE_OMNI_YAML = """\
version: 1
name: test-omni-soul-tree
roots: [physical, mental, financial, social]
nodes:
  - id: physical/strength-training
    name: Strength Training
    category: physical
    parent: null
    description: Resistance exercises to build muscular strength.
    outcome: I intend to build strength through resistance training.
    examples:
      - Lift weights
      - Do strength training
    governance: null
  - id: physical/strength-training/deadlifts
    name: Deadlifts
    category: physical
    parent: physical/strength-training
    description: Barbell deadlift hinge movement.
    outcome: I intend to perform deadlifts.
    examples:
      - Do deadlifts
    governance: null
  - id: physical/strength-training/squats
    name: Squats
    category: physical
    parent: physical/strength-training
    description: Lower-body squat training.
    outcome: I intend to perform squats.
    examples:
      - Do squats
    governance: null
  - id: mental/languages
    name: Languages
    category: mental
    parent: null
    description: Practicing and acquiring human languages.
    outcome: I intend to practice or learn a language.
    examples:
      - Practice a language
    governance: null
  - id: mental/languages/japanese
    name: Japanese
    category: mental
    parent: mental/languages
    description: Learning and practicing the Japanese language.
    outcome: I intend to study Japanese.
    examples:
      - Practice Japanese
    governance: null
  - id: mental/languages/japanese/hiragana
    name: Hiragana
    category: mental
    parent: mental/languages/japanese
    description: Practicing the Japanese hiragana syllabary.
    outcome: I want to learn Japanese hiragana.
    examples:
      - Practice hiragana
      - Practice ひらがな
    governance: null
  - id: mental/languages/japanese/katakana
    name: Katakana
    category: mental
    parent: mental/languages/japanese
    description: Practicing the Japanese katakana syllabary.
    outcome: I want to learn Japanese katakana.
    examples:
      - Practice katakana
    governance: null
  - id: mental/computer-science
    name: Computer Science
    category: mental
    parent: null
    description: Software engineering, programming, and systems.
    outcome: I intend to study computer science.
    examples:
      - Practice Python algorithms
    governance: null
  - id: financial/investing
    name: Investing
    category: financial
    parent: null
    description: Long-term investing and portfolio management.
    outcome: I intend to manage my investments.
    examples:
      - Review my investments
    governance: null
  - id: social/networking
    name: Networking
    category: social
    parent: null
    description: Building professional relationships and connections.
    outcome: I intend to grow my professional network.
    examples:
      - Attend a networking event
    governance: null
"""

ALT_SOUL_TREE_YAML = """\
version: 1
name: custom-atelier-tree
roots: [body, craft, wealth, tribe]
nodes:
  - id: body/barbell
    name: Barbell
    category: body
    parent: null
    description: Heavy barbell lifting including deadlifts and squats.
    outcome: I intend to train with a barbell.
    examples:
      - Heavy barbell deadlift session
      - Back squats
    governance: null
  - id: body/cardio
    name: Cardio
    category: body
    parent: null
    description: Aerobic running, swimming, and cycling endurance.
    outcome: I intend to do aerobic cardio.
    examples:
      - Morning 5k jog
    governance: null
  - id: craft/polyglot
    name: Polyglot
    category: craft
    parent: null
    description: Human language study including Japanese hiragana and kanji.
    outcome: I intend to study a foreign language.
    examples:
      - Study Japanese hiragana
    governance: null
  - id: craft/polyglot/kana
    name: Kana
    category: craft
    parent: craft/polyglot
    description: Japanese hiragana and katakana scripts.
    outcome: I intend to drill Japanese kana scripts.
    examples:
      - Drill Japanese hiragana characters
    governance: null
  - id: wealth/portfolio
    name: Portfolio
    category: wealth
    parent: null
    description: Managing index ETFs, stocks, 401k, and investments.
    outcome: I intend to manage my investment portfolio.
    examples:
      - Rebalance ETF investments
    governance: null
  - id: tribe/mentorship
    name: Mentorship
    category: tribe
    parent: null
    description: Professional networking, meetups, and community relationships.
    outcome: I intend to connect with peers and mentors.
    examples:
      - Attend engineering networking meetup
    governance: null
"""


class CustomKeywordClassifier:
    """Example third-party classifier loaded dynamically via `module:Class`."""

    name = "custom:keyword"

    def __init__(self, prefix: str = "custom") -> None:
        self.prefix = prefix

    def classify(
        self,
        title: str,
        description: str = "",
        hint: str | None = None,
        tree: SoulTreeView | None = None,
    ) -> ClassificationResult:
        tree = tree or SoulTreeView.load_default()
        text = f"{title} {description}".lower()
        for node in tree.nodes:
            if node.name.lower() in text:
                return ClassificationResult(
                    category=node.category,
                    path=list(node.path),
                    node_id=node.id,
                    confidence=0.91,
                    method=f"{self.prefix}:match",
                    trace=[
                        DrillStep(
                            level=0,
                            scope="custom",
                            candidates_count=1,
                            chosen=node.id,
                            score=0.91,
                            scores={node.id: 0.91},
                            reason="custom_name_match",
                        )
                    ],
                    candidates_evaluated=1,
                    tree_name=tree.name,
                )
        return ClassificationResult(
            category=hint or "unclassified",
            path=[],
            node_id=None,
            confidence=0.0,
            method="needs_context",
            abstain_reason="no_custom_match",
            candidates_evaluated=0,
            tree_name=tree.name,
        )


# ---------------------------------------------------------------------------
# 1. Soul Tree YAML loading & CATALOG fallback
# ---------------------------------------------------------------------------

def test_soul_tree_yaml_loading_and_fallback_parser(tmp_path: Path):
    yaml_path = tmp_path / "omni_soul_tree.yaml"
    yaml_path.write_text(SAMPLE_OMNI_YAML, encoding="utf-8")

    tree = SoulTreeView.from_yaml(yaml_path)
    assert tree.name == "test-omni-soul-tree"
    assert tree.version == 1
    assert tree.roots == ("physical", "mental", "financial", "social")
    assert tree.total_nodes == 10

    hiragana = tree.get_node("mental/languages/japanese/hiragana")
    assert hiragana is not None
    assert hiragana.path == ("Languages", "Japanese", "Hiragana")
    assert hiragana.parent == "mental/languages/japanese"
    assert "Practice ひらがな" in hiragana.examples

    assert [n.id for n in tree.children_of("mental", None)] == [
        "mental/languages",
        "mental/computer-science",
    ]
    assert [n.id for n in tree.children_of("mental", "mental/languages/japanese")] == [
        "mental/languages/japanese/hiragana",
        "mental/languages/japanese/katakana",
    ]

    # Verify stdlib fallback parser produces the exact same structure as PyYAML.
    parsed = _fallback_parse_soul_tree_yaml(SAMPLE_OMNI_YAML)
    assert parsed["version"] == 1
    assert parsed["name"] == "test-omni-soul-tree"
    assert parsed["roots"] == ["physical", "mental", "financial", "social"]
    assert len(parsed["nodes"]) == 10
    assert parsed["nodes"][5]["id"] == "mental/languages/japanese/hiragana"
    assert parsed["nodes"][5]["examples"] == ["Practice hiragana", "Practice ひらがな"]


def test_soul_tree_v2_root_descriptions_and_rubrics_in_pyyaml_and_fallback(tmp_path: Path):
    v2_yaml = """\
version: 2
name: test-v2-tree
roots:
  - physical
  - mental
root_descriptions:
  physical:
    description: Custom physical root summary.
    outcome: I intend to train my physical body.
  mental: Custom mental string summary.
nodes:
  - id: mental/mathematics
    name: Mathematics
    category: mental
    parent: null
    description: Quantitative proofs and math study.
    outcome: I intend to study math.
    includes:
      - Proof exercises
      - Exam problem sets
    excludes:
      - Coding interviews
    examples:
      - Solve linear algebra eigenvalues
    governance: null
"""
    p = tmp_path / "v2.yaml"
    p.write_text(v2_yaml, encoding="utf-8")

    tree = SoulTreeView.from_yaml(p)
    assert tree.version == 2
    assert tree.root_profile("physical") == ("Custom physical root summary.", "I intend to train my physical body.")
    assert tree.root_profile("mental")[0] == "Custom mental string summary."
    node = tree.get_node("mental/mathematics")
    assert node is not None
    assert node.includes == ("Proof exercises", "Exam problem sets")
    assert node.excludes == ("Coding interviews",)

    # Stdlib fallback parser parses v2 root_descriptions, includes, and excludes identically.
    parsed = _fallback_parse_soul_tree_yaml(v2_yaml)
    assert parsed["version"] == 2
    assert parsed["root_descriptions"]["physical"]["description"] == "Custom physical root summary."
    assert parsed["root_descriptions"]["mental"] == "Custom mental string summary."
    assert parsed["nodes"][0]["includes"] == ["Proof exercises", "Exam problem sets"]
    assert parsed["nodes"][0]["excludes"] == ["Coding interviews"]

    # Default canonical Soul Tree v2 loads with all rubrics intact.
    default_tree = SoulTreeView.load_default()
    assert default_tree.version == 2
    assert 95 <= default_tree.total_nodes <= 115
    la = default_tree.get_node("mental/mathematics/linear-algebra")
    assert la is not None and la.includes and la.excludes


def test_soul_tree_catalog_fallback_and_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cat_tree = SoulTreeView.from_catalog()
    assert cat_tree.roots == ("physical", "mental", "financial", "social")
    assert cat_tree.total_nodes >= 40
    node = cat_tree.find_by_path("mental", ("Languages", "Japanese", "Hiragana"))
    assert node is not None
    assert node.id == "mental/languages/japanese/hiragana"

    # Explicit env override loads custom YAML cleanly.
    custom_path = tmp_path / "custom.yaml"
    custom_path.write_text(SAMPLE_OMNI_YAML, encoding="utf-8")
    monkeypatch.setenv("ATMA_SOUL_TREE_PATH", str(custom_path))
    loaded = SoulTreeView.load_default()
    assert loaded.name == "test-omni-soul-tree"


def test_soul_tree_yaml_rejects_cycles_and_missing_parent(tmp_path: Path):
    bad_parent = tmp_path / "missing_parent.yaml"
    bad_parent.write_text(
        "version: 1\nname: bad\nroots: [mental]\nnodes:\n"
        "  - id: mental/a\n    name: A\n    category: mental\n    parent: mental/nonexistent\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unknown parent"):
        SoulTreeView.from_yaml(bad_parent)

    cyclic = tmp_path / "cyclic.yaml"
    cyclic.write_text(
        "version: 1\nname: cyc\nroots: [mental]\nnodes:\n"
        "  - id: mental/a\n    name: A\n    category: mental\n    parent: mental/b\n"
        "  - id: mental/b\n    name: B\n    category: mental\n    parent: mental/a\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Cycle"):
        SoulTreeView.from_yaml(cyclic)


# ---------------------------------------------------------------------------
# 2. Two-stage drill-down trace & O(branch_width) context bound
# ---------------------------------------------------------------------------

def test_two_stage_drill_down_bounds_candidates_evaluated():
    tree = SoulTreeView.from_catalog()
    clf = HierarchicalClassifier("local")

    result = clf.classify(
        title="Drill Japanese hiragana characters",
        description="Write out the a-k-s-t rows from memory using flashcards.",
        tree=tree,
    )
    assert result.category == "mental"
    assert result.path == ["Languages", "Japanese", "Hiragana"]
    assert result.node_id == "mental/languages/japanese/hiragana"
    assert result.method == "hierarchical:local"
    assert result.abstain_reason is None

    # Prove O(branch_width * depth) instead of O(total_tree_nodes).
    assert result.candidates_evaluated < tree.total_nodes
    assert result.candidates_evaluated <= 16
    assert [step.scope for step in result.trace] == [
        "roots",
        "mental",
        "mental/languages",
        "mental/languages/japanese",
    ]
    assert result.trace[0].candidates_count == 4


def test_catalog_fastpath_and_description_override():
    tree = SoulTreeView.from_catalog()
    clf = HierarchicalClassifier("local")

    fast = clf.classify("Practice hiragana", tree=tree)
    assert fast.method == "catalog"
    assert fast.category == "mental"
    assert fast.path == ["Languages", "Japanese", "Hiragana"]
    assert fast.candidates_evaluated == 1

    # Description overrides a location-only title ("Going to the gym").
    override = clf.classify(
        "Going to the gym",
        description="Need to dispute a duplicate charge on my monthly billing statement.",
        tree=tree,
    )
    assert override.category == "financial"
    assert override.path == ["Bills"]
    assert override.method == "hierarchical:local"


def test_explicit_hint_skips_root_routing():
    tree = SoulTreeView.from_catalog()
    clf = HierarchicalClassifier("local")
    res = clf.classify("Heavy barbell deadlift session", hint="physical", tree=tree)
    assert res.category == "physical"
    assert res.path == ["Strength Training", "Deadlifts"]
    assert res.trace[0].reason == "explicit_hint"
    assert res.trace[0].candidates_count == 1


# ---------------------------------------------------------------------------
# 3. Internal-node stop vs leaf selection vs abstention
# ---------------------------------------------------------------------------

def test_internal_node_stop_vs_leaf_vs_abstention():
    tree = SoulTreeView.from_catalog()
    clf = HierarchicalClassifier("local")

    # Leaf selection
    leaf = clf.classify("Heavy barbell deadlift session", tree=tree)
    assert leaf.path == ["Strength Training", "Deadlifts"]

    # Internal-node stop: parent supported, no child supported
    parent_stop = clf.classify(
        "Lift weights at the gym",
        description="Full body resistance workout with dumbbells.",
        tree=tree,
    )
    assert parent_stop.category == "physical"
    assert parent_stop.path == ["Strength Training"]

    # Internal-node stop: two sibling children tie tightly
    tie_stop = clf.classify(
        "Review hiragana and katakana charts",
        description="Compare both Japanese syllabaries side by side.",
        tree=tree,
    )
    assert tie_stop.category == "mental"
    assert tie_stop.path == ["Languages", "Japanese"]
    assert any(s.reason == "ambiguous_children_tie" for s in tie_stop.trace)

    # Abstentions: observer-only, negated, vague
    for title, desc in [
        ("Watched my friend lift weights at the gym", ""),
        ("Go to the pool", "I promised to take photographs of my nephew's swimming lesson."),
        ("Don't practice Hiragana Alphabet", ""),
        ("Get it over with", ""),
    ]:
        abstained = clf.classify(title, description=desc, tree=tree)
        assert abstained.method == "needs_context", f"Expected abstain for {title!r}, got {abstained}"
        assert abstained.path == []
        assert abstained.node_id is None
        assert abstained.abstain_reason is not None


def test_ambiguous_top2_root_probing():
    """When two roots are closely ranked at Stage 1, Stage 2 probes both and picks the supported branch."""
    tree = SoulTreeView.from_catalog()

    class StubScorer:
        name = "stub"

        def score_choices(self, task_text, choices, *, context=None):
            scope = (context or {}).get("scope")
            if scope == "roots":
                return {"mental": 0.62, "physical": 0.56, "financial": 0.05, "social": 0.05}
            if scope == "mental":
                # Weak evidence inside mental
                return {c.id: 0.15 for c in choices}
            if scope == "physical":
                return {c.id: (0.88 if c.id == "physical/strength-training" else 0.05) for c in choices}
            if scope == "physical/strength-training":
                return {c.id: (0.92 if c.id == "physical/strength-training/deadlifts" else 0.05) for c in choices}
            return {c.id: 0.0 for c in choices}

    clf = HierarchicalClassifier(StubScorer(), enable_catalog_fastpath=False)
    res = clf.classify("Ambiguous workout mental focus task", tree=tree)
    assert res.category == "physical"
    assert res.path == ["Strength Training", "Deadlifts"]
    assert res.trace[0].reason == "shortlisted_top_2"
    scopes_probed = [step.scope for step in res.trace]
    assert "mental" in scopes_probed and "physical" in scopes_probed


# ---------------------------------------------------------------------------
# 4. Mocked DecisionModelScorer (omnikit.jev bounded-choice contract)
# ---------------------------------------------------------------------------

def test_decision_model_scorer_bounded_choices_and_fail_open():
    tree = SoulTreeView.from_catalog()

    class MockJevClient:
        enabled = True

        def __init__(self) -> None:
            self.calls: list[tuple[Any, dict[str, Any]]] = []

        def decide(self, state, questions):
            self.calls.append((state, questions))
            q = questions["branch"]
            assert q["type"] == "choice"
            criteria = q["criteria"]
            assert "abstain" in criteria
            # Never sends the full tree in one question!
            assert len(criteria) <= 10
            scope = state["scope"]
            if scope == "roots":
                return {"branch": {"probabilities": {"mental": 0.91, "physical": 0.03, "financial": 0.02, "social": 0.02, "abstain": 0.02}}}
            if scope == "mental":
                return {"branch": {"probabilities": {"mental/languages": 0.89, "abstain": 0.05}}}
            if scope == "mental/languages":
                return {"branch": {"probabilities": {"mental/languages/japanese": 0.93, "abstain": 0.03}}}
            if scope == "mental/languages/japanese":
                return {"branch": {"probabilities": {"mental/languages/japanese/katakana": 0.94, "abstain": 0.02}}}
            return {"branch": {"probabilities": {"abstain": 0.95}}}

    mock_client = MockJevClient()
    scorer = DecisionModelScorer(client=mock_client)
    clf = HierarchicalClassifier(scorer, enable_catalog_fastpath=False)

    res = clf.classify("Study katakana symbols for loanwords", tree=tree)
    assert res.category == "mental"
    assert res.path == ["Languages", "Japanese", "Katakana"]
    assert res.method == "hierarchical:decision"
    assert res.candidates_evaluated < tree.total_nodes
    assert len(mock_client.calls) == 4
    assert len(scorer.call_log) == 4
    # Confirm Stage 1 never leaked deep leaf names into criteria keys.
    assert set(scorer.call_log[0]["criteria_keys"]) == {
        "physical", "mental", "financial", "social", "abstain"
    }

    # Disabled Jev client fails cleanly to None -> needs_context (never raises).
    class DisabledJevClient:
        enabled = False

        def decide(self, state, questions):
            raise AssertionError("Should not call decide when disabled")

    disabled_scorer = DecisionModelScorer(client=DisabledJevClient())
    assert disabled_scorer.score_choices("Study katakana", [], context={}) == {}
    disabled_clf = HierarchicalClassifier(disabled_scorer, enable_catalog_fastpath=False)
    abstained = disabled_clf.classify("Study katakana symbols", tree=tree)
    assert abstained.method == "needs_context"
    assert abstained.abstain_reason == "backend_unavailable"

    # Unreachable Jev client returning None degrades cleanly to fallback_scorer when configured.
    class UnreachableJevClient:
        enabled = True

        def decide(self, state, questions):
            return None

    fallback_clf = HierarchicalClassifier(
        DecisionModelScorer(client=UnreachableJevClient()),
        fallback_scorer=LocalHybridScorer(),
        enable_catalog_fastpath=False,
    )
    recovered = fallback_clf.classify("Heavy barbell deadlift session", tree=tree)
    assert recovered.category == "physical"
    assert recovered.path == ["Strength Training", "Deadlifts"]
    assert recovered.method == "hierarchical:local"


# ---------------------------------------------------------------------------
# 5. Mocked LLMBranchScorer (only current level's siblings in prompts)
# ---------------------------------------------------------------------------

def test_llm_branch_scorer_sends_only_current_level_siblings():
    tree = SoulTreeView.from_catalog()
    prompts_seen: list[dict[str, Any]] = []

    def fake_complete(messages: list[dict[str, str]]) -> str:
        payload = json.loads(messages[-1]["content"])
        prompts_seen.append(payload)
        scope = payload["scope"]
        ids = {c["id"] for c in payload["candidates"]}
        # Prove unrelated leaves never leak into prompts!
        serialized = messages[-1]["content"]
        if scope == "roots":
            assert ids == {"physical", "mental", "financial", "social"}
            assert "Hiragana" not in serialized
            assert "Deadlifts" not in serialized
            return '```json\n{"scores": {"financial": 0.92, "mental": 0.03, "physical": 0.01, "social": 0.01}, "abstain": 0.02}\n```'
        if scope == "financial":
            assert "mental/languages" not in ids
            assert "Hiragana" not in serialized
            return json.dumps({"scores": {"financial/taxes": 0.91, "financial/bills": 0.05}, "abstain": 0.03})
        return json.dumps({"scores": {}, "abstain": 0.95})

    scorer = LLMBranchScorer(complete_fn=fake_complete)
    clf = HierarchicalClassifier(scorer, enable_catalog_fastpath=False)

    res = clf.classify("Prepare 1099 forms for quarterly tax filing", tree=tree)
    assert res.category == "financial"
    assert res.path == ["Taxes"]
    assert res.method == "hierarchical:llm"
    assert len(prompts_seen) == 2
    assert res.candidates_evaluated == 9  # 4 roots + 5 financial top-level branches
    assert res.candidates_evaluated < tree.total_nodes

    # Offline/error provider fails cleanly without raising.
    def offline_complete(_messages):
        raise RuntimeError("Offline mode")

    offline_clf = HierarchicalClassifier(LLMBranchScorer(complete_fn=offline_complete), enable_catalog_fastpath=False)
    failed = offline_clf.classify("Prepare 1099 forms", tree=tree)
    assert failed.method == "needs_context"
    assert failed.abstain_reason == "backend_unavailable"


# ---------------------------------------------------------------------------
# 6. Custom swappable classifier via module:Class and plugin registry
# ---------------------------------------------------------------------------

def test_plugin_registry_and_dynamic_module_class_swap():
    builtins = list_classifiers()
    for name in ("local", "decision", "llm", "hierarchical"):
        assert name in builtins

    # Dynamically load our custom classifier via module.path:ClassName
    spec = f"{CustomKeywordClassifier.__module__}:{CustomKeywordClassifier.__name__}"
    custom = get_classifier(spec, prefix="userplugin")
    assert custom.name == "custom:keyword"

    tree = SoulTreeView.from_catalog()
    res = custom.classify("Practice Hiragana flashcards", tree=tree)
    assert res.category == "mental"
    assert res.path == ["Languages", "Japanese", "Hiragana"]
    assert res.method == "userplugin:match"

    # Explicit registration works too.
    register_classifier("test-custom-plugin", lambda **kw: CustomKeywordClassifier(**kw), description="Test plugin")
    assert "test-custom-plugin" in list_classifiers()
    loaded = get_classifier("test-custom-plugin", prefix="reg")
    assert loaded.classify("Do Deadlifts", tree=tree).method == "reg:match"


# ---------------------------------------------------------------------------
# 7. Pure remap_tasks across two different Soul Trees
# ---------------------------------------------------------------------------

def test_remap_tasks_across_different_soul_trees_without_mutating_tasks(tmp_path: Path):
    tree_a_path = tmp_path / "omni.yaml"
    tree_a_path.write_text(SAMPLE_OMNI_YAML, encoding="utf-8")
    tree_b_path = tmp_path / "atelier.yaml"
    tree_b_path.write_text(ALT_SOUL_TREE_YAML, encoding="utf-8")

    tree_a = SoulTreeView.from_yaml(tree_a_path)
    tree_b = SoulTreeView.from_yaml(tree_b_path)
    clf = get_classifier("local")

    tasks = [
        {
            "id": 101,
            "title": "Heavy barbell deadlift session",
            "description": "5x5 working sets",
            "status": "completed",
            "category": "physical",
            "path": ["Strength Training", "Deadlifts"],
            "node_id": "physical/strength-training/deadlifts",
        },
        {
            "id": 102,
            "title": "Drill Japanese hiragana characters",
            "description": "Write out kana flashcards",
            "status": "active",
            "category": "mental",
            "path": ["Languages", "Japanese", "Hiragana"],
            "node_id": "mental/languages/japanese/hiragana",
        },
        {
            "id": 103,
            "title": "Rebalance ETF investments",
            "description": "Adjust 401k portfolio allocation",
            "status": "pending",
            "category": "financial",
            "path": ["Investing"],
            "node_id": "financial/investing",
        },
    ]
    snapshot = copy.deepcopy(tasks)

    # Remap onto Tree A (same taxonomy) -> unchanged
    same_proposals = remap_tasks(tasks, tree_a, clf)
    assert len(same_proposals) == 3
    assert all(p["tree_name"] == "test-omni-soul-tree" for p in same_proposals)
    assert same_proposals[0]["proposed"]["category"] == "physical"
    assert same_proposals[0]["proposed"]["path"] == ["Strength Training", "Deadlifts"]

    # Remap onto completely different Tree B (roots: body, craft, wealth, tribe)
    alt_proposals = remap_tasks(tasks, tree_b, clf)
    assert [p["proposed"]["category"] for p in alt_proposals] == ["body", "craft", "wealth"]
    assert alt_proposals[0]["proposed"]["path"] == ["Barbell"]
    assert alt_proposals[1]["proposed"]["path"] == ["Polyglot", "Kana"]
    assert alt_proposals[2]["proposed"]["path"] == ["Portfolio"]
    assert all(p["changed"] is True for p in alt_proposals)
    assert [p["status"] for p in alt_proposals] == ["completed", "active", "pending"]

    # Guarantee input task history was NEVER mutated!
    assert tasks == snapshot


# ---------------------------------------------------------------------------
# 8. Offline evaluation harness & CLI smoke tests
# ---------------------------------------------------------------------------

def test_offline_benchmark_evaluation_passes_thresholds():
    tree = SoulTreeView.load_default()
    clf = get_classifier("local")
    cases = load_benchmark()
    assert len(cases) >= 20

    report = evaluate(clf, tree=tree, cases=cases)
    assert report["total_cases"] == len(cases)
    assert report["root_accuracy"] >= 0.90, f"Low root accuracy: {report}"
    assert report["exact_path_accuracy"] >= 0.85, f"Low exact path accuracy: {report}"
    assert report["abstention_accuracy"] >= 0.95, f"Low abstention accuracy: {report}"
    assert report["avg_candidates_evaluated"] < report["total_tree_nodes"]
    assert report["context_reduction_ratio"] >= 0.60


def test_cli_script_classify_eval_backends_and_remap(tmp_path: Path):
    repo_root = Path(__file__).resolve().parents[3]
    script = repo_root / "scripts" / "atma-classify"
    assert script.is_file() and os.access(script, os.X_OK)

    env = dict(os.environ, OMNI_PYTHON=sys.executable)

    # backends --json
    out = subprocess.run([str(script), "backends", "--json"], capture_output=True, text=True, check=True, env=env)
    backends_data = json.loads(out.stdout)
    names = {b["name"] for b in backends_data["backends"]}
    assert {"local", "decision", "llm", "hierarchical"} <= names

    # classify --json
    out = subprocess.run(
        [str(script), "classify", "--title", "Heavy barbell deadlift session", "--backend", "local", "--json"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    cls_data = json.loads(out.stdout)
    assert cls_data["category"] == "physical"
    assert cls_data["path"] == ["Strength Training", "Deadlifts"]
    assert cls_data["candidates_evaluated"] > 0

    # eval --json
    out = subprocess.run(
        [str(script), "eval", "--backend", "local", "--json"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    eval_data = json.loads(out.stdout)
    assert eval_data["root_accuracy"] >= 0.90
    assert eval_data["abstention_accuracy"] >= 0.95

    # remap --json
    alt_tree = tmp_path / "alt.yaml"
    alt_tree.write_text(ALT_SOUL_TREE_YAML, encoding="utf-8")
    tasks_file = tmp_path / "tasks.json"
    tasks_file.write_text(
        json.dumps([{"id": 1, "title": "Heavy barbell deadlift session", "status": "completed", "category": "physical", "path": ["Strength Training", "Deadlifts"]}]),
        encoding="utf-8",
    )
    out = subprocess.run(
        [str(script), "remap", "--tasks-json", str(tasks_file), "--tree", str(alt_tree), "--backend", "local", "--json"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    remap_data = json.loads(out.stdout)
    assert remap_data["total_tasks"] == 1
    assert remap_data["changed_tasks"] == 1
    assert remap_data["proposals"][0]["proposed"]["category"] == "body"
    assert remap_data["proposals"][0]["proposed"]["path"] == ["Barbell"]
