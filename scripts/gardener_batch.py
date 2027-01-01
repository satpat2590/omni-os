"""Check and add a batch of Gardener's nodes. The Pi tools in ``gardener.ts`` call this.

Gardener proposes nodes; it never writes their test cases. ``draft`` checks the nodes alone, the Pi
tool asks a separate model for task titles (it sees what a node is, not its examples), and ``add``
checks nodes and cases together. Files change only when the whole batch passes. The draft and its
cases are kept in the worktree's Git directory, so a retry sends only the nodes that changed and is
measured on the same cases. Holdout titles are never printed.

Each command reads JSON on stdin and prints JSON.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

HOME = Path(__file__).resolve().parents[1]
TREE = Path("atma/soul_tree/omni_soul_tree.yaml")
BENCH = Path("atma/api/utils/classifiers/benchmark_real.json")
CASES_PER_NODE = 4       # two dev_cal, two holdout
COVERED = 0.6            # share of a node's examples another node already answers for
CHORES = 0.3             # share of a node's examples Atma files as errands
COPY = 0.6               # share of the shorter title's words that makes two titles the same task
SHOWN = 12
FILLER = frozenset("a an and at before by do find for from get go have how in into is it its learn make my of on or "
                   "out over plan practice practise set start that the this to up with work your".split())


def _words(text):
    """The words that say what a title is about, singular."""
    words = re.findall(r"[a-z0-9]+", text.casefold().replace("'s", ""))
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words if w not in FILLER}


def same_task(a, b):
    """True for a reworded copy. Two titles may share one word: a topic has few names for itself."""
    a, b = _words(a), _words(b)
    shared = len(a & b)
    return a == b or (shared > 1 and shared >= COPY * min(len(a), len(b)))


def _same_branch(a, b):
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def node_id(raw):
    from atma.soul_tree.schema import slugify

    return f"{raw.get('parent') or raw.get('category')}/{slugify(raw.get('name') or '')}"


def state_path():
    out = subprocess.run(["git", "rev-parse", "--absolute-git-dir"], text=True, capture_output=True, check=True)
    return Path(out.stdout.strip()) / "gardener-batch.json"


def load_state():
    path = state_path()
    return json.loads(path.read_text()) if path.is_file() else {"nodes": {}, "cases": {}}


def save_state(state):
    state_path().write_text(json.dumps(state, ensure_ascii=False))


def nlp_dir():
    raw = os.environ.get("ATMA_CLASSIFIER_NLP_DIR") or os.environ.get("ATMA_NLP_DIR")
    if not raw or not (Path(raw) / "encoder.onnx").is_file():
        raise ValueError("Set ATMA_NLP_DIR to the local encoder. Without it, duplicates and routing cannot be checked.")
    return Path(raw)


def route(titles):
    """Where each title goes today, the way Atma would file it."""
    from utils import router
    from utils.classifiers.base import SoulTreeView

    parents = {n.parent for n in SoulTreeView.load_default(TREE).nodes}
    rows = []
    for title in titles:
        found = router.route(title)
        paths = list(found.paths) if found else []
        row = {"title": title}
        if found and found.kind == "errand":
            row["result"] = "errand"
        elif found and found.confident:
            row["result"] = "stops_at_parent" if paths[0]["node_id"] in parents else "lands"
            row["node"] = paths[0]["node_id"]
            if len(paths) > 1:
                row["also"] = paths[1]["node_id"]
        else:
            row["result"] = "unsure" if paths else "nowhere"
            near = [p["node_id"] for p in (*paths, *(found.suggested_secondary if found else []))]
            if near:
                row["near"] = near[:3]
        rows.append(row)
    return rows


def wrong_topics(nodes, routes):
    """Nodes that are chores, or whose own examples another branch already answers for."""
    problems = []
    for nid, raw in nodes.items():
        examples = [e for e in raw.get("examples") or [] if isinstance(e, str)]
        chores = [e for e in examples if routes[e]["result"] == "errand"]
        if chores and len(chores) >= CHORES * len(examples):
            problems.append({"code": "chore", "node_id": nid, "message": (
                f"Atma files {len(chores)} of {len(examples)} examples of {nid} as errands ({chores[0]!r}). "
                "Chores earn no points and get no node. Drop it.")})
        hits = Counter(routes[e]["node"] for e in examples if "node" in routes[e])
        for other, count in hits.most_common(1):
            if count >= COVERED * len(examples) and not _same_branch(nid, other):
                problems.append({"code": "already_covered", "node_id": nid, "peer_id": other, "message": (
                    f"{count} of {len(examples)} examples of {nid} already go to {other}. If it is the same "
                    "activity, drop this node (and consider a second home on the existing one). If not, "
                    "narrow the node to what the other does not cover.")})
    return problems


def undo(nid):
    """Take back a node that was added but never committed, with its cases."""
    from atma.soul_tree.importer import write_batch
    from atma.soul_tree.schema import load_tree, remove_node

    committed = json.loads(subprocess.run(["git", "show", f"HEAD:{BENCH}"], text=True, capture_output=True,
                                          check=True).stdout)
    old, benchmark = {c["id"] for c in committed["cases"]}, json.loads(BENCH.read_text())
    mine = {c["id"] for c in benchmark["cases"] if _case_ids(nid).fullmatch(c["id"])}
    # Case ids leave out the root, so look for the node itself too: git grep finds it in the last commit.
    found = subprocess.run(["git", "grep", "-qE", rf"^ *- id: {re.escape(nid)}$", "HEAD", "--", str(TREE.parent)])
    if not mine or mine & old or found.returncode != 1:
        raise ValueError(f"{nid} is not in the draft and was not added since the last commit, so it stays.")
    tree = remove_node(load_tree(TREE), nid)
    benchmark["cases"] = [c for c in benchmark["cases"] if c["id"] not in mine]
    write_batch(tree, TREE, benchmark, BENCH)


def _case_ids(nid):
    return re.compile(rf"gardener-{re.escape('-'.join(nid.split('/')[1:]))}-\d+")


def draft(nodes, drop=()):
    from atma.soul_tree.importer import import_batch
    from atma.soul_tree.schema import load_tree

    state = load_state()
    for nid in drop:
        if state["nodes"].pop(nid, None) is None:
            undo(nid)
        state["cases"].pop(nid, None)
    for raw in nodes:
        raw = {k: v for k, v in raw.items() if v not in (None, [], "") and k != "id"}
        state["nodes"][node_id(raw)] = raw
    save_state(state)
    if not state["nodes"]:
        if not drop:
            raise ValueError("The draft is empty. Send at least one node.")
        return {"ok": True, "dropped": list(drop), "draft": [], "need_cases": []}

    problems = [
        {"code": "one_second_home", "node_id": nid, "message": f"{nid}: a node can have only one second home."}
        for nid, raw in state["nodes"].items() if len(raw.get("also_in") or []) > 1
    ]
    titles = [e for raw in state["nodes"].values() for e in raw.get("examples") or [] if isinstance(e, str)]
    problems += wrong_topics(state["nodes"], {r["title"]: r for r in route(titles)})
    _, _, report = import_batch(load_tree(TREE), {"nodes": list(state["nodes"].values()), "cases": []},
                                json.loads(BENCH.read_text()), nlp_dir=nlp_dir())
    problems += [p for p in report["problems"] if p["code"] != "too_few_cases"]
    return {
        "ok": not problems,
        "draft": sorted(state["nodes"]),
        "problems": problems,
        "need_cases": [] if problems else [_topic(nid, state["nodes"]) for nid in sorted(state["nodes"])
                                           if nid not in state["cases"]],
    }


def _topic(nid, nodes):
    """What the case writer may know: the node and its neighbours, never its examples."""
    from atma.soul_tree.schema import load_tree

    raw = nodes[nid]
    children = [r["name"] for r in nodes.values() if r.get("parent") == nid]
    near = [n.name + ": " + n.description for n in load_tree(TREE).nodes if n.parent == raw.get("parent")]
    near += [r["name"] + ": " + r["description"] for other, r in nodes.items()
             if other != nid and r.get("parent") == raw.get("parent")]
    return {"node": nid, "name": raw["name"], "description": raw["description"], "not_these": near[:20],
            "children": children}


def read_titles(text):
    """The writer's JSON list, whatever it wrapped it in."""
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end < start:
        raise ValueError("The case writer returned no list.")
    return json.loads(text[start:end + 1])


def make_cases(written, nodes, benchmark):
    """Pick usable titles per node, half for each split. Copies of examples and known titles are dropped."""
    taken = {" ".join(c["title"].casefold().split()) for c in benchmark["cases"]}
    used_ids = {c["id"] for c in benchmark["cases"]}
    cases, short = {}, []
    by_node = {row.get("node"): row for row in written if isinstance(row, dict)}
    for nid in nodes:
        usable = {"plain": [], "specific": []}
        for kind, found in usable.items():
            for title in by_node.get(nid, {}).get(kind) or []:
                title = " ".join(str(title).split())
                if not 3 <= len(title) <= 140 or title.casefold() in taken:
                    continue
                known = (*nodes[nid].get("examples", []), *usable["plain"], *usable["specific"])
                if not any(same_task(title, other) for other in known):
                    found.append(title)
        # Both splits get one of each kind, as far as there are enough.
        plain, specific = usable.values()
        spare = plain[2:] + specific[2:]
        kept = (plain[:2] + specific[:2] + spare)[:CASES_PER_NODE]
        if len(kept) < CASES_PER_NODE:
            short.append(nid)
            continue
        taken.update(title.casefold() for title in kept)
        slug = "-".join(nid.split("/")[1:])
        cases[nid] = []
        for index, title in enumerate(kept, 1):
            case_id = f"gardener-{slug}-{index}"
            if case_id in used_ids:
                raise ValueError(f"Case id {case_id} is already in the benchmark.")
            cases[nid].append({"id": case_id, "title": title, "node": nid,
                               "split": "dev_cal" if index % 2 else "holdout"})
    return cases, short


def _score(tree, cases):
    """Case id to ``(right, predicted node or None)`` on the router Atma ships."""
    import gardener_sync
    from atma.soul_tree.schema import save_tree
    from utils.classifiers.base import SoulTreeView
    from utils.classifiers.eval import evaluate

    with tempfile.TemporaryDirectory() as tmp:
        view = SoulTreeView.load_default(save_tree(tree, Path(tmp) / "tree.yaml"))
    report = evaluate(gardener_sync.production_model(nlp_dir()), tree=view, cases=cases)
    return {c["id"]: [bool(c["passed"]), c["predicted_node_id"] if c["method"] != "needs_context" else None]
            for c in report["cases"]}


def _baseline(tree, cases):
    """Scores of the tree as it is, kept until the tree or its development cases change."""
    cache = state_path().with_name("gardener-baseline.json")
    saved = json.loads(cache.read_text()) if cache.is_file() else {}
    if saved.get("key") == _baseline_key(tree, cases):
        return saved["scores"]
    return _keep_baseline(tree, cases, _score(tree, cases))


def _baseline_key(tree, cases):
    from atma.soul_tree.drift import compute_content_hash

    return hashlib.sha256((compute_content_hash(tree) + json.dumps(cases, sort_keys=True)).encode()).hexdigest()


def _keep_baseline(tree, cases, scores):
    state_path().with_name("gardener-baseline.json").write_text(
        json.dumps({"key": _baseline_key(tree, cases), "scores": scores}))
    return scores


def compare(before, after, cases, new_ids, batch_cases):
    """Problems and notes from scores before and after the batch. Only dev_cal is looked at."""
    title = {c["id"]: c["title"] for c in cases}
    problems, misses = [], []
    for nid, rows in batch_cases.items():
        dev = [c for c in rows if c["split"] == "dev_cal"]
        landed = [c for c in dev if after[c["id"]][0] or (after[c["id"]][1] or "").startswith(nid + "/")]
        if not landed:
            went = "; ".join(f"{c['title']!r} -> {after[c['id']][1] or 'unsure'}" for c in dev)
            problems.append({"code": "unreachable", "node_id": nid,
                             "message": f"No separate test task reaches {nid}: {went}"})
        misses += [{"title": c["title"], "wanted": nid, "went": after[c["id"]][1] or "unsure"}
                   for c in dev if c not in landed]
    lost = [cid for cid, (right, _) in before.items() if right and not after[cid][0]]
    for cid in lost:
        went = after[cid][1]
        if went in new_ids and not went.startswith((before[cid][1] or "?") + "/"):
            problems.append({"code": "takes_tasks", "node_id": went, "message": (
                f"{title[cid]!r} used to go to {before[cid][1]} and now goes to {went}. "
                "Make the new node's examples more specific.")})
    return problems, {
        "new_tasks_right": f"{sum(len(r) for r in _dev(batch_cases)) - len(misses)} of "
                           f"{sum(len(r) for r in _dev(batch_cases))}",
        "missed": misses[:SHOWN],
        "existing_right_before": sum(right for right, _ in before.values()),
        "existing_right_after": sum(after[cid][0] for cid in before),
        "existing_total": len(before),
    }


def _dev(batch_cases):
    return [[c for c in rows if c["split"] == "dev_cal"] for rows in batch_cases.values()]


def add(written_text=""):
    from atma.soul_tree.importer import import_batch, write_batch
    from atma.soul_tree.schema import load_tree

    state = load_state()
    nodes, benchmark, tree = state["nodes"], json.loads(BENCH.read_text()), load_tree(TREE)
    waiting = {nid: raw for nid, raw in nodes.items() if nid not in state["cases"]}
    if waiting:
        cases, short = make_cases(read_titles(written_text), waiting, benchmark)
        state["cases"].update(cases)
        save_state(state)
        if short:
            return {"ok": False, "problems": [{"code": "too_few_cases", "node_id": nid, "message": (
                f"The case writer did not give {CASES_PER_NODE} usable titles for {nid}. Call the tool again with "
                "no nodes to ask once more, or drop it.")} for nid in short]}

    batch_cases = {nid: state["cases"][nid] for nid in nodes}
    rows = [c for group in batch_cases.values() for c in group]
    new_tree, new_bench, report = import_batch(tree, {"nodes": list(nodes.values()), "cases": rows},
                                               benchmark, nlp_dir=nlp_dir())
    problems, notes = list(report["problems"]), {}
    if not problems:
        old_dev = [c for c in benchmark["cases"] if c["split"] == "dev_cal"]
        new_dev = [c for c in new_bench["cases"] if c["split"] == "dev_cal"]
        after = _score(new_tree, new_dev)
        problems, notes = compare(_baseline(tree, old_dev), after, new_dev, set(report["added"]), batch_cases)
    if problems:
        return {"ok": False, "problems": problems, **notes}
    write_batch(new_tree, TREE, new_bench, BENCH)
    _keep_baseline(new_tree, new_dev, after)
    state_path().unlink()
    return {"ok": True, "added": report["added"], "cases_added": report["cases_added"],
            "total_nodes": report["total_nodes"], **notes}


def main(command, request):
    if command == "route":
        return route([str(t) for t in request["titles"]])
    if command == "draft":
        return draft(request.get("nodes") or [], request.get("drop") or [])
    if command == "add":
        return add(request.get("written") or "")
    raise ValueError(f"Unknown command {command!r}")


if __name__ == "__main__":
    sys.path[:0] = [str(HOME / "atma/api"), str(HOME), str(HOME / "lib/src"), str(HOME / "scripts")]
    os.environ.pop("ATMA_SOUL_TREE_PACK", None)
    os.environ["ATMA_SOUL_TREE_PATH"] = str(TREE.resolve())
    if os.environ.get("ATMA_NLP_DIR"):
        os.environ.setdefault("ATMA_CLASSIFIER_NLP_DIR", os.environ["ATMA_NLP_DIR"])
    try:
        print(json.dumps(main(sys.argv[1], json.load(sys.stdin)), ensure_ascii=False))
    except (KeyError, TypeError, ValueError) as error:
        print(json.dumps({"ok": False, "problems": [{"code": "invalid_request", "message": str(error)}]}))
