"""Gardener's release transaction. The Pi tool supplies the independently reviewed Git tree."""
from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

TREE = Path("atma/soul_tree")
PACK = TREE / "soul-tree-pack.json"
SNAPS = TREE / "snapshots"
BENCH = Path("atma/api/utils/classifiers/benchmark_real.json")
HOME = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def run(*args, env=None):
    result = subprocess.run(args, env=env, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(f"{args[0]} {args[1]} failed: {(result.stdout + result.stderr)[-2400:]}")
    return result.stdout.strip()


def git(*args):
    return run("git", *args)


def fingerprint():
    # Hash the exact content Git would publish, including new files, modes and deletes.
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        head = git("rev-parse", "HEAD")
        run("git", "read-tree", head, env=env)
        run("git", "add", "-A", "--", ".", env=env)
        return head + ":" + run("git", "write-tree", env=env)


def tree(*args):
    return json.loads(run("atma/bin/atma", "soul-tree", *args, "--json"))


def next_version(version, tier):
    if not re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", version):
        raise ValueError("Expected a three-part pack version")
    major, minor, patch = map(int, version.split("."))
    return f"{major}.{minor + 1}.0" if tier else f"{major}.{minor}.{patch + 1}"


def split_cases(cases):
    parts = {"dev_cal": [], "holdout": []}
    titles, ids = set(), set()
    for row in cases:
        title = " ".join(row["title"].casefold().split())
        if not title or title in titles or not row["id"] or row["id"] in ids:
            raise ValueError("Empty or duplicate benchmark title or ID")
        titles.add(title)
        ids.add(row["id"])
        parts[row["split"]].append(row)
    if not all(parts.values()):
        raise ValueError("Both dev_cal and holdout are required")
    return parts["dev_cal"], parts["holdout"]


def preserve_cases(previous, current):
    """A batch may add cases. It may not change or remove one."""
    split_cases(current)
    by_id = {row["id"]: row for row in current}
    if any(by_id.get(row["id"]) != row for row in previous):
        raise ValueError("Existing cases changed or disappeared. Review benchmark migrations separately.")


def gate(report, count):
    answered = report["answered_cases"]
    wrong = report["wrong_answer_rate"]
    if (not count or report["total_cases"] != count or not 0 <= answered <= count
            or not math.isfinite(wrong) or not 0 <= wrong <= 0.07 or answered / count < 0.90):
        raise ValueError(f"Holdout gate failed: answered {answered}/{count}, wrong rate {wrong}")
    return {"cases": count, "answered": answered, "wrong_answer_rate": wrong,
            "coverage": round(answered / count, 5), "exact_path_accuracy": report["exact_path_accuracy"]}


def encoder_scorer(directory, node_ids):
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(directory / "tokenizer/tokenizer.json"))
    tokenizer.enable_truncation(max_length=128)
    session = ort.InferenceSession(str(directory / "model.onnx"), providers=["CPUExecutionProvider"])

    def score(text, candidates):
        encoded = tokenizer.encode(text)
        logits = session.run(["logits"], {"input_ids": np.array([encoded.ids], dtype=np.int64),
                                          "attention_mask": np.array([encoded.attention_mask], dtype=np.int64)})[0]
        if logits.shape != (1, len(node_ids)) or not np.isfinite(logits).all():
            raise ValueError("Invalid encoder logits")
        return dict(zip(node_ids, 1 / (1 + np.exp(-np.clip(logits[0], -60, 60)))))

    return score


def production_model(nlp):
    """The backend Atma routes with by default, so a tier 0 gate measures what people will get."""
    from utils import router
    from utils.classifiers.base import get_classifier

    return get_classifier(router.DEFAULT_BACKEND, nlp_dir=nlp)


def candidate(tier, directory, nlp):
    from utils.classifiers.base import SoulTreeView
    from utils.classifiers.eval import (evaluate, evaluate_trained_split, check_expansion_regression_gate,
                                        load_latest_trained_snapshot, trained_node_ids_from_snapshot)
    from utils.classifiers.flat_discriminative import ModernDiscriminativeClassifier
    from utils.classifiers.runtime import compute_tree_hash

    view = SoulTreeView.load_default(TREE / "omni_soul_tree.yaml")
    dev, holdout = split_cases(json.loads(BENCH.read_text())["cases"])
    manifest = directory / "manifest.json"
    if tier == 0:
        model = production_model(nlp)
        metadata = {"backend_type": "reembed_only", "tree_hash": compute_tree_hash(view)}
    else:
        backend = {1: "prototype_head", 2: "pytorch_encoder"}[tier]
        dataset = directory / "dev.json"
        dataset.write_text(json.dumps({"cases": dev}))
        options = (["--nlp-dir", str(nlp)] if tier == 1 else
                   ["--epochs", "8", "--lr", "0.00003", "--batch-size", "32", "--export-onnx"])
        if tier == 2 and os.environ.get("GARDENER_ENCODER_MODEL"):
            options.extend(["--model-id", os.environ["GARDENER_ENCODER_MODEL"]])
        run("scripts/atma-train", "--backend", backend, "--dataset", dataset, "--split", "dev_cal",
            "--tree", TREE / "omni_soul_tree.yaml", "--output-dir", directory, *options)
        dataset.unlink()
        metadata = json.loads(manifest.read_text())
        if metadata["tree_hash"] != compute_tree_hash(view) or metadata["backend_type"] != backend:
            raise ValueError("Candidate manifest does not match tree or backend")
        if tier == 1:
            if not metadata["calibration_params"]["enabled"]:
                raise ValueError("Prototype calibration missing")
            model = ModernDiscriminativeClassifier(mode="prototype_head", artifact_dir=directory, nlp_dir=nlp)
        else:
            ids = metadata["node_ids"]
            if ids != [node.id for node in view.nodes]:
                raise ValueError("Candidate label order differs from the tree")
            # The candidate is gated on its own scores (0.50 to answer, two tags at 85% of the first).
            model = ModernDiscriminativeClassifier(scorer_fn=encoder_scorer(directory, ids))
    metrics = gate(evaluate(model, tree=view, cases=holdout), len(holdout))
    baseline = load_latest_trained_snapshot(SNAPS)
    regression = evaluate_trained_split(model, cases=dev + holdout, tree=view,
                                        trained_node_ids=trained_node_ids_from_snapshot(baseline))
    failures = check_expansion_regression_gate(regression)
    if failures:
        raise ValueError("; ".join(failures))
    metrics["trained_coverage"] = regression["trained_coverage"]
    metrics["trained_wrong"] = regression["regression_wrong_answer_rate"]
    if Path(str(metadata.get("model_id", ""))).is_absolute():
        metadata["model_id"] = "local-encoder"
    metadata.setdefault("metrics", {})["holdout"] = metrics
    manifest.write_text(json.dumps(metadata, indent=2) + "\n")
    return metrics


def trained_baseline():
    from utils.classifiers.eval import load_latest_trained_snapshot
    return load_latest_trained_snapshot(SNAPS)["tag"]


def _load_cohort_cases():
    import dharma_cohort

    cohort_path = (os.environ.get("OMNI_DHARMA_COHORT") or "").strip()
    if cohort_path:
        return dharma_cohort.load_cases(cohort_path)
    return []


def parse_probe_prediction(report):
    """Read the predicted path from probe JSON ``backends[primary_backend]``."""
    if not isinstance(report, dict):
        return {}
    primary = report.get("primary_backend")
    backends = report.get("backends") if isinstance(report.get("backends"), dict) else {}
    backend = backends.get(primary) if primary else None
    if not isinstance(backend, dict):
        for item in backends.values():
            if isinstance(item, dict) and (item.get("path") or item.get("category") or item.get("node_id")):
                backend = item
                break
    if not isinstance(backend, dict):
        return {}
    path = list(backend.get("path") or [])
    category = backend.get("category")
    if not path and not category and not backend.get("node_id"):
        return {}
    return {
        "category": category,
        "path": path,
        "node_id": backend.get("node_id"),
        "confidence": backend.get("confidence"),
    }


def _candidate_manifest(directory):
    manifest = Path(directory) / "manifest.json"
    if not manifest.is_file():
        return {}
    try:
        data = json.loads(manifest.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _load_candidate_model(directory):
    """Load the trained candidate in ``directory``. Returns None when it cannot be loaded."""
    directory = Path(directory)
    metadata = _candidate_manifest(directory)
    backend = str(metadata.get("backend_type") or "")
    nlp = Path(os.environ.get("ATMA_NLP_DIR") or os.environ.get("ATMA_TEST_NLP_DIR")
               or directory)
    try:
        if backend == "prototype_head":
            from utils.classifiers.flat_discriminative import ModernDiscriminativeClassifier
            return ModernDiscriminativeClassifier(mode="prototype_head", artifact_dir=directory, nlp_dir=nlp)
        if backend == "pytorch_encoder":
            from utils.classifiers.flat_discriminative import ModernDiscriminativeClassifier
            ids = metadata.get("node_ids") or []
            return ModernDiscriminativeClassifier(scorer_fn=encoder_scorer(directory, ids))
        if backend in {"", "reembed_only"}:
            return production_model(nlp if nlp.is_dir() else directory)
    except Exception:
        return None
    return None


def _predict_with_candidate(directory):
    directory = Path(directory)
    tree_file = str(TREE / "omni_soul_tree.yaml")
    model = _load_candidate_model(directory)
    view = None
    if model is not None:
        from utils.classifiers.base import SoulTreeView
        view = SoulTreeView.load_default(TREE / "omni_soul_tree.yaml")

    def predict(case):
        title = str(case.get("title") or "")
        description = str(case.get("description") or "")
        if model is not None:
            result = model.classify(title=title, description=description, tree=view)
            return {
                "category": getattr(result, "category", None),
                "path": list(getattr(result, "path", None) or []),
                "node_id": getattr(result, "node_id", None),
                "confidence": getattr(result, "confidence", None),
            }
        args = ["probe", title, "--file", tree_file, "--nlp-dir", str(directory)]
        if description:
            args.extend(["--description", description])
        backend = str(_candidate_manifest(directory).get("backend_type") or "")
        if backend in {"prototype_head", "pytorch_encoder", "flat_fusion", "local"}:
            args.extend(["--backends", backend])
        return parse_probe_prediction(tree(*args))
    return predict


def release_gates(tier, directory, paths):
    import dharma_cohort
    import odin_artifacts
    import review_triage

    triage = review_triage.triage(paths)
    cases = _load_cohort_cases()
    if cases:
        report = dharma_cohort.replay(cases, _predict_with_candidate(directory))
        cohort = dharma_cohort.gate(report)
    else:
        cohort = {"cases": 0, "regressions": 0, "passed": True}
    artifact = None
    if tier:
        artifact = odin_artifacts.publish(directory)
        odin_artifacts.stamp_manifest(directory / "manifest.json", artifact)
        odin_artifacts.assert_retrievable(artifact)
    return {"triage": triage, "cohort": cohort, "artifact": artifact}


def verify_trained_snapshot(snapshot):
    import odin_artifacts

    return odin_artifacts.verify_snapshot(snapshot)


def _resolve_dev_root() -> Path:
    explicit = os.environ.get("OMNI_DEV_ROOT")
    if explicit:
        root = Path(explicit).expanduser().resolve()
    else:
        candidate = Path(__file__).resolve().parent.parent
        try:
            common = subprocess.run(
                ["git", "-C", str(candidate), "rev-parse", "--git-common-dir"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
        except (OSError, subprocess.CalledProcessError) as exc:
            raise ValueError(
                "Could not derive a base checkout for omni-board; set OMNI_DEV_ROOT to a base checkout."
            ) from exc
        common_path = Path(common)
        if not common_path.is_absolute():
            common_path = (candidate / common_path).resolve()
        else:
            common_path = common_path.resolve()
        root = common_path.parent if common_path.name == ".git" else candidate
    if not ((root / ".git").exists()):
        raise ValueError(f"Base checkout not found at {root}; set OMNI_DEV_ROOT to a base checkout.")
    try:
        branch = subprocess.run(
            ["git", "-C", str(root), "branch", "--show-current"],
            check=False,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except OSError:
        branch = ""
    if branch.startswith("instance/"):
        raise ValueError(
            f"Refusing to use instance checkout {root} (branch {branch}); set OMNI_DEV_ROOT to a base checkout."
        )
    omni_root = os.environ.get("OMNI_ROOT")
    if omni_root and Path(omni_root).expanduser().resolve() == root:
        raise ValueError(
            f"Refusing to use live instance checkout OMNI_ROOT={root}; set OMNI_DEV_ROOT to a base checkout."
        )
    return root


def board_path():
    root = _resolve_dev_root()
    board = root / "core/bin/omni-board"
    if not board.exists():
        raise ValueError(f"Board CLI not found at {board}; set OMNI_DEV_ROOT to a base checkout.")
    return board


def publish(card, branch, title, body):
    run("python3", "scripts/check_trailers.py", "origin/main..HEAD")
    git("push", "origin", f"HEAD:refs/heads/{branch}")
    existing = json.loads(run("gh", "pr", "list", "--head", branch, "--base", "main",
                              "--state", "open", "--json", "url"))
    if existing:
        url = existing[0]["url"]
        run("gh", "pr", "edit", url, "--title", title, "--body", body)
    else:
        url = run("gh", "pr", "create", "--base", "main", "--head", branch,
                  "--title", title, "--body", body)
    print(url, flush=True)
    board = board_path()
    run(board, "link", card, "--branch", branch, "--pr", url)
    run(board, "move", card, "review", "--note", "Gardener gates passed. Awaiting human merge. " + url)


def release(card, reviewed):
    if not re.fullmatch("[1-9][0-9]*", card):
        raise ValueError("Expected numeric Omni card ID")
    branch = f"agent/pi/omni-{card}-gardener"
    if (git("branch", "--show-current") != os.environ["OMNI_GARDENER_BRANCH"]
            or not Path(".git").is_file() or not os.environ["OMNI_GARDENER_BRANCH"].startswith("agent/pi/")):
        raise ValueError("Use a dedicated Pi worktree")
    if git("diff", "--cached", "--name-only") or fingerprint() != reviewed:
        raise ValueError("Staged or changed inputs. Review the current unstaged batch again.")
    assignment = json.loads(run(board_path(), "show", card, "--json"))
    if (assignment["assignee"] != "pi" or assignment["scope"] != "base"
            or assignment["status"] not in ("in_progress", "review")):
        raise ValueError("Use an active base card claimed by Pi")
    git("fetch", "origin", "main")
    run("gh", "auth", "status")
    head, approved = reviewed.split(":")
    receipt = Path(git("rev-parse", "--absolute-git-dir")) / "gardener-release"
    if head != git("rev-parse", "origin/main"):
        # An interrupted push or PR creation can resume without training or bumping twice.
        if (receipt.is_file() and receipt.read_text() == head and git("rev-parse", "HEAD^{tree}") == approved
                and git("log", "-1", "--format=%(trailers:key=Gardener-Release,valueonly)") == card):
            return publish(card, branch, git("log", "-1", "--format=%s"), git("log", "-1", "--format=%b"))
        raise ValueError("Start from current origin/main. Reconcile previous releases before syncing.")
    paths = git("diff", "--name-only", "--no-renames", "-z", head, approved).split("\0")
    paths = [p for p in paths if p]
    if paths:
        run(sys.executable, HOME / "scripts/domain_ops.py", "fence", "--domain", "gardener",
            "--repo", HOME, *paths)
    for p in paths:
        if p == str(PACK) or SNAPS in Path(p).parents or Path(p).is_symlink():
            raise ValueError(f"Reserved release path or symlink: {p}")
    if str(BENCH) in paths:
        preserve_cases(json.loads(git("show", f"HEAD:{BENCH}"))["cases"],
                       json.loads(BENCH.read_text())["cases"])
    baseline = trained_baseline()
    drift = tree("drift", "--against", baseline)
    audit = tree("audit", "--strict", "--semantic")
    semantic = audit["diagnostics"]["semantic_audit"]
    if not (audit["strict_passed"] and semantic["enabled"] and semantic["available"]
            and semantic["nodes_embedded"] == tree("validate")["node_count"]):
        raise ValueError("Incomplete semantic audit")
    if not tree("expand-check", "--against", baseline)["passed"]:
        raise ValueError("Expansion check failed against trained baseline")
    tier = drift["tier"]
    if tier not in (0, 1, 2):
        raise ValueError("Unsupported drift tier")
    if not paths and not tier:
        raise ValueError("No pending changes or retraining required")
    pack = json.loads(PACK.read_text())
    version = next_version(pack["version"], tier)
    tag = "pack-" + version
    snapshot = SNAPS / (tag + ".json")
    if snapshot.exists():
        raise ValueError("Snapshot already exists")
    nlp = Path(os.environ.get("ATMA_NLP_DIR") or os.environ.get("ATMA_TEST_NLP_DIR")
               or Path.home() / ".cache/atma-bakeoff-nlp")
    os.environ["ATMA_TEST_NLP_DIR"] = str(nlp)
    # The coverage test evaluates the incumbent. candidate() applies its gate to the new model.
    run(sys.executable, "-m", "pytest", "-q", "-k", "not test_live_backend_real_benchmark_coverage",
        "atma/api/tests/test_classifier_gates.py", "atma/api/tests/test_classifier_runtime_training.py",
        "atma/api/tests/test_classifier_eval.py", "atma/api/tests/test_odin_flat_fusion.py",
        "atma/api/tests/test_soul_tree_import.py",
        "atma/api/tests/test_exams.py", "atma/api/tests/test_dokim_groups.py",
        *[p for p in paths if p.startswith("atma/api/tests/") and Path(p).is_file()])
    store = Path(git("rev-parse", "--absolute-git-dir")) / "gardener-candidates"
    store.mkdir(exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix=tag + "-", dir=store))
    metrics = candidate(tier, directory, nlp)
    gates = release_gates(tier, directory, paths)
    if git("rev-parse", "HEAD") != head:
        raise ValueError("Branch changed during training")
    if fingerprint() != reviewed or git("diff", "--cached", "--name-only"):
        raise ValueError("Inputs changed during training. Audit again.")
    latest = SNAPS / "latest.json"
    original = {p: p.read_bytes() for p in (PACK, latest)}
    pack["version"] = version
    title = f"Soul Tree {version} and Odin {drift['action']} (OMNI-{card})"
    body = (f"Pack {version}, trained baseline {baseline}.\n\n"
            f"Independent review, strict semantic audit, expansion and regression checks passed.\n"
            f"Tier {tier} against {baseline}. {', '.join(drift['reasons'])}\n\n"
            f"Holdout: {metrics['answered']}/{metrics['cases']} answered, "
            f"{metrics['wrong_answer_rate']:.2%} wrong, {metrics['exact_path_accuracy']:.2%} exact.\n"
            f"Reviewed tree: {approved}. Candidate published to the artifact store. No production deployment.\n\n"
            f"Trained coverage {metrics['trained_coverage']:.2%}, wrong {metrics['trained_wrong']:.2%}.\n"
            f"Second-opinion triage: {gates['triage']['outcome']}. "
            f"Dharma cohort: {gates['cohort']['cases']} cases, {gates['cohort']['regressions']} regressions.\n\n"
            + git("diff", "--stat", head, approved)
            + f"\n\nGardener-Release: {card}\nCard: OMNI-{card}\nAgent: pi")
    try:
        PACK.write_text(json.dumps(pack, indent=2) + "\n")
        mark = ["--mark-trained", "--manifest", directory / "manifest.json"] if tier else []
        tree("snapshot", "--tag", tag, *mark)
        if tier:
            verify_trained_snapshot(snapshot)
        tree("validate")
        run("python3", "scripts/hygiene.py")
        git("add", "--", *paths, PACK, latest, snapshot)
        if git("diff", "--cached", "--name-only", approved, "--", ".", f":(exclude){PACK}",
               f":(exclude){latest}", f":(exclude){snapshot}") or git("diff", "--name-only"):
            raise ValueError("Staged files differ from reviewed inputs")
        git("commit", "-m", title, "-m", body)
        receipt.write_text(git("rev-parse", "HEAD"))
    except BaseException:
        if git("rev-parse", "HEAD") == head:
            git("reset", "-q", "HEAD", "--", *paths, PACK, latest, snapshot)
            for p, data in original.items():
                p.write_bytes(data)
            snapshot.unlink(missing_ok=True)
        raise
    print(f"Candidate {directory} passed {metrics}", flush=True)
    publish(card, branch, title, body)
    if snapshot.exists() and tier:
        verify_trained_snapshot(snapshot)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--card")
    parser.add_argument("--reviewed")
    args = parser.parse_args()
    if not args.card:
        print(fingerprint())
    else:
        sys.path[:0] = [str(Path.cwd() / "atma/api"), str(Path.cwd()), str(Path.cwd() / "lib/src")]
        os.environ["PYTHONPATH"] = os.pathsep.join(sys.path[:3])
        os.environ["ATMA_PYTHON"] = sys.executable
        os.environ.pop("ATMA_SOUL_TREE_PACK", None)
        os.environ.pop("ATMA_SOUL_TREE_PATH", None)
        with open(Path(git("rev-parse", "--absolute-git-dir")) / "gardener.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            release(args.card, args.reviewed)
