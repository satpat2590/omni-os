"""Unit, CLI, custom-tree, and optional ONNX tests for Atma Compass (OMNI-421)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import warnings

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from atma.cli import main as cli_main  # noqa: E402
from atma.soul_tree import (  # noqa: E402
    DEFAULT_COMPASS_BENCHMARK_PATH,
    DEFAULT_TREE_PATH,
    CompassEngine,
    CompassIndex,
    SoulNode,
    SoulTree,
    evaluate_compass_benchmark,
    load_compass_benchmark,
    load_tree,
    save_tree,
)


class _StubEncoder:
    """Deterministic test encoder that tracks encode() calls and batch sizes."""

    encoder_tag = "stub-8d"
    backend = "stub"

    def __init__(self, basis_map: dict[str, list[float]]) -> None:
        self.basis_map = basis_map
        self.calls: list[list[str]] = []

    def encode(self, texts: list[str]) -> np.ndarray:
        self.calls.append(list(texts))
        rows: list[list[float]] = []
        for text in texts:
            low = text.casefold()
            vec = np.zeros(8, dtype=np.float32)
            matched = False
            for key, weights in self.basis_map.items():
                if key.casefold() in low:
                    vec += np.asarray(weights, dtype=np.float32)
                    matched = True
            if not matched:
                vec[7] = 1.0
            rows.append(vec.tolist())
        return np.asarray(rows, dtype=np.float32)


def _sample_tree(*, include_extra_node: bool = False) -> SoulTree:
    nodes = [
        SoulNode(
            id="mental/mathematics",
            name="Mathematics",
            category="mental",
            parent=None,
            description="Foundational math.",
            outcome="I study mathematics.",
            examples=["Solve math problems"] * 5,
        ),
        SoulNode(
            id="mental/mathematics/single-variable-calculus",
            name="Single-Variable Calculus",
            category="mental",
            parent="mental/mathematics",
            description="Derivatives, chain rule, and integrals.",
            outcome="I master derivatives and integrals.",
            examples=["Practice the chain rule"] * 5,
        ),
        SoulNode(
            id="mental/mathematics/multivariable-calculus",
            name="Multivariable Calculus",
            category="mental",
            parent="mental/mathematics",
            description="Gradients, partial derivatives, and vector calculus.",
            outcome="I master gradients and multivariable integrals.",
            tag_dependencies=["mental/mathematics/single-variable-calculus"],
            examples=["Compute partial derivatives"] * 5,
        ),
        SoulNode(
            id="mental/mathematics/linear-algebra",
            name="Linear Algebra",
            category="mental",
            parent="mental/mathematics",
            description="Matrices, vectors, and eigenvalues.",
            outcome="I master vector spaces and matrices.",
            examples=["Find eigenvalues of a matrix"] * 5,
        ),
        SoulNode(
            id="mental/computer-science",
            name="Computer Science",
            category="mental",
            parent=None,
            description="Computing, algorithms, and software.",
            outcome="I build computing skills.",
            examples=["Write software"] * 5,
        ),
        SoulNode(
            id="mental/computer-science/machine-learning",
            name="Machine Learning",
            category="mental",
            parent="mental/computer-science",
            description="Gradient descent, backpropagation, and neural networks.",
            outcome="I build and train neural networks.",
            tag_dependencies=["mental/mathematics/multivariable-calculus"],
            examples=["Train a neural network with backpropagation"] * 5,
        ),
        SoulNode(
            id="mental/computer-science/machine-learning/deep-learning",
            name="Deep Learning",
            category="mental",
            parent="mental/computer-science/machine-learning",
            description="Transformers, CNNs, and representation learning.",
            outcome="I design deep neural architectures.",
            examples=["Implement a transformer"] * 5,
        ),
        SoulNode(
            id="mental/computer-science/logic-gates",
            name="Logic Gates and Digital Circuits",
            category="mental",
            parent="mental/computer-science",
            description="Boolean algebra, truth tables, and formal logic gates.",
            outcome="I design boolean logic circuits.",
            examples=["Build a boolean half adder"] * 5,
        ),
        SoulNode(
            id="mental/humanities",
            name="Humanities",
            category="mental",
            parent=None,
            description="Philosophy, literature, and history.",
            outcome="I explore human thought.",
            examples=["Read philosophy"] * 5,
        ),
        SoulNode(
            id="mental/humanities/formal-logic",
            name="Formal Logic",
            category="mental",
            parent="mental/humanities",
            description="Propositional logic, truth tables, and deductive proofs.",
            outcome="I reason with formal logic.",
            examples=["Write a truth table proof"] * 5,
        ),
        SoulNode(
            id="physical/movement",
            name="Movement",
            category="physical",
            parent=None,
            description="Physical endurance and strength.",
            outcome="I move and train my body.",
            examples=["Go for a run"] * 5,
        ),
    ]
    if include_extra_node:
        nodes.append(
            SoulNode(
                id="physical/movement/mobility",
                name="Mobility",
                category="physical",
                parent="physical/movement",
                description="Joint mobility and stretching.",
                outcome="I maintain healthy range of motion.",
                examples=["Stretch hips after running"] * 5,
            )
        )
    return SoulTree(
        version=2,
        name="test-compass-tree",
        roots=["physical", "mental", "financial", "social"],
        nodes=nodes,
    )


def _stub_encoder() -> _StubEncoder:
    return _StubEncoder(
        {
            "Single-Variable Calculus": [1.0, 0.2, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
            "Multivariable Calculus": [0.8, 0.7, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
            "Linear Algebra": [0.5, 0.5, 0.4, 0.0, 0.0, 0.0, 0.0, 0.0],
            "Machine Learning": [0.2, 0.9, 0.4, 0.0, 0.0, 0.0, 0.0, 0.0],
            "Deep Learning": [0.1, 0.85, 0.6, 0.0, 0.0, 0.0, 0.0, 0.0],
            "Logic Gates": [0.0, 0.0, 0.0, 0.95, 0.2, 0.0, 0.0, 0.0],
            "Formal Logic": [0.0, 0.0, 0.0, 0.95, 0.1, 0.0, 0.0, 0.0],
            "Movement": [0.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0],
            "Mobility": [0.0, 0.0, 0.0, 0.0, 0.0, 0.8, 0.6, 0.0],
        }
    )


def test_compass_index_cache_hit_and_incremental_single_forward_pass(tmp_path: Path):
    tree = _sample_tree(include_extra_node=False)
    enc = _stub_encoder()

    idx1 = CompassIndex.build_or_load(tree, encoder=enc, cache_dir=tmp_path)
    assert idx1.cache_hit is False
    assert idx1.encoded_count == len(tree.nodes)
    assert len(enc.calls) == 1
    assert idx1.cache_path is not None and idx1.cache_path.exists()

    # Exact reload: zero encode() calls
    idx2 = CompassIndex.build_or_load(tree, encoder=enc, cache_dir=tmp_path)
    assert idx2.cache_hit is True
    assert idx2.encoded_count == 0
    assert len(enc.calls) == 1

    # Add one new node: only that 1 node is encoded!
    tree2 = _sample_tree(include_extra_node=True)
    idx3 = CompassIndex.build_or_load(tree2, encoder=enc, cache_dir=tmp_path)
    assert idx3.cache_hit is False
    assert idx3.encoded_count == 1
    assert len(enc.calls) == 2
    assert len(enc.calls[1]) == 1
    assert "Mobility" in enc.calls[1][0]


def test_compass_search_similar_explore_and_bridge(tmp_path: Path):
    tree = _sample_tree()
    engine = CompassEngine(tree, encoder=_stub_encoder(), cache_dir=tmp_path)

    # search()
    sres = engine.search("Formal Logic", limit=3, category="mental")
    assert sres["results"][0]["node_id"] == "mental/humanities/formal-logic"
    assert sres["results"][0]["path"] == ["Humanities", "Formal Logic"]

    # similar() + cross_branch_only + unknown node error
    sim_cross = engine.similar("mental/humanities/formal-logic", limit=3, cross_branch_only=True)
    assert sim_cross["results"][0]["node_id"] == "mental/computer-science/logic-gates"
    assert all(not r["node_id"].startswith("mental/humanities") for r in sim_cross["results"])
    with pytest.raises(KeyError):
        engine.similar("mental/does-not-exist")

    # explore() with zero goals: 3 distinct lenses, empty goal_bridges
    exp0 = engine.explore(["mental/mathematics/single-variable-calculus"], limit=5)
    assert exp0["goal_bridges"] == []
    prog_ids = [r["node_id"] for r in exp0["progression"]]
    assert "mental/mathematics/multivariable-calculus" in prog_ids
    assert "mental/computer-science/machine-learning" in prog_ids  # 2-hop unlock
    sib_ids = [r["node_id"] for r in exp0["subspace_siblings"]]
    assert "mental/mathematics/linear-algebra" in sib_ids
    spark_ids = [r["node_id"] for r in exp0["cross_domain_sparks"]]
    assert all(not nid.startswith("mental/mathematics") for nid in spark_ids)
    assert "mental/computer-science/machine-learning" in spark_ids

    # explore() WITH goals: additive goal_bridges without hiding non-goal sparks
    exp_goal = engine.explore(
        ["mental/mathematics/single-variable-calculus"],
        goal_node_ids=["mental/computer-science/machine-learning"],
        limit=5,
    )
    bridge_ids = [r["node_id"] for r in exp_goal["goal_bridges"]]
    assert bridge_ids[0] == "mental/mathematics/multivariable-calculus"
    assert exp_goal["goal_bridges"][0]["relation"] == "dependency_bridge"
    assert "mental/computer-science/logic-gates" in [r["node_id"] for r in exp_goal["cross_domain_sparks"]]

    # explore() on parent node surfaces deeper children
    exp_parent = engine.explore(["mental/computer-science/machine-learning"], limit=5)
    assert "mental/computer-science/machine-learning/deep-learning" in [
        r["node_id"] for r in exp_parent["progression"]
    ]


def test_compass_custom_yaml_zero_shot_and_lexical_fallback(tmp_path: Path):
    # Custom Soul Tree YAML with zero tag_dependencies still bridges semantically & runs offline
    custom_tree = SoulTree(
        version=2,
        name="custom-craft-tree",
        roots=["physical", "mental", "financial", "social"],
        nodes=[
            SoulNode(
                id="mental/woodworking",
                name="Woodworking",
                category="mental",
                parent=None,
                description="Hand tools and furniture design.",
                outcome="I build furniture from wood.",
                examples=["Plane a rough walnut board"] * 5,
            ),
            SoulNode(
                id="mental/woodworking/joinery",
                name="Joinery",
                category="mental",
                parent="mental/woodworking",
                description="Mortise, tenon, and dovetail wood joinery.",
                outcome="I craft strong wood joints.",
                examples=["Cut dovetail joints"] * 5,
            ),
            SoulNode(
                id="mental/woodworking/finishing",
                name="Wood Finishing",
                category="mental",
                parent="mental/woodworking",
                description="Sanding wood, oil finishes, and shellac on wood joints.",
                outcome="I finish wood surfaces smoothly.",
                examples=["Sand and finish wood surfaces"] * 5,
            ),
            SoulNode(
                id="mental/architecture",
                name="Timber Architecture",
                category="mental",
                parent=None,
                description="Structural timber frames, joinery load paths, and drafting.",
                outcome="I design timber structures.",
                examples=["Draft a timber frame joinery truss"] * 5,
            ),
        ],
    )
    yaml_path = tmp_path / "custom_tree.yaml"
    save_tree(custom_tree, yaml_path)
    loaded = load_tree(yaml_path)

    # No nlp_dir -> lexical_fallback works zero-shot
    engine = CompassEngine(loaded, nlp_dir="/nonexistent/nlp", cache_dir=tmp_path / "cache")
    assert engine.index.backend == "lexical_fallback"

    sres = engine.search("dovetail joinery", limit=3)
    assert sres["results"][0]["node_id"] == "mental/woodworking/joinery"

    bres = engine.bridge(["mental/woodworking/finishing"], ["mental/architecture"], limit=3)
    assert bres["bridges"][0]["node_id"] == "mental/woodworking/joinery"
    assert bres["bridges"][0]["relation"] == "semantic_bridge"


def test_compass_benchmark_evaluator_and_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    tree = _sample_tree()
    yaml_path = tmp_path / "tree.yaml"
    save_tree(tree, yaml_path)

    bench_path = tmp_path / "bench.json"
    bench_path.write_text(
        json.dumps(
            {
                "version": 1,
                "cases": [
                    {
                        "id": "search-logic",
                        "kind": "search",
                        "query": "Formal Logic",
                        "expected_any": ["mental/humanities/formal-logic"],
                    },
                    {
                        "id": "similar-cross",
                        "kind": "similar",
                        "node_id": "mental/humanities/formal-logic",
                        "cross_branch_only": True,
                        "expected_any": ["mental/computer-science/logic-gates"],
                    },
                    {
                        "id": "prog-calc",
                        "kind": "progression",
                        "completed_node_ids": ["mental/mathematics/single-variable-calculus"],
                        "expected_any": ["mental/mathematics/multivariable-calculus"],
                    },
                    {
                        "id": "bridge-calc-ml",
                        "kind": "goal_bridge",
                        "completed_node_ids": ["mental/mathematics/single-variable-calculus"],
                        "goal_node_ids": ["mental/computer-science/machine-learning"],
                        "expected_any": ["mental/mathematics/multivariable-calculus"],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    engine = CompassEngine(tree, encoder=_stub_encoder(), cache_dir=tmp_path / "cache")
    report = evaluate_compass_benchmark(engine, json.loads(bench_path.read_text(encoding="utf-8")))
    assert report["total_cases"] == 4
    assert report["passed_cases"] == 4
    assert report["hit_rate"] == 1.0

    # CLI end-to-end (--json)
    cache_dir = tmp_path / "cli_cache"
    rc = cli_main(
        [
            "tree",
            "compass",
            "explore",
            "--file",
            str(yaml_path),
            "--nlp-dir",
            "/nonexistent/nlp",
            "--cache-dir",
            str(cache_dir),
            "--node",
            "mental/mathematics/single-variable-calculus",
            "--goal",
            "mental/computer-science/machine-learning",
            "--json",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["backend"] == "lexical_fallback"
    assert "mental/mathematics/multivariable-calculus" in [x["node_id"] for x in payload["goal_bridges"]]

    rc_eval = cli_main(
        [
            "tree",
            "compass",
            "eval",
            "--file",
            str(yaml_path),
            "--nlp-dir",
            "/nonexistent/nlp",
            "--cache-dir",
            str(cache_dir),
            "--benchmark",
            str(bench_path),
            "--json",
        ]
    )
    assert rc_eval == 0
    eval_payload = json.loads(capsys.readouterr().out)
    assert eval_payload["total_cases"] == 4

    # Missing benchmark file exits non-zero cleanly
    rc_missing = cli_main(
        [
            "tree",
            "compass",
            "eval",
            "--file",
            str(yaml_path),
            "--nlp-dir",
            "/nonexistent/nlp",
            "--cache-dir",
            str(cache_dir),
            "--benchmark",
            str(tmp_path / "missing.json"),
        ]
    )
    assert rc_missing == 1


def test_compass_live_onnx_minilm_when_available(tmp_path: Path):
    nlp_dir = os.environ.get("ATMA_TEST_NLP_DIR") or str(REPO_ROOT / ".omni-local" / "nlp")
    if not (Path(nlp_dir) / "encoder.onnx").exists():
        pytest.skip("No local ONNX encoder directory available (set ATMA_TEST_NLP_DIR).")

    tree = load_tree(DEFAULT_TREE_PATH)
    engine = CompassEngine(tree, nlp_dir=nlp_dir, cache_dir=tmp_path)
    assert engine.index.backend == "onnx"
    assert engine.index.vectors.shape == (len(tree.nodes), 384)
    assert engine.index.cache_hit is False

    # Reload hits cache cleanly
    engine2 = CompassEngine(tree, nlp_dir=nlp_dir, cache_dir=tmp_path)
    assert engine2.index.cache_hit is True
    assert engine2.index.encoded_count == 0
    res = engine2.search("Run a marathon without getting injured", limit=3)
    assert len(res["results"]) == 3

    bench = load_compass_benchmark(DEFAULT_COMPASS_BENCHMARK_PATH)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)
        report = evaluate_compass_benchmark(engine2, bench)
    assert not [w for w in caught if issubclass(w.category, RuntimeWarning)]
    assert report["total_cases"] >= 50
    assert report["by_kind"]["progression"]["hit_rate"] == 1.0
    assert report["by_kind"]["goal_bridge"]["hit_rate"] >= 0.90


def test_compass_own_tree_end_to_end_cli_subprocess(tmp_path: Path):
    """Prove 'own tree, own Compass' E2E via atma/bin/atma on a custom Soul Tree YAML."""
    atma_bin = REPO_ROOT / "atma" / "bin" / "atma"
    custom_tree = SoulTree(
        version=2,
        name="custom-culinary-craft-tree",
        roots=["physical", "mental", "financial", "social"],
        root_descriptions={
            "physical": "Hands-on kitchen craft and knife skills.",
            "mental": "Food science, fermentation, and flavor theory.",
            "financial": "Kitchen budgeting and sourcing.",
            "social": "Hosting dinners and shared meals.",
        },
        nodes=[
            SoulNode(
                id="physical/cooking",
                name="Cooking",
                category="physical",
                parent=None,
                description="Culinary technique, heat control, and bread baking.",
                outcome="I cook nourishing meals from scratch.",
                includes=["Knife skills, roasting, and bread baking"],
                excludes=["Food microbiology theory (use mental/food-science)"],
                examples=[
                    "Roast seasonal vegetables at high heat",
                    "Simmer a rich vegetable stock",
                    "Sear cast-iron skillet proteins cleanly",
                    "Practice julienne knife cuts",
                    "Bake a crusty country loaf",
                ],
            ),
            SoulNode(
                id="physical/cooking/bread-baking",
                name="Bread Baking",
                category="physical",
                parent="physical/cooking",
                description="Sourdough fermentation, hydration, shaping, and oven spring.",
                outcome="I bake naturally leavened sourdough bread.",
                includes=["Wild yeast starters, bulk fermentation, and scoring"],
                excludes=["Microbial biochemistry (use mental/food-science/fermentation)"],
                also_in=["mental/food-science/fermentation"],
                examples=[
                    "Feed a sourdough starter at peak activity",
                    "Stretch and fold high-hydration dough",
                    "Shape a taut boule before cold proof",
                    "Score sourdough dough before Dutch oven bake",
                    "Evaluate crumb structure and crust blister",
                ],
            ),
            SoulNode(
                id="physical/cooking/pastry",
                name="Pastry",
                category="physical",
                parent="physical/cooking",
                description="Laminated doughs, tarts, and precision baking.",
                outcome="I craft flaky pastries and desserts.",
                includes=["Croissant lamination, pate brisee, and custard"],
                excludes=["Sourdough loaves (use physical/cooking/bread-baking)"],
                examples=[
                    "Laminate butter into croissant dough",
                    "Blind-bake a crisp tart shell",
                    "Temper dark chocolate for ganache",
                    "Whisk a smooth pastry cream",
                    "Pipe choux pastry shells",
                ],
            ),
            SoulNode(
                id="mental/food-science",
                name="Food Science",
                category="mental",
                parent=None,
                description="Chemistry and microbiology behind cooking and preservation.",
                outcome="I understand why culinary techniques work.",
                includes=["Maillard reactions, emulsions, and fermentation"],
                excludes=["Hands-on kitchen prep (use physical/cooking)"],
                examples=[
                    "Study starch gelatinization temperatures",
                    "Analyze emulsion stability in sauces",
                    "Read about Maillard reaction kinetics",
                    "Track salt-to-weight ratios in brines",
                    "Compare enzymatic browning inhibitors",
                ],
            ),
            SoulNode(
                id="mental/food-science/fermentation",
                name="Fermentation Science",
                category="mental",
                parent="mental/food-science",
                description="Wild yeast ecology, lactic acid bacteria, and sourdough fermentation.",
                outcome="I control fermentation microbes and acidity.",
                includes=["Lactic acid bacteria, wild yeast, and pH curves"],
                excludes=["Daily bread shaping (use physical/cooking/bread-baking)"],
                tag_dependencies=["physical/cooking/bread-baking"],
                examples=[
                    "Measure sourdough fermentation pH over time",
                    "Balance acetic and lactic acid profiles",
                    "Culture lacto-fermented hot peppers",
                    "Log ambient temperature effects on yeast",
                    "Study wild yeast symbiosis in starters",
                ],
            ),
            SoulNode(
                id="mental/food-science/sensory-analysis",
                name="Sensory Analysis",
                category="mental",
                parent="mental/food-science",
                description="Flavor pairing, aroma compounds, and tasting calibration.",
                outcome="I evaluate flavor balance systematically.",
                includes=["Aroma wheel, acidity-fat balance, and blind tastings"],
                excludes=["Fermentation microbiology (use mental/food-science/fermentation)"],
                tag_dependencies=["mental/food-science/fermentation"],
                examples=[
                    "Run a blind olive oil tasting",
                    "Map volatile aroma compounds in spices",
                    "Calibrate salt and acid balance in soups",
                    "Score roast profiles with a tasting rubric",
                    "Compare single-origin cocoa flavor notes",
                ],
            ),
        ],
    )
    yaml_path = tmp_path / "custom_culinary_tree.yaml"
    save_tree(custom_tree, yaml_path)
    original_bytes = yaml_path.read_bytes()
    cache_dir = tmp_path / "compass_cache"

    def _run(args: list[str]) -> dict:
        env = os.environ.copy()
        env["ATMA_PYTHON"] = sys.executable
        proc = subprocess.run(
            [str(atma_bin), *args],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"CLI failed ({args}):\nstdout={proc.stdout}\nstderr={proc.stderr}"
        return json.loads(proc.stdout)

    val = _run(["soul-tree", "validate", "--file", str(yaml_path), "--no-catalog", "--json"])
    assert val["valid"] is True

    nlp_dir = os.environ.get("ATMA_TEST_NLP_DIR") or str(REPO_ROOT / ".omni-local" / "nlp")
    nlp_flag = nlp_dir if (Path(nlp_dir) / "encoder.onnx").exists() else "/nonexistent/nlp"

    search_res = _run(
        [
            "tree",
            "compass",
            "search",
            "sourdough fermentation",
            "--file",
            str(yaml_path),
            "--nlp-dir",
            nlp_flag,
            "--cache-dir",
            str(cache_dir),
            "--json",
        ]
    )
    assert search_res["tree_id"] == "custom-culinary-craft-tree"
    assert search_res["results"][0]["node_id"] in {
        "physical/cooking/bread-baking",
        "mental/food-science/fermentation",
    }

    sim_res = _run(
        [
            "tree",
            "compass",
            "similar",
            "physical/cooking/bread-baking",
            "--cross-branch",
            "--file",
            str(yaml_path),
            "--nlp-dir",
            nlp_flag,
            "--cache-dir",
            str(cache_dir),
            "--json",
        ]
    )
    assert sim_res["results"][0]["node_id"] == "mental/food-science/fermentation"

    exp_res = _run(
        [
            "tree",
            "compass",
            "explore",
            "--node",
            "physical/cooking/bread-baking",
            "--goal",
            "mental/food-science/sensory-analysis",
            "--file",
            str(yaml_path),
            "--nlp-dir",
            nlp_flag,
            "--cache-dir",
            str(cache_dir),
            "--json",
        ]
    )
    assert "mental/food-science/fermentation" in [r["node_id"] for r in exp_res["progression"]]
    assert "physical/cooking/pastry" in [r["node_id"] for r in exp_res["subspace_siblings"]]
    assert len(exp_res["cross_domain_sparks"]) >= 1
    assert "mental/food-science/fermentation" in [r["node_id"] for r in exp_res["goal_bridges"]]

    bridge_res = _run(
        [
            "tree",
            "compass",
            "bridge",
            "--from",
            "physical/cooking/bread-baking",
            "--to",
            "mental/food-science/sensory-analysis",
            "--file",
            str(yaml_path),
            "--nlp-dir",
            nlp_flag,
            "--cache-dir",
            str(cache_dir),
            "--json",
        ]
    )
    assert bridge_res["bridges"][0]["node_id"] == "mental/food-science/fermentation"
    assert any(cache_dir.glob("*.npz"))
    assert yaml_path.read_bytes() == original_bytes
    assert report["hit_rate"] >= 0.85


def test_compass_bundled_benchmark_lexical_fallback_zero_warnings(tmp_path: Path):
    tree = load_tree(DEFAULT_TREE_PATH)
    engine = CompassEngine(tree, nlp_dir="/nonexistent/nlp", cache_dir=tmp_path)
    assert engine.index.backend == "lexical_fallback"
    bench = load_compass_benchmark(DEFAULT_COMPASS_BENCHMARK_PATH)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)
        report = evaluate_compass_benchmark(engine, bench)
    assert not [w for w in caught if issubclass(w.category, RuntimeWarning)]
    assert report["total_cases"] >= 50
    assert report["by_kind"]["progression"]["hit_rate"] == 1.0
    assert report["by_kind"]["goal_bridge"]["hit_rate"] >= 0.90


def test_compass_own_tree_end_to_end_cli_subprocess(tmp_path: Path):
    """Prove 'own tree, own Compass' E2E via atma/bin/atma on a custom Soul Tree YAML."""
    atma_bin = REPO_ROOT / "atma" / "bin" / "atma"
    custom_tree = SoulTree(
        version=2,
        name="custom-culinary-craft-tree",
        roots=["physical", "mental", "financial", "social"],
        root_descriptions={
            "physical": "Hands-on kitchen craft and knife skills.",
            "mental": "Food science, fermentation, and flavor theory.",
            "financial": "Kitchen budgeting and sourcing.",
            "social": "Hosting dinners and shared meals.",
        },
        nodes=[
            SoulNode(
                id="physical/cooking",
                name="Cooking",
                category="physical",
                parent=None,
                description="Culinary technique, heat control, and bread baking.",
                outcome="I cook nourishing meals from scratch.",
                includes=["Knife skills, roasting, and bread baking"],
                excludes=["Food microbiology theory (use mental/food-science)"],
                examples=[
                    "Roast seasonal vegetables at high heat",
                    "Simmer a rich vegetable stock",
                    "Sear cast-iron skillet proteins cleanly",
                    "Practice julienne knife cuts",
                    "Bake a crusty country loaf",
                ],
            ),
            SoulNode(
                id="physical/cooking/bread-baking",
                name="Bread Baking",
                category="physical",
                parent="physical/cooking",
                description="Sourdough fermentation, hydration, shaping, and oven spring.",
                outcome="I bake naturally leavened sourdough bread.",
                includes=["Wild yeast starters, bulk fermentation, and scoring"],
                excludes=["Microbial biochemistry (use mental/food-science/fermentation)"],
                also_in=["mental/food-science/fermentation"],
                examples=[
                    "Feed a sourdough starter at peak activity",
                    "Stretch and fold high-hydration dough",
                    "Shape a taut boule before cold proof",
                    "Score sourdough dough before Dutch oven bake",
                    "Evaluate crumb structure and crust blister",
                ],
            ),
            SoulNode(
                id="physical/cooking/pastry",
                name="Pastry",
                category="physical",
                parent="physical/cooking",
                description="Laminated doughs, tarts, and precision baking.",
                outcome="I craft flaky pastries and desserts.",
                includes=["Croissant lamination, pate brisee, and custard"],
                excludes=["Sourdough loaves (use physical/cooking/bread-baking)"],
                examples=[
                    "Laminate butter into croissant dough",
                    "Blind-bake a crisp tart shell",
                    "Temper dark chocolate for ganache",
                    "Whisk a smooth pastry cream",
                    "Pipe choux pastry shells",
                ],
            ),
            SoulNode(
                id="mental/food-science",
                name="Food Science",
                category="mental",
                parent=None,
                description="Chemistry and microbiology behind cooking and preservation.",
                outcome="I understand why culinary techniques work.",
                includes=["Maillard reactions, emulsions, and fermentation"],
                excludes=["Hands-on kitchen prep (use physical/cooking)"],
                examples=[
                    "Study starch gelatinization temperatures",
                    "Analyze emulsion stability in sauces",
                    "Read about Maillard reaction kinetics",
                    "Track salt-to-weight ratios in brines",
                    "Compare enzymatic browning inhibitors",
                ],
            ),
            SoulNode(
                id="mental/food-science/fermentation",
                name="Fermentation Science",
                category="mental",
                parent="mental/food-science",
                description="Wild yeast ecology, lactic acid bacteria, and sourdough fermentation.",
                outcome="I control fermentation microbes and acidity.",
                includes=["Lactic acid bacteria, wild yeast, and pH curves"],
                excludes=["Daily bread shaping (use physical/cooking/bread-baking)"],
                tag_dependencies=["physical/cooking/bread-baking"],
                examples=[
                    "Measure sourdough fermentation pH over time",
                    "Balance acetic and lactic acid profiles",
                    "Culture lacto-fermented hot peppers",
                    "Log ambient temperature effects on yeast",
                    "Study wild yeast symbiosis in starters",
                ],
            ),
            SoulNode(
                id="mental/food-science/sensory-analysis",
                name="Sensory Analysis",
                category="mental",
                parent="mental/food-science",
                description="Flavor pairing, aroma compounds, and tasting calibration.",
                outcome="I evaluate flavor balance systematically.",
                includes=["Aroma wheel, acidity-fat balance, and blind tastings"],
                excludes=["Fermentation microbiology (use mental/food-science/fermentation)"],
                tag_dependencies=["mental/food-science/fermentation"],
                examples=[
                    "Run a blind olive oil tasting",
                    "Map volatile aroma compounds in spices",
                    "Calibrate salt and acid balance in soups",
                    "Score roast profiles with a tasting rubric",
                    "Compare single-origin cocoa flavor notes",
                ],
            ),
        ],
    )
    yaml_path = tmp_path / "custom_culinary_tree.yaml"
    save_tree(custom_tree, yaml_path)
    original_bytes = yaml_path.read_bytes()
    cache_dir = tmp_path / "compass_cache"

    def _run(args: list[str]) -> dict:
        env = os.environ.copy()
        env["ATMA_PYTHON"] = sys.executable
        proc = subprocess.run(
            [str(atma_bin), *args],
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"CLI failed ({args}):\nstdout={proc.stdout}\nstderr={proc.stderr}"
        return json.loads(proc.stdout)

    val = _run(["soul-tree", "validate", "--file", str(yaml_path), "--no-catalog", "--json"])
    assert val["valid"] is True

    nlp_dir = os.environ.get("ATMA_TEST_NLP_DIR") or str(REPO_ROOT / ".omni-local" / "nlp")
    nlp_flag = nlp_dir if (Path(nlp_dir) / "encoder.onnx").exists() else "/nonexistent/nlp"

    search_res = _run(
        [
            "tree",
            "compass",
            "search",
            "sourdough fermentation",
            "--file",
            str(yaml_path),
            "--nlp-dir",
            nlp_flag,
            "--cache-dir",
            str(cache_dir),
            "--json",
        ]
    )
    assert search_res["tree_id"] == "custom-culinary-craft-tree"
    assert search_res["results"][0]["node_id"] in {
        "physical/cooking/bread-baking",
        "mental/food-science/fermentation",
    }

    sim_res = _run(
        [
            "tree",
            "compass",
            "similar",
            "physical/cooking/bread-baking",
            "--cross-branch",
            "--file",
            str(yaml_path),
            "--nlp-dir",
            nlp_flag,
            "--cache-dir",
            str(cache_dir),
            "--json",
        ]
    )
    assert sim_res["results"][0]["node_id"] == "mental/food-science/fermentation"

    exp_res = _run(
        [
            "tree",
            "compass",
            "explore",
            "--node",
            "physical/cooking/bread-baking",
            "--goal",
            "mental/food-science/sensory-analysis",
            "--file",
            str(yaml_path),
            "--nlp-dir",
            nlp_flag,
            "--cache-dir",
            str(cache_dir),
            "--json",
        ]
    )
    assert "mental/food-science/fermentation" in [r["node_id"] for r in exp_res["progression"]]
    assert "physical/cooking/pastry" in [r["node_id"] for r in exp_res["subspace_siblings"]]
    assert len(exp_res["cross_domain_sparks"]) >= 1
    assert "mental/food-science/fermentation" in [r["node_id"] for r in exp_res["goal_bridges"]]

    bridge_res = _run(
        [
            "tree",
            "compass",
            "bridge",
            "--from",
            "physical/cooking/bread-baking",
            "--to",
            "mental/food-science/sensory-analysis",
            "--file",
            str(yaml_path),
            "--nlp-dir",
            nlp_flag,
            "--cache-dir",
            str(cache_dir),
            "--json",
        ]
    )
    assert bridge_res["bridges"][0]["node_id"] == "mental/food-science/fermentation"
    assert any(cache_dir.glob("*.npz"))
    assert yaml_path.read_bytes() == original_bytes
