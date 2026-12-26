"""Read-only Soul Tree governance for Dokim mastery (OMNI-176).

Loads ``progress_mode``, modalities, prerequisites and curriculum refs from the tree YAML.
This module never writes Soul Tree files.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

import yaml

TREE_PATH = Path(__file__).resolve().parents[2] / "soul_tree" / "omni_soul_tree.yaml"
TREE_ENV = "ATMA_SOUL_TREE_PATH"
SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

ACCUMULATING = "accumulating"
MASTERY = "mastery"
DUAL = "dual"


def tree_path() -> Path:
    override = os.environ.get(TREE_ENV, "").strip()
    return Path(override).expanduser() if override else TREE_PATH


def _nodes_from(data: Any) -> Dict[str, Dict[str, Any]]:
    found: Dict[str, Dict[str, Any]] = {}
    if not isinstance(data, Mapping):
        return found
    for raw in data.get("nodes") or []:
        if isinstance(raw, Mapping) and raw.get("id"):
            found[str(raw["id"])] = dict(raw)
    return found


@lru_cache(maxsize=4)
def _load(path: str, mtime_ns: int) -> Dict[str, Dict[str, Any]]:
    del mtime_ns
    index = Path(path)
    data = yaml.load(index.read_text(encoding="utf-8"), Loader=SAFE_LOADER) or {}
    nodes = _nodes_from(data)
    shards = data.get("shards") if isinstance(data, Mapping) else None
    if isinstance(shards, list):
        for rel in shards:
            if not isinstance(rel, str) or not rel.strip():
                continue
            shard = (index.parent / rel.strip()).resolve()
            if index.parent.resolve() not in shard.parents and shard != index.parent.resolve():
                continue
            if shard.is_file():
                nodes.update(_nodes_from(yaml.load(shard.read_text(encoding="utf-8"), Loader=SAFE_LOADER) or {}))
    return nodes


def nodes() -> Dict[str, Dict[str, Any]]:
    path = tree_path()
    stamp = path.stat().st_mtime_ns if path.is_file() else 0
    if path.is_file():
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=SAFE_LOADER) or {}
        shards = data.get("shards") if isinstance(data, Mapping) else None
        if isinstance(shards, list):
            for rel in shards:
                shard = path.parent / str(rel)
                if shard.is_file():
                    stamp = max(stamp, shard.stat().st_mtime_ns)
    return _load(str(path), stamp)


def node(node_id: str) -> Optional[Dict[str, Any]]:
    return nodes().get(node_id)


def governance_of(node_id: str) -> Dict[str, Any]:
    raw = node(node_id) or {}
    gov = raw.get("governance")
    return dict(gov) if isinstance(gov, Mapping) else {}


def progress_mode(node_id: str) -> str:
    """Nodes without governance accumulate practice. Mastery and dual keep a bounded score."""
    mode = governance_of(node_id).get("progress_mode")
    return mode if mode in (ACCUMULATING, MASTERY, DUAL) else ACCUMULATING


def is_mastery_node(node_id: str) -> bool:
    return progress_mode(node_id) in (MASTERY, DUAL)


def is_accumulating_node(node_id: str) -> bool:
    return progress_mode(node_id) in (ACCUMULATING, DUAL)


def modalities(node_id: str) -> List[str]:
    raw = governance_of(node_id).get("modalities") or []
    return [str(m) for m in raw] if isinstance(raw, list) else []


def mastery_requires_assessment(node_id: str) -> bool:
    dokim = governance_of(node_id).get("dokim") or {}
    if isinstance(dokim, Mapping) and "mastery_requires_assessment" in dokim:
        return bool(dokim["mastery_requires_assessment"])
    return is_mastery_node(node_id)


def evidence_modes(node_id: str) -> List[str]:
    dokim = governance_of(node_id).get("dokim") or {}
    raw = dokim.get("evidence_modes") if isinstance(dokim, Mapping) else None
    return [str(m) for m in raw] if isinstance(raw, list) else []


def participation_signals(node_id: str) -> List[str]:
    dokim = governance_of(node_id).get("dokim") or {}
    raw = dokim.get("participation_signals") if isinstance(dokim, Mapping) else None
    return [str(s) for s in raw] if isinstance(raw, list) else []


def prerequisites(node_id: str) -> List[Dict[str, str]]:
    raw = governance_of(node_id).get("prerequisites") or []
    out = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, Mapping) and item.get("node"):
                out.append({"node": str(item["node"]), "kind": str(item.get("kind") or "recommended")})
    return out


def curriculum_refs(node_id: str) -> List[str]:
    raw = governance_of(node_id).get("curriculum_refs") or []
    return [str(r) for r in raw] if isinstance(raw, list) else []


def children_of(node_id: str) -> List[str]:
    return sorted(nid for nid, raw in nodes().items() if raw.get("parent") == node_id)


def descendants(node_id: str) -> List[str]:
    found: List[str] = []
    stack = children_of(node_id)
    while stack:
        current = stack.pop()
        found.append(current)
        stack.extend(children_of(current))
    return sorted(found)


def subtree_ids(root_id: str) -> List[str]:
    ids = [root_id] if root_id in nodes() else []
    ids.extend(descendants(root_id))
    return ids


def detect_prerequisite_cycle(edges: Mapping[str, Iterable[str]]) -> Optional[List[str]]:
    state: Dict[str, int] = {}
    stack: List[str] = []

    def dfs(nid: str) -> Optional[List[str]]:
        state[nid] = 1
        stack.append(nid)
        for dep in edges.get(nid, ()):
            dep_state = state.get(dep, 0)
            if dep_state == 1:
                return stack[stack.index(dep):] + [dep]
            if dep_state == 0:
                cycle = dfs(dep)
                if cycle:
                    return cycle
        stack.pop()
        state[nid] = 2
        return None

    for nid in sorted(edges):
        if state.get(nid, 0) == 0:
            cycle = dfs(nid)
            if cycle:
                return cycle
    return None


def prerequisite_edges(root_id: Optional[str] = None) -> Dict[str, Tuple[str, ...]]:
    ids = subtree_ids(root_id) if root_id else list(nodes())
    edges: Dict[str, Tuple[str, ...]] = {}
    for nid in ids:
        targets = tuple(p["node"] for p in prerequisites(nid))
        if targets:
            edges[nid] = targets
    return edges
