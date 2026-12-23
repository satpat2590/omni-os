"""Quitting goals reach the tree; declined activities still never count as done (OMNI-312)."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from utils.classifiers.backends import detect_abstention_signal, is_quitting_goal, tokenize
from utils.classifiers.base import SoulTreeView, TreeNode
from utils.classifiers.flat_fusion import HASHING_POLICY, FlatFusionClassifier, about_quitting

GATE = 0.65
ROOTS = SoulTreeView.load_default().roots


def _node(id_: str, name: str, description: str, examples: tuple[str, ...]) -> TreeNode:
    return TreeNode(id=id_, category=id_.split("/")[0], parent=None, name=name, path=(name,), description=description,
                    examples=examples)


@pytest.fixture(scope="module")
def tree() -> SoulTreeView:
    return SoulTreeView(name="t", version=1, roots=ROOTS, nodes=(
        _node("physical/quitting-smoking", "Quitting Smoking", "Quitting smoking, vaping and nicotine.",
              ("Quit smoking cigarettes", "Stop smoking this month", "Quit vaping")),
        _node("mental/piano", "Piano", "Piano lessons, scales and pieces.",
              ("Practice piano scales", "Take piano lessons", "Learn a piano piece")),
        _node("mental/animation", "Animation", "Stop-motion and drawn animation.",
              ("Animate a walk cycle", "Shoot a stop-motion clip", "Draw key frames")),
        _node("financial/career", "Career", "Job search, interviews and promotions.",
              ("Apply for a job", "Prepare for a job interview", "Ask for a promotion")),
        _node("financial/wills", "Wills", "A will, guardianship and who inherits.",
              ("Write my will", "Name a guardian", "Update my will")),
    ))


@pytest.mark.parametrize("title", ["quit smoking", "Quit vaping", "stop smoking this month"])
def test_a_quitting_goal_links_to_a_node_about_quitting_it(tree, title):
    result = FlatFusionClassifier().classify(title, tree=tree)
    assert result.node_id == "physical/quitting-smoking"
    assert result.confidence >= GATE


@pytest.mark.parametrize("title", ["quit piano lessons", "stop practicing piano scales", "give up piano", "quit my job"])
def test_quitting_an_activity_is_never_counted_as_doing_it(tree, title):
    result = FlatFusionClassifier().classify(title, tree=tree)
    assert result.node_id is None and result.confidence < 0.5  # a suggestion under any gate
    assert max(result.trace[0].scores.values()) < 0.5


def test_a_decision_model_cannot_link_a_quit_activity(tree):
    class PicksPiano:
        def choose(self, title, description, options):
            return next((i for i, n in enumerate(options, 1) if n.id == "mental/piano"), None)

    policy = replace(HASHING_POLICY, close_gap=99.0)
    result = FlatFusionClassifier(decider=PicksPiano(), policy=policy).classify("quit piano lessons", tree=tree)
    assert result.node_id is None and result.confidence < 0.5


def test_a_correction_for_the_activity_does_not_apply_to_quitting_it(tree):
    class Remembers:
        def query(self, *_, **__):
            entry = SimpleNamespace(title="piano lessons", expect_abstain=False)
            return SimpleNamespace(nearest_examples=[
                SimpleNamespace(entry=entry, node_ids=["mental/piano"], similarity=0.95)])

    model = FlatFusionClassifier(memory=Remembers())
    assert model.classify("my piano lessons", tree=tree).node_id == "mental/piano"
    assert model.classify("quit piano lessons", tree=tree).node_id is None


def test_stop_motion_is_not_about_quitting(tree):
    assert [n.id for n in tree.nodes if about_quitting(n)] == ["physical/quitting-smoking"]


@pytest.mark.parametrize("title", [
    "skip leg day", "skip studying calculus tonight", "don't practice piano", "do not run today", "never eat out"])
def test_declined_activities_still_abstain(title):
    assert detect_abstention_signal(title, allow_quitting=True) == "negated_intent"


@pytest.mark.parametrize("title", [
    "never miss a workout", "don't forget to call mom", "stop skipping breakfast", "stop putting off my taxes"])
def test_double_negatives_are_a_yes(title):
    assert detect_abstention_signal(title) is None
    assert not is_quitting_goal(title)


@pytest.mark.parametrize("title", ["stop by the bank", "stop at the pharmacy"])
def test_stopping_somewhere_is_not_quitting(title):
    assert detect_abstention_signal(title) is None
    assert not is_quitting_goal(title)


def test_other_classifiers_and_descriptions_keep_the_strict_rule():
    assert detect_abstention_signal("quit smoking") == "negated_intent"
    assert detect_abstention_signal("Piano", "quit lessons", allow_quitting=True) == "negated_intent"


def test_a_will_is_a_thing_and_will_is_still_a_filler_word():
    assert tokenize("make a will") == ["will"]
    assert tokenize("update our will and trust") == ["update", "will", "trust"]
    for title in ("I will call later", "a will to win"):
        assert "will" not in tokenize(title)
