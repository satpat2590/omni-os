"""Dokim groups: the proof a cluster of Soul Tree nodes shares (OMNI-317).

``dokim_groups.yaml`` ships beside the Soul Tree, or in a Soul Tree Pack as ``dokim_file``.
``dokim_rules.resolve_task_rule`` asks here last, after the task's own rule and the owner's subtree
rules. A group confirms check-ins; it never creates one.

``ATMA_DOKIM_GROUPS`` names another file, or turns groups off when set to an empty string.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from . import dokim_rules, taxonomy

GROUPS_FILENAME = "dokim_groups.yaml"
GROUPS_ENV = "ATMA_DOKIM_GROUPS"
PACK_KEY = "dokim_file"
SUPPORTED_VERSIONS = (1,)
PROOFS = ("workout", "study", "self_report")


@dataclass(frozen=True)
class Group:
    id: str
    name: str
    proof: str
    nodes: Tuple[str, ...]
    rule: Optional[Mapping[str, Any]] = None
    note: str = ""

    @property
    def signals(self) -> List[str]:
        return sorted({c["signal"] for c in (self.rule or {}).get("clauses", ())})


@dataclass(frozen=True)
class Groups:
    revision: int = 0
    groups: Tuple[Group, ...] = ()

    def for_node(self, slug: str) -> Optional[Group]:
        """The group that claims ``slug`` or its nearest ancestor."""
        by_node = {node: group for group in self.groups for node in group.nodes}
        parts = slug.split("/")
        for depth in range(len(parts), 0, -1):
            found = by_node.get("/".join(parts[:depth]))
            if found is not None:
                return found
        return None

    def for_ancestry(self, ancestry: Sequence[str]) -> Optional[Tuple[str, Group]]:
        """``(node, group)`` for the task's most specific node whose group has a rule.

        Only the nodes the task is tagged with are looked up, not their ancestors: a node whose own
        group has no rule must not borrow a broader group's.
        """
        for slug in ancestry:
            if any(other.startswith(slug + "/") for other in ancestry):
                continue
            group = self.for_node(slug)
            if group is not None and group.rule is not None:
                return slug, group
        return None


def parse(doc: Any) -> Tuple[Groups, List[str]]:
    """The valid groups in a document, and what is wrong with the rest."""
    if not isinstance(doc, Mapping):
        return Groups(), ["the file must be a mapping"]
    errors: List[str] = []
    if doc.get("version") not in SUPPORTED_VERSIONS:
        return Groups(), [f"version must be one of {SUPPORTED_VERSIONS}, got {doc.get('version')!r}"]
    revision = doc.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        errors.append("revision must be a positive integer")
        revision = 0
    raw_groups = doc.get("groups")
    if not isinstance(raw_groups, list):
        return Groups(), [*errors, "groups must be a list"]

    groups: List[Group] = []
    ids: set = set()
    claimed: Dict[str, str] = {}
    for index, raw in enumerate(raw_groups):
        where = f"groups[{index}]"
        if not isinstance(raw, Mapping):
            errors.append(f"{where} must be a mapping")
            continue
        gid = raw.get("id")
        if not isinstance(gid, str) or not gid.strip() or gid in ids:
            errors.append(f"{where}: id must be a unique, non-empty string, got {gid!r}")
            continue
        ids.add(gid)
        where = f"group {gid}"
        problems: List[str] = []
        unknown = sorted(str(k) for k in set(raw) - {"id", "name", "proof", "nodes", "rule", "note"})
        if unknown:
            problems.append(f"{where}: unknown key(s) {', '.join(unknown)}")
        if raw.get("proof") not in PROOFS:
            problems.append(f"{where}: proof must be one of {PROOFS}, got {raw.get('proof')!r}")
        nodes = raw.get("nodes")
        if not isinstance(nodes, list) or not nodes or not all(isinstance(n, str) and n for n in nodes):
            problems.append(f"{where}: nodes must be a non-empty list of node ids")
            nodes = []
        for node in nodes:
            if node in claimed:
                problems.append(f"{where}: {node} already belongs to group {claimed[node]}")
            claimed.setdefault(node, gid)
        rule = raw.get("rule")
        if rule is not None:
            try:
                rule = dokim_rules.validate_verification_rule(rule)
            except ValueError as exc:
                problems.append(f"{where}: {exc}")
            else:
                if rule["auto_complete"]:
                    problems.append(f"{where}: auto_complete is not allowed; a group only confirms check-ins")
        if problems:
            errors += problems
            continue
        groups.append(Group(id=gid, name=str(raw.get("name") or gid), proof=raw["proof"],
                            nodes=tuple(nodes), rule=rule, note=str(raw.get("note") or "").strip()))
    return Groups(revision=revision, groups=tuple(groups)), errors


def validate(doc: Any, node_ids: Iterable[str]) -> List[str]:
    """Every problem in a document, including nodes the tree doesn't have."""
    groups, errors = parse(doc)
    known = set(node_ids)
    return errors + [f"group {group.id}: the tree has no node {node}"
                     for group in groups.groups for node in group.nodes if node not in known]


def groups_path(tree_path: "str | Path | None" = None) -> Optional[Path]:
    """The groups file for a Soul Tree (YAML file or pack dir), or the active one; None when off."""
    return taxonomy.companion_path(GROUPS_FILENAME, PACK_KEY, GROUPS_ENV, tree_path)


_lock = threading.Lock()
_cached: Tuple[Any, Groups] = (None, Groups())


def load() -> Groups:
    """The active groups; empty when off or unreadable, because this must never block a check-in."""
    global _cached
    path = groups_path()
    if path is None:
        return Groups()
    try:
        key = (str(path), path.stat().st_mtime_ns)
        with _lock:
            if _cached[0] == key:
                return _cached[1]
        groups, errors = parse(taxonomy.load_document(path))
    except Exception as exc:  # noqa: BLE001
        print(f"[WARN] Dokim groups unreadable ({path}): {exc}")
        return Groups()
    if errors:
        print(f"[WARN] Dokim groups {path}: {len(errors)} problem(s), e.g. {errors[0]}")
    with _lock:
        _cached = (key, groups)
    return groups


def resolve(cur, ancestry: Sequence[str], owner_id: int) -> Optional["dokim_rules.ResolvedRule"]:
    """The group rule for a task, or None when no enabled plugin could ever satisfy it."""
    from . import exams

    groups = load()
    found = groups.for_ancestry(ancestry)
    if found is None:
        return None
    node, group = found
    cur.execute(
        """SELECT 1 FROM public.plugin_configs
            WHERE owner_id = %s AND enabled AND dokim_registered
              AND atma_compat->'signal_types' ?| %s
            LIMIT 1""",
        (int(owner_id), group.signals),
    )
    if cur.fetchone() is None and not exams.could_prove(cur, owner_id, group.signals):
        return None
    return dokim_rules.ResolvedRule(
        source="group",
        rule=dict(group.rule),
        rule_name=group.name,
        subtree_slug=node,
        group={"id": group.id, "revision": groups.revision},
    )
