"""Read-only Dharma audit and classification fingerprinting tests."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from atma.cli import main as cli_main  # noqa: E402
from utils import daily, dharma_audit, governance, router  # noqa: E402
from utils.classifiers import SoulTreeView  # noqa: E402
from utils.classifiers.identity import classification_fingerprint  # noqa: E402
from utils.data import TaskCreate  # noqa: E402
from utils.router import Route  # noqa: E402


@pytest.fixture
def offline_router(monkeypatch):
    for key in (
        "ATMA_CLASSIFIER",
        "ATMA_CLASSIFIER_BACKEND",
        "ATMA_CLASSIFIER_CALIBRATION",
        "ATMA_AUTOTAG_MIN_CONFIDENCE",
        "ATMA_SOUL_TREE_PATH",
        "ATMA_ERRANDS",
        "ATMA_DHARMA_REPORT_DIR",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ATMA_CLASSIFIER_NLP_DIR", "")
    router.reset()
    yield
    router.reset()


def _leaf_nodes(tree: SoulTreeView) -> list:
    leaves = [node for node in tree.nodes if len(node.path) >= 2]
    assert len(leaves) >= 2
    return leaves


def _tag_for(clean_db, category: str, path: list[str]) -> int:
    with clean_db.cursor() as cur:
        return router.resolve_tree_tag(cur, category, path)


def _route_for(node, *, confidence: float = 0.95) -> Route:
    return Route(
        classifier="test",
        method="hierarchical",
        confidence=confidence,
        paths=[
            {
                "category": node.category,
                "path": list(node.path),
                "node_id": node.id,
                "confidence": confidence,
            }
        ],
    )


def _add_task(clean_db, title: str, category: str | None, decision: dict | None, links=()) -> int:
    row = clean_db.query(
        "INSERT INTO tasks(title,description,category,classification) VALUES (%s,%s,%s,%s) RETURNING id",
        (title, "private task details", category, json.dumps(decision) if decision is not None else None),
    )[0]
    for tag_id in links:
        clean_db.query("INSERT INTO task_tags(task_id,tag_id) VALUES (%s,%s)", (row["id"], tag_id))
    return int(row["id"])


def _snapshot(clean_db) -> dict:
    return {
        "tasks": clean_db.query("SELECT id,title,description,category,classification,is_active FROM tasks ORDER BY id"),
        "task_tags": clean_db.query("SELECT task_id,tag_id FROM task_tags ORDER BY task_id,tag_id"),
        "tags": clean_db.query("SELECT id,name,category,parent_tag_id FROM tags ORDER BY id"),
    }


def _by_id(result: dict) -> dict[int, dict]:
    return {int(task["task_id"]): task for task in result["tasks"]}


# ---------------------------------------------------------------------------
# Fingerprints
# ---------------------------------------------------------------------------


def test_classification_snapshot_records_tree_and_model_fingerprints(clean_db, offline_router):
    created = governance.create(TaskCreate(title="Practice Hiragana Alphabet"), 1, 1)
    row = clean_db.query("SELECT classification FROM tasks WHERE id=%s", (created["id"],))[0]
    decision = row["classification"]
    current = classification_fingerprint()

    for field in ("tree_hash", "tree_content_hash", "model_id", "model_hash"):
        assert decision[field] == current[field], field
    assert decision["classified_at"]
    assert decision["model_id"]


def test_daily_revisits_hierarchical_task_when_fingerprint_is_stale(clean_db, offline_router, monkeypatch):
    tree = SoulTreeView.load_default()
    node = _leaf_nodes(tree)[0]
    tag = _tag_for(clean_db, node.category, list(node.path))
    title = "Refactor quantum widget telemetry"
    decision = {
        "policy_version": 2,
        "policy": "stale-policy",
        "method": "hierarchical",
        "tag_id": tag,
        "node_id": node.id,
        "path": list(node.path),
        "hint": None,
        "assigned_category": node.category,
        "input_title": title,
        "input_description": None,
        "kind": "task",
        "tree_hash": "old-tree",
        "tree_content_hash": "old-content",
        "model_id": "old-model",
        "model_hash": "old-model-hash",
        "classified_at": "2020-01-01T00:00:00+00:00",
    }
    auto_id = _add_task(clean_db, title, node.category, decision, links=[tag])

    manual_title = "Keep this manual tag"
    manual = dict(decision, method="manual", input_title=manual_title, policy="manual-policy")
    manual_id = _add_task(clean_db, manual_title, node.category, manual, links=[tag])

    monkeypatch.setattr(router, "route", lambda *args, **kwargs: _route_for(node))
    stats = daily.run(mode="offline")

    assert stats["classified"] == 1
    after = clean_db.query("SELECT classification FROM tasks WHERE id=%s", (auto_id,))[0]["classification"]
    assert after["policy"] != "stale-policy"
    assert after["tree_hash"] == classification_fingerprint()["tree_hash"]
    assert after["method"] == "hierarchical"
    # Manual tags stay untouched even though their fingerprint is old.
    manual_after = clean_db.query("SELECT classification FROM tasks WHERE id=%s", (manual_id,))[0]["classification"]
    assert manual_after == manual


def test_daily_revisits_flat_fusion_task_when_fingerprint_is_stale(clean_db, offline_router, monkeypatch):
    tree = SoulTreeView.load_default()
    node = _leaf_nodes(tree)[0]
    tag = _tag_for(clean_db, node.category, list(node.path))
    title = "Refresh flat fusion telemetry"
    stale = {
        "policy_version": 2,
        "policy": "stale-policy",
        "method": "flat_fusion",
        "tag_id": tag,
        "node_id": node.id,
        "path": list(node.path),
        "hint": None,
        "assigned_category": node.category,
        "input_title": title,
        "input_description": None,
        "kind": "task",
        "tree_hash": "old-tree",
        "tree_content_hash": "old-content",
        "model_id": "old-model",
        "model_hash": "old-model-hash",
        "classified_at": "2020-01-01T00:00:00+00:00",
    }
    task_id = _add_task(clean_db, title, node.category, stale, links=[tag])
    monkeypatch.setattr(
        router,
        "route",
        lambda *args, **kwargs: router.Route(
            classifier="flat_fusion",
            method="flat_fusion",
            confidence=0.95,
            paths=[{"category": node.category, "path": list(node.path), "node_id": node.id, "confidence": 0.95}],
        ),
    )
    stats = daily.run(mode="offline")
    assert stats["classified"] == 1
    after = clean_db.query("SELECT classification FROM tasks WHERE id=%s", (task_id,))[0]["classification"]
    assert after["method"] == "flat_fusion"
    assert after["tree_hash"] == classification_fingerprint()["tree_hash"]


def test_daily_api_mode_skips_local_router_while_hybrid_uses_it(clean_db, offline_router, monkeypatch):
    tree = SoulTreeView.load_default()
    local_node, api_node = _leaf_nodes(tree)[:2]
    local_tag = _tag_for(clean_db, local_node.category, list(local_node.path))
    api_tag = _tag_for(clean_db, api_node.category, list(api_node.path))

    route_calls = []

    def fake_route(text, description=None, hint=None):
        route_calls.append(text)
        return router.Route(
            classifier="flat_fusion",
            method="flat_fusion",
            confidence=0.95,
            paths=[{"category": local_node.category, "path": list(local_node.path),
                    "node_id": local_node.id, "confidence": 0.95}],
        )

    provider_calls = []

    def fake_complete(messages):
        provider_calls.append(messages)
        return json.dumps({
            "source": "title",
            "target": f"tag:{api_tag}",
        })

    monkeypatch.setattr(router, "route", fake_route)

    # 1. mode="api" skips local router.route() for free-form tasks and sends them to complete(),
    #    while still matching exact catalog entries locally and keeping declined tasks unlinked.
    freeform_api = _add_task(clean_db, "Draft custom distributed consensus notes", None, None)
    catalog_task = int(clean_db.query(
        "INSERT INTO tasks(title, category) VALUES ('Go to the gym', 'unclassified') RETURNING id"
    )[0]["id"])
    stats_api = daily.run(complete=fake_complete, model="test-model", mode="api")
    assert route_calls == []
    assert stats_api["calls"] == 1
    assert stats_api["classified"] == 2
    api_after = clean_db.query("SELECT classification FROM tasks WHERE id=%s", (freeform_api,))[0]["classification"]
    assert api_after["method"] == "provider"
    assert api_after["tag_id"] == api_tag
    assert api_after["model"] == "test-model"
    cat_after = clean_db.query("SELECT classification FROM tasks WHERE id=%s", (catalog_task,))[0]["classification"]
    assert cat_after["method"] == "catalog"
    assert cat_after["path"] == ["Movement"]

    # 2. mode="hybrid" runs local router.route() first and does not call complete() when confident.
    freeform_hybrid = _add_task(clean_db, "Explore novel algebraic topology proofs", None, None)
    stats_hybrid = daily.run(complete=fake_complete, model="test-model", mode="hybrid")
    assert len(route_calls) == 1
    assert stats_hybrid["calls"] == 0
    assert stats_hybrid["classified"] == 1
    hybrid_after = clean_db.query("SELECT classification FROM tasks WHERE id=%s", (freeform_hybrid,))[0]["classification"]
    assert hybrid_after["method"] == "flat_fusion"
    assert hybrid_after["tag_id"] == local_tag


# ---------------------------------------------------------------------------
# Audit buckets
# ---------------------------------------------------------------------------


def test_audit_reports_buckets_and_never_rewrites_manual_tags(clean_db, offline_router, monkeypatch):
    tree = SoulTreeView.load_default()
    node_a, node_b = _leaf_nodes(tree)[:2]
    tag_a = _tag_for(clean_db, node_a.category, list(node_a.path))
    tag_b = _tag_for(clean_db, node_b.category, list(node_b.path))
    current = classification_fingerprint(tree)

    # 1. untagged: no snapshot, no links.
    untagged = _add_task(clean_db, "Untagged growth task", None, None)

    # 2. stale: linked and agrees with a fresh route, but classified by an older tree/model.
    stale_decision = dict(
        method="hierarchical",
        tag_id=tag_a,
        path=list(node_a.path),
        assigned_category=node_a.category,
        kind="task",
        tree_hash="old",
        tree_content_hash="old",
        model_id="old",
        model_hash="old",
    )
    stale = _add_task(clean_db, "Stale but correct", node_a.category, stale_decision, links=[tag_a])

    # 3. resolved: current fingerprint and fresh route agree.
    resolved_decision = dict(
        method="hierarchical",
        tag_id=tag_a,
        path=list(node_a.path),
        assigned_category=node_a.category,
        kind="task",
        **{field: current[field] for field in ("tree_hash", "tree_content_hash", "model_id", "model_hash")},
    )
    resolved = _add_task(clean_db, "Fresh and correct", node_a.category, resolved_decision, links=[tag_a])

    # 4. manual_conflict: manual tag stays the gold label; audit only reports the conflict.
    manual_decision = dict(
        method="manual",
        tag_id=tag_a,
        path=list(node_a.path),
        assigned_category=node_a.category,
        kind="task",
        **{field: current[field] for field in ("tree_hash", "tree_content_hash", "model_id", "model_hash")},
    )
    manual = _add_task(clean_db, "Manual tag that Odin would move", node_a.category, manual_decision, links=[tag_a])

    # 5. corrupt_link: snapshot says tag_a, task_tags says tag_b.
    corrupt_decision = dict(resolved_decision, input_title="Corrupt link task")
    corrupt = _add_task(clean_db, "Corrupt link task", node_a.category, corrupt_decision, links=[tag_b])

    # 6. retired_node: linked to a tag that is no longer in the Soul Tree.
    retired_row = clean_db.query(
        "INSERT INTO tags(name,category,parent_tag_id) VALUES ('Retired Node',%s,NULL) RETURNING id",
        (node_a.category,),
    )[0]
    retired_tag = int(retired_row["id"])
    retired_decision = dict(
        method="hierarchical",
        tag_id=retired_tag,
        path=["Retired Node"],
        assigned_category=node_a.category,
        kind="task",
        **{field: current[field] for field in ("tree_hash", "tree_content_hash", "model_id", "model_hash")},
    )
    retired = _add_task(clean_db, "Linked to retired node", node_a.category, retired_decision, links=[retired_tag])

    # 7. kind_mismatch: snapshot claims an errand while the stored task is a growth task.
    mismatch_decision = dict(
        method="errand",
        tag_id=None,
        path=[],
        assigned_category="errand",
        kind="errand",
        **{field: current[field] for field in ("tree_hash", "tree_content_hash", "model_id", "model_hash")},
    )
    mismatch = _add_task(clean_db, "Errand snapshot on growth task", node_a.category, mismatch_decision, links=[])

    # 8. errand: excluded from the audit entirely.
    errand_row = clean_db.query(
        "INSERT INTO tasks(title,description,category,classification) VALUES (%s,%s,'errand',%s) RETURNING id",
        ("Take out the bins", "private", json.dumps({"method": "errand", "kind": "errand"})),
    )[0]
    errand = int(errand_row["id"])

    def fake_route(title, *args, **kwargs):
        if title == "Manual tag that Odin would move":
            return _route_for(node_b)
        if title == "Linked to retired node":
            return _route_for(node_b)
        if title == "Errand snapshot on growth task":
            return _route_for(node_a)
        if title == "Untagged growth task":
            return _route_for(node_a)
        if title in ("Stale but correct", "Fresh and correct", "Corrupt link task"):
            return _route_for(node_a)
        return Route(classifier="test", method="needs_context", confidence=0.1, abstain_reason="low_confidence")

    monkeypatch.setattr(router, "route", fake_route)
    before = _snapshot(clean_db)
    result = dharma_audit.audit(limit=100)
    after = _snapshot(clean_db)
    assert after == before, "audit must be read-only"

    tasks = _by_id(result)
    assert errand not in tasks, "errands have no Soul Tree tags by design"
    assert tasks[untagged]["bucket"] == "untagged"
    assert tasks[stale]["bucket"] == "stale"
    assert tasks[resolved]["bucket"] == "resolved"
    assert tasks[manual]["bucket"] == "manual_conflict"
    assert tasks[manual]["manual"] is True
    assert "suspected_misroute" not in tasks[manual]["signals"], "manual tags are gold labels"
    assert tasks[corrupt]["bucket"] == "corrupt_link"
    assert tasks[retired]["bucket"] == "retired_node"
    assert tasks[mismatch]["bucket"] == "kind_mismatch"

    assert result["counts"]["resolved"] == 1
    assert sum(result["counts"].values()) == result["total_scanned"] == 7
    for task in result["tasks"]:
        assert task["current"]["tag_ids"] is not None


def test_audit_reports_unresolved_when_current_odin_abstains(clean_db, offline_router, monkeypatch):
    tree = SoulTreeView.load_default()
    current = classification_fingerprint(tree)
    decision = {
        "method": "hierarchical",
        "tag_id": None,
        "path": [],
        "assigned_category": "mental",
        "kind": "task",
        **{field: current[field] for field in ("tree_hash", "tree_content_hash", "model_id", "model_hash")},
    }
    task_id = _add_task(clean_db, "Crypto tax strategy", "mental", decision, links=[])
    monkeypatch.setattr(
        router,
        "route",
        lambda *args, **kwargs: Route(
            classifier="test", method="needs_context", confidence=0.2, abstain_reason="low_confidence"
        ),
    )
    result = dharma_audit.audit(limit=50)
    task = _by_id(result)[task_id]
    assert task["bucket"] == "untagged"
    assert "unresolved" in task["signals"]
    assert result["signals"]["unresolved"] == 1


def test_audit_since_window_excludes_old_tasks_and_rejects_bad_format(clean_db, offline_router, monkeypatch):
    tree = SoulTreeView.load_default()
    node = _leaf_nodes(tree)[0]
    tag = _tag_for(clean_db, node.category, list(node.path))
    current = classification_fingerprint(tree)
    decision = dict(
        method="hierarchical",
        tag_id=tag,
        path=list(node.path),
        assigned_category=node.category,
        kind="task",
        **{field: current[field] for field in ("tree_hash", "tree_content_hash", "model_id", "model_hash")},
    )
    old_id = _add_task(clean_db, "Old growth task", node.category, decision, links=[tag])
    new_id = _add_task(clean_db, "Recent growth task", node.category, decision, links=[tag])
    clean_db.query(
        "UPDATE tasks SET created_at = now() - interval '200 days' WHERE id=%s", (old_id,)
    )
    monkeypatch.setattr(router, "route", lambda *args, **kwargs: _route_for(node))

    result = dharma_audit.audit(limit=50, since="90d")
    assert [task["task_id"] for task in result["tasks"]] == [new_id]
    assert result["since"] is not None
    with pytest.raises(ValueError):
        dharma_audit.parse_since("last week")


# ---------------------------------------------------------------------------
# Privacy-safe aggregate + detailed local report
# ---------------------------------------------------------------------------


def test_cli_emits_aggregate_only_and_writes_detailed_report_locally(
    clean_db, offline_router, monkeypatch, tmp_path, capsys
):
    tree = SoulTreeView.load_default()
    node = _leaf_nodes(tree)[0]
    tag = _tag_for(clean_db, node.category, list(node.path))
    secret_title = "Sensitive therapy journal topic XYZ"
    secret_description = "private description that must stay local"
    current = classification_fingerprint(tree)
    decision = dict(
        method="manual",
        tag_id=tag,
        path=list(node.path),
        assigned_category=node.category,
        kind="task",
        **{field: current[field] for field in ("tree_hash", "tree_content_hash", "model_id", "model_hash")},
    )
    row = clean_db.query(
        "INSERT INTO tasks(title,description,category,classification) VALUES (%s,%s,%s,%s) RETURNING id",
        (secret_title, secret_description, node.category, json.dumps(decision)),
    )[0]
    clean_db.query("INSERT INTO task_tags(task_id,tag_id) VALUES (%s,%s)", (row["id"], tag))

    other = _leaf_nodes(tree)[1]
    monkeypatch.setattr(router, "route", lambda *args, **kwargs: _route_for(other))

    report = tmp_path / "private" / "dharma-report.json"
    code = cli_main(
        ["soul-tree", "dharma-audit", "--json", "--limit", "20", "--report", str(report)]
    )
    assert code == 0
    stdout = capsys.readouterr().out
    payload = json.loads(stdout)

    assert payload["read_only"] is True
    assert payload["total_scanned"] == 1
    assert payload["counts"]["manual_conflict"] == 1
    assert payload["fingerprint"]["tree_hash"] == current["tree_hash"]
    assert "tasks" not in payload
    assert secret_title not in stdout
    assert secret_description not in stdout
    assert str(report) == payload["report_path"]

    detailed = json.loads(report.read_text(encoding="utf-8"))
    assert detailed["tasks"][0]["title"] == secret_title
    assert detailed["tasks"][0]["description"] == secret_description
    assert report.stat().st_mode & 0o777 == 0o600


def test_aggregate_path_outside_worktree_is_explicit(tmp_path, monkeypatch):
    monkeypatch.setenv("ATMA_DHARMA_REPORT_DIR", str(tmp_path / "state"))
    result = {"total_scanned": 0, "counts": {}, "tasks": [{"title": "private"}]}
    path = dharma_audit.write_report(result)
    assert path == tmp_path / "state" / "latest.json"
    assert json.loads(path.read_text(encoding="utf-8"))["tasks"][0]["title"] == "private"
    safe = dharma_audit.aggregate(result, path)
    assert "tasks" not in safe
    assert safe["report_path"] == str(path)
