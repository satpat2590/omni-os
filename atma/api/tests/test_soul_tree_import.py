"""`soul-tree import`: a batch of nodes and cases goes in whole, or not at all (OMNI-191, OMNI-308)."""
from __future__ import annotations

import json

import pytest
import yaml

from atma.cli import main
from atma.soul_tree import SoulNode, SoulTree, load_tree, save_tree, validate_tree
from atma.soul_tree.drift import build_snapshot
from atma.soul_tree.schema import remove_node, rename_node

WORDS = {
    "running": ["Jog around the lake", "Sprint uphill repeats", "Finish a marathon plan", "Lace up for a tempo effort", "Join the parkrun"],
    "chess": ["Study rook endings", "Solve tactics puzzles", "Annotate a lost game", "Memorize an opening line", "Play a rated blitz match"],
    "pottery": ["Center clay on the wheel", "Glaze three bowls", "Trim a foot ring", "Load the kiln", "Wedge fresh porcelain"],
    "sailing": ["Rig the mainsail", "Tack across the bay", "Tie a bowline", "Read the harbor chart", "Dock in a crosswind"],
}


def make(node_id: str, name: str, key: str, **extra) -> dict:
    return dict(name=name, category=node_id.split("/")[0], parent=None, description=f"{name} skill and practice.",
                outcome=f"I intend to improve at {name.lower()}.", includes=[f"{name} drills"],
                excludes=[f"Anything that is not {name.lower()}"], examples=WORDS[key], **extra)


@pytest.fixture()
def files(tmp_path):
    tree = SoulTree(version=2, name="t", roots=["physical", "mental"],
                    root_descriptions={r: {"description": r, "outcome": f"I intend {r}."} for r in ("physical", "mental")},
                    nodes=[SoulNode(id=f"{c}/{k}", **make(f"{c}/{k}", k.title(), k))
                           for c, k in (("physical", "running"), ("mental", "chess"))])
    save_tree(tree, tmp_path / "tree.yaml")
    (tmp_path / "bench.json").write_text(json.dumps({"version": 1, "cases": []}))
    return tmp_path


def batch(files, **changes) -> str:
    data = {
        "nodes": [make("mental/pottery", "Pottery", "pottery"),
                  make("physical/sailing", "Sailing", "sailing", also_in=["mental/pottery"])],
        "cases": [{"id": f"{n}-{s}", "title": f"{n.split('/')[1]} number {i}", "node": n, "split": s}
                  for n in ("mental/pottery", "physical/sailing") for i, s in enumerate(("dev_cal", "holdout"))],
    }
    data.update(changes)
    path = files / "batch.yaml"
    path.write_text(yaml.safe_dump(data))
    return str(path)


def run(files, path, *extra) -> int:
    return main(["soul-tree", "import", path, "--file", str(files / "tree.yaml"), "--benchmark",
                 str(files / "bench.json"), "--no-semantic", *extra])


def test_import_writes_nodes_cases_and_second_homes(files, capsys):
    assert run(files, batch(files), "--json") == 0
    report = json.loads(capsys.readouterr().out)
    assert report["added"] == ["mental/pottery", "physical/sailing"] and report["written"]
    tree = load_tree(files / "tree.yaml")
    assert tree.node_map()["physical/sailing"].also_in == ["mental/pottery"]
    cases = json.loads((files / "bench.json").read_text())["cases"]
    assert len(cases) == 4 and cases[0]["expected_path"] == ["Pottery"]


@pytest.mark.parametrize("change,code", [
    (lambda b: b["nodes"][0].update(parent="mental/missing"), "invalid_node"),
    (lambda b: b["nodes"][0].update(colour="red"), "unknown_field"),
    (lambda b: b["nodes"][0].update(id="mental/ceramics"), "id_mismatch"),
    (lambda b: b["nodes"][1].update(also_in=["physical/running"]), "invalid_tree"),
    (lambda b: b["nodes"][0].update(examples=["Glaze a bowl"]), "too_few_examples"),
    (lambda b: b["cases"].pop(), "too_few_cases"),
    (lambda b: b["cases"][0].update(title="Load the kiln"), "leaked_example"),
    (lambda b: b["cases"][0].update(node="mental/missing"), "invalid_case"),
    (lambda b: b["cases"][0].update(title=b["cases"][1]["title"]), "duplicate_case"),
])
def test_one_problem_writes_nothing(files, capsys, change, code):
    path = batch(files)
    data = yaml.safe_load(open(path))
    change(data)
    open(path, "w").write(yaml.safe_dump(data))
    before = (files / "tree.yaml").read_bytes(), (files / "bench.json").read_bytes()
    assert run(files, path, "--json") == 1
    report = json.loads(capsys.readouterr().out)
    assert code in {p["code"] for p in report["problems"]} and not report["written"]
    assert before == ((files / "tree.yaml").read_bytes(), (files / "bench.json").read_bytes())


def test_dry_run_writes_nothing(files, capsys):
    before = (files / "tree.yaml").read_bytes()
    assert run(files, batch(files), "--dry-run") == 0
    assert "Would import 2 nodes" in capsys.readouterr().out
    assert before == (files / "tree.yaml").read_bytes()


def test_also_in_follows_renames_and_removals(files):
    assert run(files, batch(files)) == 0
    tree = load_tree(files / "tree.yaml")
    renamed = rename_node(tree, "mental/pottery", "Ceramics")
    assert renamed.node_map()["physical/sailing"].also_in == ["mental/ceramics"]
    removed = remove_node(tree, "mental/pottery")
    assert removed.node_map()["physical/sailing"].also_in == [] and validate_tree(removed) == []
    # The field changes a node's own fingerprint, and only when it is set.
    plain = load_tree(files / "tree.yaml")
    plain.node_map()["physical/sailing"].also_in = []
    assert build_snapshot(plain) != build_snapshot(tree)
