"""Tests for Schema v3 typed facets, tag_dependencies propagation, and person-affinity graph (OMNI-90/91)."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from atma.cli import main as cli_main  # noqa: E402
from atma.soul_tree.affinity import (  # noqa: E402
    PersonSoulProfile,
    compute_affinity,
    evaluate_affinity_benchmark,
    expand_profile_weights,
    load_affinity_benchmark,
)
from atma.soul_tree.audit import audit_tree  # noqa: E402
from atma.soul_tree.drift import compute_content_hash, compute_structure_hash  # noqa: E402
from atma.soul_tree.schema import (  # noqa: E402
    DEFAULT_TREE_PATH,
    SoulNode,
    SoulTree,
    VALID_FACET_KEYS,
    load_tree,
    save_tree,
    tag_dependency_graph,
    validate_tree,
)
from utils.classifiers.base import SoulTreeView  # noqa: E402


def test_schema_v3_facets_roundtrip_and_v2_hash_preserved(tmp_path: Path) -> None:
    # A fixed tree, so that growing the live one does not fail this test.
    plain = SoulTree(
        version=2, name="v2-sample", roots=["mental"],
        nodes=[SoulNode(id="mental/design", name="Design", category="mental", parent=None, description="Product design",
                        outcome="Design better interfaces", includes=["ui design"], excludes=["backend"],
                        examples=["design a dashboard"])],
    )
    assert compute_content_hash(plain) == "9a1105fd812765879ad0074e096f862880331aae0052fc2815a0a79056891827"
    assert compute_structure_hash(plain) == "733738a8dc29aa71c41ebfd94e563ff051210465d5bf36e91bb8b2254b9024e7"

    # v3 tree with typed facets across all 5 canonical keys validates and round-trips.
    v3_tree = SoulTree(
        version=3,
        name="v3-sample",
        roots=["mental"],
        root_descriptions={"mental": {"description": "Cognitive skills", "outcome": "Learn"}},
        nodes=[
            SoulNode(
                id="mental/design",
                name="Design",
                category="mental",
                parent=None,
                description="Product design",
                outcome="Design better interfaces",
                includes=["ui design"],
                excludes=["backend"],
                examples=["design a dashboard", "wireframe onboarding", "audit typography", "build palette", "review spacing"],
                facets={
                    "genre": ["product"],
                    "subject": ["interfaces"],
                    "medium": ["visual"],
                    "value": ["clarity"],
                    "relationship": ["collaborative"],
                },
            ),
            SoulNode(
                id="mental/coding",
                name="Coding",
                category="mental",
                parent=None,
                description="Software coding",
                outcome="Write reliable code",
                includes=["python"],
                excludes=["painting"],
                examples=["write parser", "fix tests", "review pr", "refactor module", "profile loop"],
                tag_dependencies=["mental/design"],
            ),
        ],
    )
    assert set(v3_tree.get("mental/design").facets) == set(VALID_FACET_KEYS)
    assert validate_tree(v3_tree) == []
    assert tag_dependency_graph(v3_tree) == {"mental/coding": ["mental/design"]}

    out = tmp_path / "v3.yaml"
    save_tree(v3_tree, out, sharded=False)
    reloaded = load_tree(out)
    assert reloaded.version == 3
    assert reloaded.get("mental/design").facets["medium"] == ["visual"]

    # SoulTreeView carries tag_dependencies and facets cleanly.
    view = SoulTreeView.from_yaml(out)
    design_node = view.get_node("mental/design")
    coding_node = view.get_node("mental/coding")
    assert design_node.facets_dict()["medium"] == ["visual"]
    assert coding_node.tag_dependencies == ("mental/design",)
    assert "facets" in design_node.to_dict()

    # Audit exposes search_metadata counts.
    rep = audit_tree(v3_tree)
    assert rep["summary"]["search_metadata"]["tag_dependency_edges"] == 1
    assert rep["summary"]["search_metadata"]["facets_annotated_nodes"] == 1
    assert rep["summary"]["search_metadata"]["facet_counts_by_key"]["genre"] == 1

    # Invalid facet keys and duplicate facet values are rejected.
    bad = v3_tree.copy()
    bad.get("mental/design").facets["bogus"] = ["x"]
    assert any("invalid key 'bogus'" in e for e in validate_tree(bad))
    dup = v3_tree.copy()
    dup.get("mental/design").facets["genre"] = ["Product", "product"]
    assert any("duplicate entries" in e for e in validate_tree(dup))


def test_affinity_expansion_and_benchmark_accuracy(capsys) -> None:
    tree = load_tree(DEFAULT_TREE_PATH)

    # tag_dependencies cross-link propagates weight from ui-and-ux-design to frontend-and-ui
    prof = PersonSoulProfile("p_ux", {"mental/design/ui-and-ux-design": 1.0})
    expanded = expand_profile_weights(tree, prof)
    assert expanded["mental/design/ui-and-ux-design"] == 1.0
    assert expanded["mental/design"] == pytest.approx(0.5)
    assert expanded["mental/computer-science/software-engineering/frontend-and-ui"] == pytest.approx(0.35)

    # Curated compatibility benchmark must pass 100% (all 20 pairwise assertions)
    bench = load_affinity_benchmark()
    assert len(bench["profiles"]) >= 16
    assert len(bench["assertions"]) >= 20
    res = evaluate_affinity_benchmark(tree, bench)
    assert res["accuracy"] == 1.0, [r for r in res["results"] if not r["passed"]]

    # Embedding blend works with supplied dense vectors
    mock_embs = {
        "mental/design/ui-and-ux-design": [1.0, 0.0, 0.0],
        "mental/computer-science/software-engineering/frontend-and-ui": [0.9, 0.1, 0.0],
        "physical/strength-training/squats": [0.0, 0.0, 1.0],
    }
    p_fe = PersonSoulProfile("p_fe", {"mental/computer-science/software-engineering/frontend-and-ui": 1.0})
    p_sq = PersonSoulProfile("p_sq", {"physical/strength-training/squats": 1.0})
    near = compute_affinity(tree, prof, p_fe, embeddings=mock_embs)
    far = compute_affinity(tree, prof, p_sq, embeddings=mock_embs)
    assert near["embedding_similarity"] is not None
    assert near["score"] > far["score"]

    # CLI subcommand runs end-to-end
    assert cli_main(["soul-tree", "affinity", "--benchmark", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["accuracy"] == 1.0
