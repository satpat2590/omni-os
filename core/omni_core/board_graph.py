"""Pure graph algorithms for the Omni development board dependency DAG.

Every edge is a pair ``(card_id, depends_on_id)`` meaning ``card_id`` depends on ``depends_on_id``
(so ``depends_on_id`` must complete before ``card_id`` starts).
"""
from __future__ import annotations

import heapq
from collections import defaultdict, deque
from typing import Iterable, Mapping, Sequence

CLOSED_STATUSES = frozenset({"done", "dropped"})


def _normalize_edges(edges: Iterable) -> list[tuple[int, int]]:
    seen: set[tuple[int, int]] = set()
    result: list[tuple[int, int]] = []
    for edge in edges:
        if isinstance(edge, Mapping):
            pair = (int(edge["card_id"]), int(edge["depends_on_id"]))
        else:
            c, d = edge
            pair = (int(c), int(d))
        if pair not in seen:
            seen.add(pair)
            result.append(pair)
    return result


def would_create_cycle(edges: Iterable, card_id: int, depends_on_id: int) -> bool:
    """Return True if adding ``card_id -> depends_on_id`` introduces a cycle (including self-loop)."""
    cid, dep_id = int(card_id), int(depends_on_id)
    if cid == dep_id:
        return True
    deps: dict[int, set[int]] = defaultdict(set)
    for c, d in _normalize_edges(edges):
        deps[c].add(d)
    # Adding cid -> dep_id closes a cycle iff dep_id can already reach cid along depends_on edges.
    visited: set[int] = set()
    stack = [dep_id]
    while stack:
        node = stack.pop()
        if node == cid:
            return True
        if node in visited:
            continue
        visited.add(node)
        stack.extend(deps.get(node, ()))
    return False


def topological_order(cards: Sequence[dict], edges: Iterable) -> list[int]:
    """Kahn's topological sort with deterministic tie-breaking by ``(priority, id)``.

    Prerequisites appear before their dependents. Edges referencing cards outside ``cards`` are
    ignored. Raises ``ValueError`` if the induced graph contains a cycle.
    """
    cards_by_id = {int(c["id"]): c for c in cards}
    in_degree: dict[int, int] = {cid: 0 for cid in cards_by_id}
    dependents: dict[int, list[int]] = defaultdict(list)

    for c, d in _normalize_edges(edges):
        if c not in cards_by_id or d not in cards_by_id:
            continue
        in_degree[c] += 1
        dependents[d].append(c)

    heap: list[tuple[int, int]] = [
        (int(cards_by_id[cid].get("priority", 3)), cid)
        for cid, deg in in_degree.items()
        if deg == 0
    ]
    heapq.heapify(heap)

    order: list[int] = []
    while heap:
        _, cid = heapq.heappop(heap)
        order.append(cid)
        for nxt in dependents.get(cid, ()):
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                heapq.heappush(heap, (int(cards_by_id[nxt].get("priority", 3)), nxt))

    if len(order) != len(cards_by_id):
        placed = set(order)
        cyclic = sorted(cid for cid in cards_by_id if cid not in placed)
        raise ValueError("dependency cycle involving " + ", ".join(f"OMNI-{c}" for c in cyclic))
    return order


def downstream_counts(cards: Sequence[dict], edges: Iterable) -> dict[int, int]:
    """Count open cards transitively unblocked by completing each card."""
    cards_by_id = {int(c["id"]): c for c in cards}
    open_ids = {cid for cid, c in cards_by_id.items() if c.get("status") not in CLOSED_STATUSES}

    dependents: dict[int, set[int]] = defaultdict(set)
    for c, d in _normalize_edges(edges):
        if c in open_ids and d in cards_by_id and c != d:
            dependents[d].add(c)

    counts: dict[int, int] = {}
    for cid in cards_by_id:
        if cid not in open_ids:
            counts[cid] = 0
            continue
        visited: set[int] = set()
        queue = deque(dependents.get(cid, ()))
        while queue:
            nxt = queue.popleft()
            if nxt == cid or nxt in visited:
                continue
            visited.add(nxt)
            queue.extend(dependents.get(nxt, ()))
        counts[cid] = len(visited)
    return counts


def blocking_deps(card_id: int, cards_by_id: Mapping[int, dict], edges: Iterable) -> list[int]:
    """Return sorted dependency IDs of ``card_id`` whose status is not ``'done'``."""
    cid = int(card_id)
    blocking: set[int] = set()
    for c, d in _normalize_edges(edges):
        if c != cid:
            continue
        dep = cards_by_id.get(d)
        if dep is None or dep.get("status") != "done":
            blocking.add(d)
    return sorted(blocking)


def runnable_cards(cards: Sequence[dict], edges: Iterable) -> list[dict]:
    """Open unclaimed ``ready`` cards with zero unfinished dependencies.

    Ranked by higher transitive unblock count first, then lower priority number, then lower id.
    """
    norm_edges = _normalize_edges(edges)
    cards_by_id = {int(c["id"]): c for c in cards}
    counts = downstream_counts(cards, norm_edges)

    ready = [
        c for c in cards
        if c.get("status") == "ready"
        and not c.get("assignee")
        and not blocking_deps(int(c["id"]), cards_by_id, norm_edges)
    ]
    ready.sort(key=lambda c: (-counts[int(c["id"])], int(c.get("priority", 3)), int(c["id"])))
    return [{**c, "unblocks": counts[int(c["id"])]} for c in ready]


def _safe_order(cards: Sequence[dict], edges: Sequence[tuple[int, int]]) -> list[int]:
    try:
        return topological_order(cards, edges)
    except ValueError:
        return [int(c["id"]) for c in sorted(cards, key=lambda c: (int(c.get("priority", 3)), int(c["id"])))]


def render_text(cards: Sequence[dict], edges: Iterable) -> str:
    """Render the card dependency DAG as readable text in topological order."""
    if not cards:
        return "(no cards)"
    norm_edges = _normalize_edges(edges)
    cards_by_id = {int(c["id"]): c for c in cards}
    order = _safe_order(cards, norm_edges)
    counts = downstream_counts(cards, norm_edges)

    deps_of: dict[int, list[int]] = defaultdict(list)
    blocks_of: dict[int, list[int]] = defaultdict(list)
    for c, d in norm_edges:
        if c in cards_by_id and d in cards_by_id:
            deps_of[c].append(d)
            blocks_of[d].append(c)

    lines: list[str] = []
    for cid in order:
        c = cards_by_id[cid]
        blockers = blocking_deps(cid, cards_by_id, [(cc, dd) for cc, dd in norm_edges if dd in cards_by_id])
        tags: list[str] = []
        if c.get("assignee"):
            tags.append(f"@{c['assignee']}")
        if counts[cid] > 0:
            tags.append(f"[unblocks {counts[cid]}]")
        if blockers:
            blocker_strs: list[str] = []
            for b in blockers:
                bc = cards_by_id.get(b) or {}
                details: list[str] = []
                if bc.get("domain"):
                    details.append(str(bc["domain"]))
                if bc.get("assignee"):
                    details.append(f"@{bc['assignee']}")
                detail_str = f" ({' '.join(details)})" if details else ""
                blocker_strs.append(f"OMNI-{b}{detail_str}")
            tags.append("[blocked by " + ", ".join(blocker_strs) + "]")
        suffix = ("  " + "  ".join(tags)) if tags else ""
        dom = f"{c['domain']:<10}  " if c.get("domain") else ""
        key = f"OMNI-{cid}"
        lines.append(f"{key:<9} {c.get('status', ''):<12} p{c.get('priority', 3)}  {dom}{c.get('title', '')}{suffix}")
        if deps_of.get(cid):
            lines.append("  depends_on: " + ", ".join(f"OMNI-{d}" for d in sorted(deps_of[cid])))
        if blocks_of.get(cid):
            lines.append("  blocks:     " + ", ".join(f"OMNI-{b}" for b in sorted(blocks_of[cid])))
    return "\n".join(lines)


def _dot_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def render_dot(cards: Sequence[dict], edges: Iterable) -> str:
    """Render the card dependency DAG as a Graphviz DOT digraph (prerequisite -> dependent)."""
    norm_edges = _normalize_edges(edges)
    cards_by_id = {int(c["id"]): c for c in cards}
    order = _safe_order(cards, norm_edges)

    lines = ["digraph omni_board {", "  rankdir=LR;"]
    for cid in order:
        c = cards_by_id[cid]
        title = _dot_escape(str(c.get("title", "")))
        status = _dot_escape(str(c.get("status", "")))
        prio = int(c.get("priority", 3))
        lines.append(f'  "OMNI-{cid}" [label="OMNI-{cid} ({status}, p{prio})\\n{title}"];')
    for d, c in sorted((d, c) for c, d in norm_edges if c in cards_by_id and d in cards_by_id):
        lines.append(f'  "OMNI-{d}" -> "OMNI-{c}";')
    lines.append("}")
    return "\n".join(lines)
