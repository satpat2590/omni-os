"""Flat fusion, the optional local decider, and second homes (OMNI-308)."""
from __future__ import annotations

import io
import json
import os
import time

import pytest

from utils import router
from utils.classifiers.base import SoulTreeView, TreeNode, get_classifier
from utils.classifiers.decider import LocalDecider
from utils.classifiers.flat_fusion import FlatFusionClassifier, FusionPolicy
from utils.classifiers.memory import DynamicKNNMemory, FeedbackMemoryStore, HashingTextEncoder


def node(node_id: str, name: str, examples=(), parent=None, also_in=(), description="") -> TreeNode:
    category = node_id.split("/")[0]
    path = (name,) if parent is None else (*parent.path, name)
    return TreeNode(id=node_id, name=name, category=category, parent=parent.id if parent else None, path=path,
                    description=description or name, outcome=f"I intend to do {name.lower()}.",
                    examples=tuple(examples), also_in=tuple(also_in))


@pytest.fixture()
def tree() -> SoulTreeView:
    yoga = node("physical/yoga", "Yoga", ["Practice sun salutations", "Hold warrior pose"], also_in=["mental/focus"])
    vinyasa = node("physical/yoga/vinyasa", "Vinyasa Flow", ["Vinyasa flow class"], parent=yoga)
    running = node("physical/running", "Running", ["Run five kilometers", "Do interval sprints on the track"])
    focus = node("mental/focus", "Mindfulness", ["Meditate quietly", "Sit with the breath"])
    chess = node("mental/chess", "Chess", ["Study rook endgames", "Solve chess puzzles"])
    return SoulTreeView(name="t", roots=["physical", "mental"], nodes=[yoga, vinyasa, running, focus, chess])


ALWAYS = FusionPolicy(bias=5.0, score=0.0, gap=0.0, close_gap=0.0)


class FakeDecider:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def choose(self, title, description, options):
        self.calls.append([o.id for o in options])
        return self.answer(options) if callable(self.answer) else self.answer


def test_picks_the_matching_node_and_an_exact_example(tree):
    clf = FlatFusionClassifier(policy=ALWAYS)
    assert clf.classify("solve some chess puzzles tonight", tree=tree).node_id == "mental/chess"
    exact = clf.classify("Run five kilometers", tree=tree)
    assert (exact.node_id, exact.method) == ("physical/running", "flat_fusion:example")
    assert clf.classify("chess puzzles", hint="physical", tree=tree).category == "physical"


def test_low_confidence_is_a_suggestion_with_candidates(tree):
    result = FlatFusionClassifier(policy=FusionPolicy(bias=-0.4, score=0.0, gap=0.0)).classify("rook endings again", tree=tree)
    assert (result.method, result.abstain_reason, result.node_id) == ("needs_context", "low_confidence", None)
    assert result.trace[0].scores
    assert FlatFusionClassifier(policy=ALWAYS).classify("  ", tree=tree).abstain_reason == "empty_title"


def test_decider_is_asked_only_about_close_calls(tree):
    clear = FakeDecider(1)
    FlatFusionClassifier(policy=ALWAYS, decider=clear).classify("solve chess puzzles tonight", tree=tree)
    assert clear.calls == []

    close = FusionPolicy(bias=5.0, close_gap=9.0, decider_candidates=3)
    first = FlatFusionClassifier(policy=close, decider=FakeDecider(1)).classify("solve chess puzzles tonight", tree=tree)
    assert (first.node_id, first.confidence) == ("mental/chess", close.decider_agrees)
    other = FakeDecider(2)
    second = FlatFusionClassifier(policy=close, decider=other).classify("solve chess puzzles tonight", tree=tree)
    assert len(other.calls[0]) == 3
    assert (second.node_id, second.confidence) == (other.calls[0][1], close.decider_differs)
    # A pick that overrules the scores is right about half the time, so it must stay a suggestion.
    assert close.decider_differs < router.DEFAULT_MIN_CONFIDENCE < close.decider_agrees
    none = FlatFusionClassifier(policy=close, decider=FakeDecider(0)).classify("solve chess puzzles tonight", tree=tree)
    assert (none.method, none.abstain_reason) == ("needs_context", "decider_none")


def test_scores_decide_when_the_decider_fails(tree):
    close = FusionPolicy(bias=5.0, close_gap=9.0)
    result = FlatFusionClassifier(policy=close, decider=FakeDecider(None)).classify("solve chess puzzles tonight", tree=tree)
    assert (result.node_id, result.method) == ("mental/chess", "flat_fusion")


def test_an_owner_correction_wins(tree):
    clf = FlatFusionClassifier(policy=ALWAYS)
    store = FeedbackMemoryStore()
    clf.memory = DynamicKNNMemory(store=store, encoder=clf.encoder)
    # Also when the task is word for word one of the tree's own examples.
    clf.memory.add_correction("solve chess puzzles", node_ids=["mental/focus"])
    result = clf.classify("solve chess puzzles", tree=tree)
    assert (result.node_id, result.method) == ("mental/focus", "flat_fusion:memory")


def test_index_cache_follows_the_tree(tree, tmp_path):
    clf = FlatFusionClassifier(cache_dir=tmp_path, policy=ALWAYS)
    clf.classify("chess", tree=tree)
    assert len(list(tmp_path.glob("flat-*.npy"))) == 1
    changed = SoulTreeView(name="t", roots=tree.roots, nodes=[*tree.nodes, node("mental/piano", "Piano", ["Play scales"])])
    assert clf.classify("piano scales", tree=changed).node_id == "mental/piano"
    assert len(list(tmp_path.glob("flat-*.npy"))) == 2


def test_decider_refuses_a_remote_address(monkeypatch):
    with pytest.raises(ValueError, match="loopback"):
        LocalDecider("https://example.com/v1", "m")
    with pytest.raises(ValueError, match="ATMA_DECIDER_MODEL"):
        LocalDecider("http://127.0.0.1:1/v1", "")
    monkeypatch.delenv("ATMA_DECIDER_URL", raising=False)
    assert LocalDecider.from_env() is None


@pytest.mark.parametrize("reply,expected", [("2", 2), (" 1.", 1), ("0", 0), ("9", None), ("chess", None)])
def test_decider_reads_a_number(tree, monkeypatch, reply, expected):
    sent = {}

    def fake(request, timeout):
        sent.update(json.loads(request.data))
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": reply}}]}).encode())

    monkeypatch.setattr("urllib.request.urlopen", fake)
    assert LocalDecider("http://localhost:1/v1", "m").choose("t", "", tree.nodes[:3]) == expected
    assert "Physical > Yoga > Vinyasa Flow" in sent["messages"][1]["content"]


def test_decider_rests_after_a_failure(tree, monkeypatch):
    calls = []

    def down(request, timeout):
        calls.append(1)
        raise OSError("refused")

    monkeypatch.setattr("urllib.request.urlopen", down)
    decider = LocalDecider("http://127.0.0.1:1/v1", "m")
    assert decider.choose("t", "", tree.nodes) is None and decider.choose("t", "", tree.nodes) is None
    assert calls == [1]


def test_second_homes_are_inherited(tree):
    assert [n.id for n in tree.second_homes("physical/yoga/vinyasa")] == ["mental/focus"]
    assert tree.second_homes("physical/running") == [] and tree.second_homes("missing") == []


@pytest.fixture()
def routed(tree, monkeypatch):
    clf = FlatFusionClassifier(policy=ALWAYS)
    monkeypatch.setattr(router, "_load", lambda: (clf, tree))
    monkeypatch.delenv("ATMA_CLASSIFIER_MULTI_ROOT", raising=False)
    monkeypatch.delenv("ATMA_CLASSIFIER", raising=False)
    monkeypatch.delenv("ATMA_AUTOTAG_MIN_CONFIDENCE", raising=False)
    return clf


def test_router_links_yoga_to_both_roots(routed, monkeypatch):
    route = router.route("vinyasa flow class", errands=False)
    assert route.confident
    assert [(p["node_id"], p.get("source")) for p in route.paths] == [
        ("physical/yoga/vinyasa", None), ("mental/focus", "also_in")]
    assert [p["node_id"] for p in router.route("solve chess puzzles", errands=False).paths] == ["mental/chess"]
    monkeypatch.setenv("ATMA_CLASSIFIER_MULTI_ROOT", "0")
    assert len(router.route("vinyasa flow class", errands=False).paths) == 1


def test_gardener_gates_the_backend_that_ships():
    assert get_classifier(router.DEFAULT_BACKEND).name == "flat_fusion"


def test_shipped_tree_declares_yoga_as_mental_too():
    shipped = SoulTreeView.load_default(None)
    for style in ("", "/vinyasa-and-power-yoga", "/ashtanga-and-alignment-yoga"):
        assert [n.category for n in shipped.second_homes("physical/movement/yoga" + style)] == ["mental"]


def test_an_unsure_route_offers_up_to_three_nodes(routed):
    routed.policy = FusionPolicy(bias=0.3, score=0.0, gap=0.0, close_gap=0.0)
    route = router.route("chess sprint breath flow", errands=False)
    assert not route.confident and len(route.paths) == 1
    ids = [p["node_id"] for p in (*route.paths, *route.suggested_secondary)]
    assert len(ids) == len(set(ids)) == router.MAX_SUGGESTIONS


def test_fingerprint_follows_second_homes_and_the_decider(tree, monkeypatch):
    """Waiting and automatic tasks are routed again when either could change the answer."""
    from dataclasses import replace

    from utils.classifiers.identity import compute_content_hash, model_identity

    single = SoulTreeView(name="t", roots=tree.roots, nodes=[replace(n, also_in=()) for n in tree.nodes])
    assert compute_content_hash(single) != compute_content_hash(tree)
    monkeypatch.delenv("ATMA_CLASSIFIER_BACKEND", raising=False)
    monkeypatch.delenv("ATMA_DECIDER_URL", raising=False)
    before = model_identity()["model_hash"]
    monkeypatch.setenv("ATMA_DECIDER_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("ATMA_DECIDER_MODEL", "m")
    assert model_identity()["model_hash"] != before


@pytest.mark.parametrize("title", ["Book it", "Sort that out", "Do this"])
def test_an_unnamed_thing_waits_for_context(tree, title):
    assert FlatFusionClassifier(policy=ALWAYS).classify(title, tree=tree).method == "needs_context"


def test_five_thousand_nodes_stay_fast_cached_and_quiet_on_chores(tmp_path):
    base = SoulTreeView.load_default()
    extra = [node(f"{base.roots[i % len(base.roots)]}/specialty-{i}", f"Specialty {i}",
                  [f"Practice specialty {i} drills", f"Solve specialty {i} challenges"])
             for i in range(5000 - len(base.nodes))]
    big = SoulTreeView(name="big", version=2, roots=base.roots, nodes=[*base.nodes, *extra])
    clf = FlatFusionClassifier(cache_dir=tmp_path)
    clf.index(big)
    times = []
    for title in ("Practice Python pytest unit tests", "Run a 5k tempo jog in the park",
                  "Rebalance S&P 500 index ETF portfolio", "Practice Japanese hiragana flashcards"):
        start = time.perf_counter()
        clf.classify(title, tree=big)
        times.append(time.perf_counter() - start)
    # CI runners are shared and slower than a desktop.
    assert sorted(times)[len(times) // 2] < 0.05 * (4 if os.environ.get("CI") else 1)

    class NeverEncodes(HashingTextEncoder):
        def encode(self, texts):
            raise AssertionError("the cached index was not used")

    assert FlatFusionClassifier(encoder=NeverEncodes(), cache_dir=tmp_path).index(big).docs.shape[0] == 5000

    chores = ("Buy AA batteries at hardware store", "Take out trash bins tonight", "Pick up dry cleaning before 6pm",
              "Water balcony succulents", "Vacuum living room rug", "Replace burnt porch lightbulb",
              "Drop off return parcel at UPS", "Get windshield wipers replaced", "Renew parking permit sticker",
              "Wash muddy doormat outside", "Defrost freezer compartment", "Mail birthday postcard to aunt",
              "Fold clean bedsheets and towels", "Schedule carpet steam cleaner", "Tighten loose kitchen cabinet hinge",
              "Buy garbage bags and dish soap", "Clean lint trap in clothes dryer", "Sweep fallen leaves from driveway",
              "Unclog bathroom sink drain", "Order replacement fridge water filter")
    linked = [c for c in chores if (r := clf.classify(c, tree=big)).method != "needs_context" and r.confidence >= 0.65]
    assert len(linked) <= 1, linked  # "pick up dry cleaning" still reads as a dental visit (OMNI-315)


def test_disjoint_multi_sibling_mention_backs_off_to_parent():
    japanese = node("mental/japanese", "Japanese", ["Study Japanese basics", "Review Japanese charts"])
    hiragana = node("mental/japanese/hiragana", "Hiragana", ["Practice hiragana handwriting"], parent=japanese)
    katakana = node("mental/japanese/katakana", "Katakana", ["Practice katakana handwriting"], parent=japanese)
    kanji = node("mental/japanese/kanji", "Kanji", ["Drill kanji stroke order"], parent=japanese)
    tree = SoulTreeView(name="jp", roots=["mental"], nodes=[japanese, hiragana, katakana, kanji])
    clf = FlatFusionClassifier(policy=ALWAYS)

    both = clf.classify("Practice hiragana and katakana handwriting", tree=tree)
    assert both.node_id == "mental/japanese"
    assert both.trace[0].scores["mental/japanese"] == both.confidence

    single = clf.classify("Practice hiragana handwriting", tree=tree)
    assert single.node_id == "mental/japanese/hiragana"


def test_substring_compound_sibling_does_not_back_off():
    math = node("mental/math", "Mathematics", ["Study math foundations"])
    algebra = node("mental/math/algebra", "Algebra", ["Solve algebra equations"], parent=math)
    linear = node("mental/math/linear-algebra", "Linear Algebra", ["Practice linear algebra exercises"], parent=math)
    tree = SoulTreeView(name="math", roots=["mental"], nodes=[math, algebra, linear])
    clf = FlatFusionClassifier(policy=ALWAYS)

    assert clf.classify("Linear algebra exercises", tree=tree).node_id == "mental/math/linear-algebra"


def test_quitting_guard_still_holds_after_sibling_parent_backoff():
    japanese = node("mental/japanese", "Japanese", ["Study Japanese basics"])
    hiragana = node("mental/japanese/hiragana", "Hiragana", ["Practice hiragana drills"], parent=japanese)
    katakana = node("mental/japanese/katakana", "Katakana", ["Practice katakana drills"], parent=japanese)
    tree = SoulTreeView(name="jp", roots=["mental"], nodes=[japanese, hiragana, katakana])
    clf = FlatFusionClassifier(policy=ALWAYS)

    result = clf.classify("Quit hiragana and katakana drills", tree=tree)
    assert result.method == "needs_context"
    assert result.confidence <= 0.49


def test_shipped_tree_multi_sibling_japanese_backoff():
    shipped = SoulTreeView.load_default()
    clf = FlatFusionClassifier()

    for title in ("Practice hiragana and katakana handwriting", "Review hiragana and katakana charts"):
        result = clf.classify(title, tree=shipped)
        assert result.node_id == "mental/languages/japanese", (title, result)

    single = clf.classify("Drill Japanese hiragana characters", tree=shipped)
    assert single.node_id == "mental/languages/japanese/hiragana", single
