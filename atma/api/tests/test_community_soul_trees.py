"""End-to-end tests for Community Soul Trees (OMNI-214, OMNI-167, OMNI-223, OMNI-216, OMNI-217)."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from atma.soul_tree import registry  # noqa: E402
from atma.soul_tree.schema import (  # noqa: E402
    DEFAULT_TREE_PATH,
    SoulNode,
    SoulTree,
    load_tree,
    rename_node,
    resolve_runtime_tree,
    save_tree,
    sync_to_db,
)
from utils import dokim_groups, dokim_rules, governance, router, taxonomy  # noqa: E402
from utils.classifiers.base import SoulTreeView  # noqa: E402
from utils.classifiers.calibration import Calibration  # noqa: E402
from utils.classifiers.runtime import ModelArtifactManifest, compute_tree_hash  # noqa: E402
from utils.data import CompletionData, TaskCreate  # noqa: E402
from utils.dharma import complete_task_record  # noqa: E402
from utils.skill_tree import build_skill_tree_payload  # noqa: E402


def _make_community_pack(root: Path, tree_id: str = "demo-community", version: str = "1.0.0") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    tree = SoulTree(
        version=2,
        name=tree_id,
        roots=["mental", "physical"],
        root_descriptions={
            "mental": {"description": "Community mental skills", "outcome": "Learn"},
            "physical": {"description": "Community physical skills", "outcome": "Move"},
        },
        nodes=[
            SoulNode(
                id="mental/craft",
                name="Craft",
                category="mental",
                parent=None,
                description="Creative craft skills.",
                outcome="Improve craft.",
                includes=["craft practice"],
                excludes=["finance"],
                examples=[
                    "practice sketching",
                    "carve wooden spoon",
                    "study ceramics glaze",
                    "weave small basket",
                    "bind hand notebook",
                ],
            ),
            SoulNode(
                id="physical/trail",
                name="Trail",
                category="physical",
                parent=None,
                description="Trail movement.",
                outcome="Move outdoors.",
                includes=["trail walk"],
                excludes=["taxes"],
                examples=[
                    "walk ridge loop",
                    "hike forest path",
                    "pack trail lunch",
                    "check trail map",
                    "jog dirt track",
                ],
            ),
        ],
    )
    save_tree(tree, root / "tree.yaml", sharded=False)
    (root / "activity_catalog.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "revision": 1,
                "entries": [
                    {"phrase": "Walk ridge loop", "nodes": ["physical/trail"], "kind": "task"},
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (root / "dokim_groups.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "revision": 1,
                "groups": [
                    {
                        "id": "trail-workout",
                        "name": "Trail Workout",
                        "proof": "workout",
                        "nodes": ["physical/trail"],
                        "rule": {
                            "match": "any",
                            "clauses": [
                                {"provider": "whoop", "signal": "workout", "predicates": [{"field": "duration_min", "op": ">=", "value": 15}]}
                            ],
                        },
                    }
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (root / "soul-tree-pack.json").write_text(
        json.dumps(
            {
                "pack_version": 2,
                "tree_id": tree_id,
                "version": version,
                "name": tree_id,
                "owner": "community-test",
                "schema_version": 2,
            }
        ),
        encoding="utf-8",
    )
    return root


def test_sync_to_db_preserves_tag_identity_across_rename_and_retire(atma_db, clean_db) -> None:
    tree_v1 = SoulTree(
        version=2,
        name="identity-tree",
        roots=["mental"],
        root_descriptions={"mental": {"description": "Mental", "outcome": "Learn"}},
        nodes=[
            SoulNode(
                id="mental/writing",
                name="Writing",
                category="mental",
                parent=None,
                description="Writing",
                outcome="Write",
                includes=["essays"],
                excludes=["sports"],
                examples=["write note", "draft memo", "edit essay", "revise chapter", "polish story"],
            ),
            SoulNode(
                id="mental/writing/essays",
                name="Essays",
                category="mental",
                parent="mental/writing",
                description="Essays",
                outcome="Write essays",
                includes=["long form"],
                excludes=["poetry"],
                examples=["outline essay", "draft intro", "edit body", "add citations", "final proof"],
            ),
            SoulNode(
                id="mental/writing/poetry",
                name="Poetry",
                category="mental",
                parent="mental/writing",
                description="Poetry",
                outcome="Write poems",
                includes=["verse"],
                excludes=["essays"],
                examples=["write haiku", "draft sonnet", "revise meter", "read aloud", "polish lines"],
            ),
        ],
    )
    first = sync_to_db(tree_v1, atma_db, tree_id="identity-tree")
    assert first["created_count"] == 3
    essays_tid = first["tag_ids"]["mental/writing/essays"]
    poetry_tid = first["tag_ids"]["mental/writing/poetry"]

    # Attach a task + completion to Essays before renaming it.
    task_id = clean_db.query(
        "INSERT INTO public.tasks (title, category, assigned_to) VALUES ('Draft long essay', 'mental', 1) RETURNING id"
    )[0]["id"]
    clean_db.query(
        "INSERT INTO public.task_tags (task_id, tag_id, tree_id, node_id) VALUES (%s, %s, 'identity-tree', 'mental/writing/essays')",
        (task_id, essays_tid),
    )

    # Rename Essays -> Long Form Essays with explicit rename_map, and drop Poetry.
    tree_v2 = rename_node(tree_v1, "mental/writing/essays", "Long Form Essays")
    tree_v2.nodes = [n for n in tree_v2.nodes if n.id != "mental/writing/poetry"]
    second = sync_to_db(
        tree_v2,
        atma_db,
        tree_id="identity-tree",
        rename_map={"mental/writing/essays": "mental/writing/long-form-essays"},
        retire_missing=True,
    )
    assert second["tag_ids"]["mental/writing/long-form-essays"] == essays_tid
    assert second["retired_count"] == 1

    # Verify the existing row kept its ID, got renamed in place, and Poetry was soft-retired (never deleted).
    row = clean_db.query("SELECT id, name, node_id, retired_at FROM public.tags WHERE id = %s", (essays_tid,))[0]
    assert row["name"] == "Long Form Essays"
    assert row["node_id"] == "mental/writing/long-form-essays"
    assert row["retired_at"] is None
    poetry_row = clean_db.query("SELECT retired_at FROM public.tags WHERE id = %s", (poetry_tid,))[0]
    assert poetry_row["retired_at"] is not None
    # Existing task_tags link stays attached to the exact same tag_id.
    assert clean_db.query("SELECT tag_id FROM public.task_tags WHERE task_id = %s", (task_id,))[0]["tag_id"] == essays_tid


def test_unified_resolver_and_multi_tree_switch_preserves_history(owner_app, clean_db, tmp_path, monkeypatch) -> None:
    reg = tmp_path / "registry"
    pack_src = _make_community_pack(tmp_path / "community-pack")
    registry.install(pack_src, registry=reg)

    monkeypatch.setenv("ATMA_SOUL_TREE_REGISTRY", str(reg))
    for var in ("ATMA_SOUL_TREE_PACK", "ATMA_SOUL_TREE_PATH", "ATMA_ACTIVITY_CATALOG", "ATMA_DOKIM_GROUPS"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("OMNI_AI_PROVIDER", "offline")
    taxonomy.reset()
    router.reset()

    # 1. Start on reference tree: create & complete a task
    assert resolve_runtime_tree(registry=reg).source == "bundled"
    ref_task = governance.create(TaskCreate(title="Run 5k"), 1, 1)
    complete_task_record(ref_task["id"], CompletionData())
    ref_pts = build_skill_tree_payload(owner_id=1)["points"]
    assert ref_pts > 0
    assert clean_db.query("SELECT tree_id FROM public.task_tags WHERE task_id = %s", (ref_task["id"],))[0]["tree_id"] == "omni-soul-tree"

    # 2. Switch to community tree: resolver, taxonomy, SoulTreeView, dokim_groups all switch together
    registry.use("demo-community", registry=reg)
    taxonomy.reset()
    router.reset()

    resolved = resolve_runtime_tree(registry=reg)
    assert resolved.source == "registry" and resolved.tree_id == "demo-community"
    assert taxonomy.active_tree_identity() == ("demo-community", "1.0.0")
    assert SoulTreeView.load_default().name == "demo-community"
    assert dokim_groups.load().groups[0].id == "trail-workout"

    # Community task gets stamped with demo-community; reference points stay hidden while switched
    comm_task = governance.create(TaskCreate(title="Walk ridge loop (sample)", description="UAT test sample"), 1, 1)
    assert comm_task["classification"]["method"] == "catalog"
    assert comm_task["classification"]["node_id"] == "physical/trail"
    complete_task_record(comm_task["id"], CompletionData())
    assert clean_db.query("SELECT tree_id, tree_version, node_id FROM public.task_tags WHERE task_id = %s", (comm_task["id"],))[0] == {
        "tree_id": "demo-community",
        "tree_version": "1.0.0",
        "node_id": "physical/trail",
    }
    comm_pts = build_skill_tree_payload(owner_id=1)["points"]
    assert comm_pts > 0
    assert build_skill_tree_payload(owner_id=1, tree_id="omni-soul-tree")["points"] == ref_pts

    # 3. Switch back to reference tree: reference points restored identically; community points untouched
    registry.use("omni-soul-tree", registry=reg)
    taxonomy.reset()
    router.reset()
    assert build_skill_tree_payload(owner_id=1)["points"] == ref_pts
    assert build_skill_tree_payload(owner_id=1, tree_id="demo-community")["points"] == comm_pts

    # Explicit env override wins over registry
    monkeypatch.setenv("ATMA_SOUL_TREE_PATH", str(DEFAULT_TREE_PATH))
    assert resolve_runtime_tree(registry=reg).source == "env_path"


def test_per_tree_odin_manifest_and_calibration_refuse_mismatches(tmp_path, monkeypatch) -> None:
    tree = SoulTreeView.load_default()
    thash = compute_tree_hash(tree)
    manifest = ModelArtifactManifest(
        backend_type="prototype_head",
        model_id="m1",
        tree_hash=thash,
        hardware_target="cpu",
        tree_id="omni-soul-tree",
        tree_version="1.1.0",
    )
    assert manifest.matches_tree(tree, tree_id="omni-soul-tree", tree_version="1.1.0")
    assert not manifest.matches_tree(tree, tree_id="other-tree", tree_version="1.1.0")
    assert not manifest.matches_tree(tree, tree_id="omni-soul-tree", tree_version="2.0.0")
    with pytest.raises(ValueError, match="tree_id"):
        manifest.validate_for_tree(tree, tree_id="other-tree", tree_version="1.1.0")
    with pytest.raises(ValueError, match="tree_version"):
        manifest.validate_for_tree(tree, tree_id="omni-soul-tree", tree_version="2.0.0")

    # Calibration targeting a different tree_id is refused by router.calibration()
    cal_file = tmp_path / "cal.json"
    Calibration(a=1.1, b=-0.2, scorer="flat_fusion", tree_id="other-tree", tree_version="1.0.0").save(cal_file)
    monkeypatch.setenv("ATMA_CLASSIFIER_CALIBRATION", str(cal_file))
    monkeypatch.setenv("ATMA_CLASSIFIER_BACKEND", "flat_fusion")
    assert router.calibration() is None


def test_uat_sample_noise_robustness() -> None:
    assert taxonomy.match("Go to the gym (sample)", description="UAT test sample") is not None
    assert taxonomy.match("Run 5k [test]", description="test sample task") is not None
    # Real non-boilerplate descriptions still block deterministic catalog matching.
    assert taxonomy.match("Run 5k", description="with ankle brace after physical therapy") is None
