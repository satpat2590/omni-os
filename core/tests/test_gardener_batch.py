"""Gardener's batches: who writes the cases, what blocks a batch, and what the Gardener is told."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location("gardener_batch", ROOT / "scripts/gardener_batch.py")
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)

SOLDER = "mental/crafts/soldering"
NODES = {SOLDER: {"name": "Soldering", "examples": ["Solder a headphone cable", "Tin a wire cleanly"]}}


def _case(cid, title, split="dev_cal"):
    return {"id": cid, "title": title, "split": split}


def test_cases_are_split_and_copies_are_dropped():
    plain = ["solder headphone cables for my dad", "Known task", "practise drag soldering", "join wires with an iron", "melt tin"]
    specific = ["fix a cold joint on my amp", "fix the amp's cold joints", "learn to desolder chips"]
    written = batch.read_titles(
        "Here you go:\n" + json.dumps([{"node": SOLDER, "plain": plain, "specific": specific}]) + "\nDone")
    cases, short = batch.make_cases(written, NODES, {"cases": [_case("old", "known task")]})
    assert short == []
    assert [c["title"] for c in cases[SOLDER]] == [
        "practise drag soldering", "join wires with an iron", "fix a cold joint on my amp", "learn to desolder chips"]
    assert [c["split"] for c in cases[SOLDER]] == ["dev_cal", "holdout"] * 2
    assert cases[SOLDER][0]["id"] == "gardener-crafts-soldering-1"


def test_too_few_usable_titles_leaves_the_node_without_cases():
    assert batch.make_cases([{"node": SOLDER, "plain": ["solder things"]}], NODES, {"cases": []}) == ({}, [SOLDER])
    with pytest.raises(ValueError, match="no list"):
        batch.read_titles("Sorry, I can't.")


@pytest.mark.parametrize("other,flagged", [
    ("mental/electronics/repair", True),   # another branch already answers for it
    ("mental/crafts", False),              # its own parent: this is a finer cut
])
def test_a_node_another_branch_covers_is_refused(other, flagged):
    routes = {e: {"title": e, "result": "lands", "node": other} for e in NODES[SOLDER]["examples"]}
    found = batch.wrong_topics(NODES, routes)
    assert [p["peer_id"] for p in found] == ([other] if flagged else [])


def test_a_chore_gets_no_node():
    laundry = {"mental/home/laundry": {"examples": ["Do a load of laundry", "Iron shirts", "Treat a wine stain"]}}
    routes = {e: {"title": e, "result": "errand"} for e in laundry["mental/home/laundry"]["examples"][:1]}
    routes |= {e: {"title": e, "result": "nowhere"} for e in laundry["mental/home/laundry"]["examples"][1:]}
    assert [p["code"] for p in batch.wrong_topics(laundry, routes)] == ["chore"]


def test_compare_blocks_unreachable_nodes_and_stolen_tasks_without_showing_holdout():
    new = {SOLDER: [_case("n1", "fix a cold joint"), _case("n2", "SECRET", "holdout"), _case("n3", "tin a wire")]}
    old = [_case("o1", "wire a lamp"), _case("o2", "make a ring"), _case("o3", "craft night")]
    dev = [*old, new[SOLDER][0], new[SOLDER][2]]
    before = {"o1": [True, "mental/electronics"], "o2": [True, "mental/jewelry"], "o3": [True, "mental/crafts"]}
    after = {"o1": [False, SOLDER], "o2": [False, None], "o3": [False, SOLDER], "n1": [False, None], "n3": [False, None]}
    problems, notes = batch.compare(before, after, dev, {SOLDER}, new)
    # o3 moved from the parent to its new child, which is the point of adding one
    assert [(p["code"], "wire a lamp" in p["message"]) for p in problems] == [("unreachable", False), ("takes_tasks", True)]
    assert notes["new_tasks_right"] == "0 of 2"
    assert "SECRET" not in json.dumps([problems, notes])

    after.update(o1=[True, "mental/electronics"], n1=[True, SOLDER])
    problems, notes = batch.compare(before, after, dev, {SOLDER}, new)
    assert problems == [] and notes["new_tasks_right"] == "1 of 2"


def test_cases_survive_a_retry_so_they_cannot_be_rerolled(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    monkeypatch.chdir(tmp_path)
    kept = [_case(f"c{i}", f"task {i}", s) for i, s in enumerate(["dev_cal", "holdout"] * 2)]
    batch.save_state({"nodes": NODES, "cases": {SOLDER: kept}})
    batch.save_state({**batch.load_state(), "nodes": {SOLDER: {**NODES[SOLDER], "description": "Changed"}}})
    assert batch.load_state()["cases"][SOLDER] == kept


def test_case_writer_is_not_shown_examples(monkeypatch):
    from types import SimpleNamespace

    import atma.soul_tree.schema as schema

    monkeypatch.setattr(schema, "load_tree", lambda _: SimpleNamespace(nodes=[
        SimpleNamespace(name="Jewelry", description="Rings", parent="mental/crafts")]))
    nodes = {SOLDER: {**NODES[SOLDER], "description": "Joining metal", "parent": "mental/crafts"},
             SOLDER + "/smd": {"name": "Surface Mount", "description": "Tiny parts", "parent": SOLDER}}
    topic = batch._topic(SOLDER, nodes)
    assert topic["not_these"] == ["Jewelry: Rings"] and topic["children"] == ["Surface Mount"]
    assert "headphone" not in json.dumps(topic)


def test_drop_takes_back_an_added_node_but_not_a_committed_one(tmp_path, monkeypatch):
    from atma.soul_tree.schema import SoulNode, SoulTree, load_tree, save_tree

    def node(nid, parent=None):
        return SoulNode(id=nid, name=nid.split("/")[-1].title(), category="mental", parent=parent, description="d",
                        outcome="I intend to", examples=["do it"])

    monkeypatch.chdir(tmp_path)
    for path in (batch.TREE, batch.BENCH):
        path.parent.mkdir(parents=True)
    tree = SoulTree(version=2, name="t", roots=["mental"], nodes=[node("mental/crafts"), node("mental/old"),
                                                                     node("mental/crafts-soldering")])
    save_tree(tree, batch.TREE)
    old = _case("gardener-old-1", "an old task")
    batch.BENCH.write_text(json.dumps({"cases": [old]}))
    for command in (["init", "-q"], ["add", "."], ["-c", "user.name=T", "-c", "user.email=t@example.invalid",
                                                    "commit", "-qm", "base"]):
        subprocess.run(["git", *command], check=True)
    tree.nodes.append(node(SOLDER, "mental/crafts"))
    save_tree(tree, batch.TREE)
    batch.BENCH.write_text(json.dumps({"cases": [old, _case("gardener-crafts-soldering-1", "melt tin")]}))

    with pytest.raises(ValueError, match="so it stays"):  # committed, though the new node's case ids match it
        batch.draft([], ["mental/crafts-soldering"])
    assert batch.draft([], [SOLDER]) == {"ok": True, "dropped": [SOLDER], "draft": [], "need_cases": []}
    assert SOLDER not in load_tree(batch.TREE).node_map()
    assert json.loads(batch.BENCH.read_text())["cases"] == [old]
    with pytest.raises(ValueError, match="so it stays"):
        batch.draft([], ["mental/old"])
