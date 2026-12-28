"""The Compass benchmark stays consistent with the bundled Soul Tree and its runner's schema."""

import json
from collections import Counter
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from atma.soul_tree.schema import load_tree  # noqa: E402

SOUL_TREE = REPO_ROOT / "atma" / "soul_tree"
BENCHMARK = json.loads((SOUL_TREE / "benchmarks" / "compass_benchmark.json").read_text())
CASES = BENCHMARK["cases"]
NODES = load_tree(SOUL_TREE / "omni_soul_tree.yaml").node_map()
# The inputs evaluate_compass_benchmark reads for each kind of case.
INPUTS = {
    "search": ("query",),
    "progression": ("completed_node_ids",),
    "subspace_siblings": ("completed_node_ids",),
    "cross_domain_sparks": ("completed_node_ids",),
    "goal_bridge": ("completed_node_ids", "goal_node_ids"),
}
COMMON = {"id", "kind", "split", "expected_any", "rationale"}


def _input_ids(case):
    return [i for key in ("completed_node_ids", "goal_node_ids") for i in case.get(key, [])]


def _branch(node_id):
    return node_id.split("/")[:2]


def test_cases_match_the_runner_schema():
    for case in CASES:
        assert case["kind"] in INPUTS, case["id"]
        assert set(case) == COMMON | set(INPUTS[case["kind"]]), case["id"]
        assert all(case[key] for key in INPUTS[case["kind"]]), case["id"]


def test_cases_are_unique_and_cover_every_kind_and_split():
    assert 50 <= len(CASES) <= 100
    assert len({case["id"] for case in CASES}) == len(CASES)
    # One input may carry expectations for several kinds, never twice for one.
    keys = {json.dumps([case[key] for key in ("kind", *INPUTS[case["kind"]])]) for case in CASES}
    assert len(keys) == len(CASES)
    counts = Counter((case["kind"], case["split"]) for case in CASES)
    assert set(counts) == {(kind, split) for kind in INPUTS for split in ("dev_cal", "holdout")}


def test_cases_name_real_nodes_and_never_expect_their_own_input():
    for case in CASES:
        inputs = _input_ids(case)
        assert case["expected_any"], case["id"]
        assert set(inputs + case["expected_any"]) <= set(NODES), case["id"]
        assert not set(inputs) & set(case["expected_any"]), case["id"]


def test_cross_domain_sparks_leave_the_source_branches():
    for case in CASES:
        if case["kind"] == "cross_domain_sparks":
            sources = [_branch(node_id) for node_id in case["completed_node_ids"]]
            assert all(_branch(node_id) not in sources for node_id in case["expected_any"]), case["id"]


def test_tag_dependencies_are_acyclic():
    done, active = set(), set()

    def visit(node_id):
        assert node_id not in active, f"tag_dependencies cycle through {node_id}"
        if node_id in done:
            return
        active.add(node_id)
        for dependency in NODES[node_id].tag_dependencies:
            visit(dependency)
        active.remove(node_id)
        done.add(node_id)

    for node_id in NODES:
        visit(node_id)
