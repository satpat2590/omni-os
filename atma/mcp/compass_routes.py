"""Read-only Atma Compass and scoped Dharma Goals on the bridge and MCP (OMNI-422)."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import threading
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from bridge_registry import NotFound, Operation, QueryModel
from utils import connections, goals
from utils.db import db

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from atma.soul_tree.compass import CompassEngine  # noqa: E402
from atma.soul_tree.schema import load_tree, resolve_tree_path  # noqa: E402

NodeId = Annotated[str, Field(min_length=1, max_length=180)]

_ENGINE_LOCK = threading.Lock()
_ENGINE_CACHE: dict[tuple[str, int, str, str], CompassEngine] = {}


def reset_engine_cache() -> None:
    """Clear the cached CompassEngine instances (used by tests)."""
    with _ENGINE_LOCK:
        _ENGINE_CACHE.clear()


def _resolve_nlp_dir_str() -> str:
    return (
        os.environ.get("ATMA_NLP_DIR", "").strip()
        or os.environ.get("ATMA_TEST_NLP_DIR", "").strip()
    )


def get_compass_engine() -> CompassEngine:
    """Return a cached CompassEngine keyed by tree path, mtime, NLP dir, and cache dir."""
    tree_path = resolve_tree_path(None)
    try:
        mtime_ns = tree_path.stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    nlp_dir = _resolve_nlp_dir_str()
    cache_dir = os.environ.get("ATMA_COMPASS_CACHE_DIR", "").strip()
    key = (str(tree_path), mtime_ns, nlp_dir, cache_dir)
    with _ENGINE_LOCK:
        cached = _ENGINE_CACHE.get(key)
        if cached is not None:
            return cached
        tree = load_tree(tree_path)
        engine = CompassEngine(
            tree,
            nlp_dir=nlp_dir or None,
            cache_dir=cache_dir or None,
        )
        _ENGINE_CACHE.clear()
        _ENGINE_CACHE[key] = engine
        return engine


def _authorize(credential: str, permission: str) -> int:
    with db.cursor() as cur:
        connections.authorize(cur, credential, permission)
        return connections.owner_id()


def _owner_completed_node_ids(owner_id: int, tree_id: str) -> list[str]:
    rows = db.query(
        """
        SELECT COALESCE(tt.node_id, t.node_id) AS node_id
        FROM public.task_completions tc
        JOIN public.tasks tk ON tk.id = tc.task_id
        JOIN public.task_tags tt ON tt.task_id = tk.id
        JOIN public.tags t ON t.id = tt.tag_id
        WHERE tk.assigned_to = %s
          AND tc.points > 0
          AND t.retired_at IS NULL
          AND t.tree_id = %s
          AND COALESCE(tt.node_id, t.node_id) IS NOT NULL
        GROUP BY COALESCE(tt.node_id, t.node_id)
        ORDER BY SUM(tc.points) DESC, COALESCE(tt.node_id, t.node_id) ASC
        """,
        (owner_id, tree_id),
    )
    return [str(row["node_id"]) for row in rows if row.get("node_id")]


def _owner_goal_node_ids(
    owner_id: int,
    tree_id: str,
    goal_ids: list[int] | None = None,
) -> list[str]:
    if goal_ids is not None:
        if not goal_ids:
            return []
        rows = db.query(
            """
            SELECT DISTINCT gn.node_id
            FROM public.goal_nodes gn
            JOIN public.goals g ON g.id = gn.goal_id
            WHERE g.owner_id = %s
              AND gn.tree_id = %s
              AND g.id = ANY(%s)
            ORDER BY gn.node_id
            """,
            (owner_id, tree_id, goal_ids),
        )
    else:
        rows = db.query(
            """
            SELECT DISTINCT gn.node_id
            FROM public.goal_nodes gn
            JOIN public.goals g ON g.id = gn.goal_id
            WHERE g.owner_id = %s
              AND gn.tree_id = %s
              AND g.status = 'active'
            ORDER BY gn.node_id
            """,
            (owner_id, tree_id),
        )
    return [str(row["node_id"]) for row in rows if row.get("node_id")]


def _iso(val: Any) -> Any:
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return val


def _serialize_goal(row: dict[str, Any]) -> dict[str, Any]:
    anchors_raw = row.get("anchors") or []
    anchors: list[dict[str, Any]] = []
    for a in anchors_raw:
        anchors.append(
            {
                "goal_id": int(a["goal_id"]) if "goal_id" in a else int(row["id"]),
                "tree_id": str(a["tree_id"]),
                "node_id": str(a["node_id"]),
                "role": str(a["role"]),
                "source": str(a["source"]),
                "created_at": _iso(a.get("created_at")),
            }
        )
    return {
        "id": int(row["id"]),
        "owner_id": int(row["owner_id"]),
        "title": str(row["title"]),
        "description": str(row.get("description") or ""),
        "status": str(row["status"]),
        "priority": str(row["priority"]),
        "created_at": _iso(row.get("created_at")),
        "updated_at": _iso(row.get("updated_at")),
        "anchors": anchors,
    }


# ---- Models

class CompassSearchQuery(QueryModel):
    q: Annotated[str, Field(min_length=1, max_length=200)]
    limit: Annotated[int, Field(ge=1, le=50)] = 10
    category: Literal["physical", "mental", "financial", "social"] | None = None


class CompassExploreBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node_ids: list[NodeId] | None = None
    goal_ids: list[int] | None = None
    goal_node_ids: list[NodeId] | None = None
    limit: Annotated[int, Field(ge=1, le=30)] = 8
    exclude_completed: bool = True


class CompassBridgeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    from_node_ids: list[NodeId] | None = None
    to_node_ids: Annotated[list[NodeId], Field(min_length=1)]
    limit: Annotated[int, Field(ge=1, le=30)] = 8


class GoalsListQuery(QueryModel):
    status: Literal["active", "paused", "achieved", "archived"] | None = None


class GoalAnchorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node_id: NodeId
    tree_id: Annotated[str, Field(min_length=1, max_length=120)] | None = None
    role: Literal["target", "supporting"] = "target"
    source: Literal["manual", "agent", "search"] = "manual"


class GoalCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Annotated[str, Field(min_length=1, max_length=200)]
    description: str = ""
    priority: Literal["primary", "exploring"] = "exploring"
    status: Literal["active", "paused", "achieved", "archived"] = "active"
    anchors: list[GoalAnchorIn] = Field(default_factory=list)


class GoalUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    description: str | None = None
    status: Literal["active", "paused", "achieved", "archived"] | None = None
    priority: Literal["primary", "exploring"] | None = None


class GoalAnchorsReplaceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tree_id: Annotated[str, Field(min_length=1, max_length=120)] | None = None
    anchors: list[GoalAnchorIn]


# ---- Handlers

def compass_search(
    credential: str,
    q: str,
    limit: int = 10,
    category: Literal["physical", "mental", "financial", "social"] | None = None,
) -> dict[str, Any]:
    """Search Soul Tree nodes by free-text query using Atma Compass (read-only). Requires read."""
    _authorize(credential, "read")
    engine = get_compass_engine()
    return engine.search(q, limit=limit, category=category)


def compass_explore(
    credential: str,
    node_ids: list[str] | None = None,
    goal_ids: list[int] | None = None,
    goal_node_ids: list[str] | None = None,
    limit: int = 8,
    exclude_completed: bool = True,
) -> dict[str, Any]:
    """Explore Progression, Subspace & Siblings, Cross-Domain Sparks, and additive Goal Bridges. Requires read."""
    owner_id = _authorize(credential, "read")
    engine = get_compass_engine()
    tree_id = engine.index.tree_id
    sources = list(node_ids) if node_ids is not None else _owner_completed_node_ids(owner_id, tree_id)
    merged_goals: list[str] = []
    if goal_node_ids:
        merged_goals.extend(goal_node_ids)
    db_goal_nodes = _owner_goal_node_ids(owner_id, tree_id, goal_ids=goal_ids)
    for nid in db_goal_nodes:
        if nid not in merged_goals:
            merged_goals.append(nid)
    return engine.explore(
        sources,
        goal_node_ids=merged_goals,
        limit=limit,
        exclude_completed=exclude_completed,
    )


def compass_bridge(
    credential: str,
    to_node_ids: list[str],
    from_node_ids: list[str] | None = None,
    limit: int = 8,
) -> dict[str, Any]:
    """Find stepping-stone nodes between completed nodes and target goal nodes (read-only). Requires read."""
    owner_id = _authorize(credential, "read")
    engine = get_compass_engine()
    sources = (
        list(from_node_ids)
        if from_node_ids is not None
        else _owner_completed_node_ids(owner_id, engine.index.tree_id)
    )
    return engine.bridge(sources, to_node_ids, limit=limit)


def list_goals(
    credential: str,
    status: Literal["active", "paused", "achieved", "archived"] | None = None,
) -> dict[str, Any]:
    """List owner's Dharma goals with their tree-swap-safe node anchors. Requires read."""
    owner_id = _authorize(credential, "read")
    rows = goals.list_goals(owner_id, status=status)
    return {"goals": [_serialize_goal(row) for row in rows]}


def get_goal(credential: str, goal_id: int) -> dict[str, Any]:
    """Fetch one Dharma goal and its anchored Soul Tree nodes. Requires read."""
    owner_id = _authorize(credential, "read")
    try:
        row = goals.get_goal(owner_id, goal_id)
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    return _serialize_goal(row)


def create_goal(
    credential: str,
    title: str,
    description: str = "",
    priority: Literal["primary", "exploring"] = "exploring",
    status: Literal["active", "paused", "achieved", "archived"] = "active",
    anchors: list[GoalAnchorIn] | None = None,
) -> dict[str, Any]:
    """Create a Dharma goal with optional tree-node anchors (never creates Dharma tasks). Requires manage."""
    owner_id = _authorize(credential, "manage")
    default_tree_id = get_compass_engine().index.tree_id
    created = goals.create_goal(
        owner_id,
        title,
        description=description,
        priority=priority,
        status=status,
    )
    goal_id = int(created["id"])
    for anchor in anchors or []:
        goals.anchor_goal(
            owner_id,
            goal_id,
            anchor.tree_id or default_tree_id,
            anchor.node_id,
            role=anchor.role,
            source=anchor.source,
        )
    return _serialize_goal(goals.get_goal(owner_id, goal_id))


def update_goal(
    credential: str,
    goal_id: int,
    title: str | None = None,
    description: str | None = None,
    status: Literal["active", "paused", "achieved", "archived"] | None = None,
    priority: Literal["primary", "exploring"] | None = None,
) -> dict[str, Any]:
    """Update a Dharma goal's title, description, status, or priority. Requires manage."""
    owner_id = _authorize(credential, "manage")
    try:
        goals.update_goal(
            owner_id,
            goal_id,
            title=title,
            description=description,
            status=status,
            priority=priority,
        )
        return _serialize_goal(goals.get_goal(owner_id, goal_id))
    except LookupError as exc:
        raise NotFound(str(exc)) from exc


def set_goal_anchors(
    credential: str,
    goal_id: int,
    anchors: list[GoalAnchorIn],
    tree_id: str | None = None,
) -> dict[str, Any]:
    """Replace a goal's anchors for one tree_id while preserving anchors on other trees. Requires manage."""
    owner_id = _authorize(credential, "manage")
    target_tree = (tree_id or "").strip() or get_compass_engine().index.tree_id
    try:
        goals.get_goal(owner_id, goal_id)
    except LookupError as exc:
        raise NotFound(str(exc)) from exc

    db.query(
        "DELETE FROM public.goal_nodes WHERE goal_id = %s AND tree_id = %s",
        (goal_id, target_tree),
    )
    for anchor in anchors:
        goals.anchor_goal(
            owner_id,
            goal_id,
            anchor.tree_id or target_tree,
            anchor.node_id,
            role=anchor.role,
            source=anchor.source,
        )
    return _serialize_goal(goals.get_goal(owner_id, goal_id))


def delete_goal(credential: str, goal_id: int) -> dict[str, Any]:
    """Delete a Dharma goal and its anchors. Requires manage."""
    owner_id = _authorize(credential, "manage")
    try:
        existing = _serialize_goal(goals.get_goal(owner_id, goal_id))
        goals.delete_goal(owner_id, goal_id)
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    return existing


# ---- OpenAPI 3.1 response schemas & bridge operations

_STR = {"type": "string"}
_INT = {"type": "integer"}
_NUM = {"type": "number"}

COMPASS_RESPONSE_SCHEMAS: dict[str, Any] = {
    "CompassItem": {
        "type": "object",
        "required": ["node_id", "name", "category", "path", "score", "reason", "relation", "via"],
        "properties": {
            "node_id": _STR,
            "name": _STR,
            "category": _STR,
            "path": {"type": "array", "items": _STR},
            "score": _NUM,
            "reason": _STR,
            "relation": _STR,
            "via": {"type": "array", "items": _STR},
            "hops": _INT,
        },
        "additionalProperties": False,
    },
    "CompassSearchResponse": {
        "type": "object",
        "required": ["tree_id", "content_hash", "backend", "index_mode", "query", "results"],
        "properties": {
            "tree_id": _STR,
            "content_hash": _STR,
            "backend": _STR,
            "index_mode": _STR,
            "query": _STR,
            "results": {"type": "array", "items": {"$ref": "#/components/schemas/CompassItem"}},
        },
        "additionalProperties": False,
    },
    "CompassExploreResponse": {
        "type": "object",
        "required": [
            "tree_id",
            "content_hash",
            "backend",
            "index_mode",
            "source_nodes",
            "goal_nodes",
            "ignored_node_ids",
            "progression",
            "subspace_siblings",
            "cross_domain_sparks",
            "goal_bridges",
        ],
        "properties": {
            "tree_id": _STR,
            "content_hash": _STR,
            "backend": _STR,
            "index_mode": _STR,
            "source_nodes": {"type": "array", "items": _STR},
            "goal_nodes": {"type": "array", "items": _STR},
            "ignored_node_ids": {"type": "array", "items": _STR},
            "progression": {"type": "array", "items": {"$ref": "#/components/schemas/CompassItem"}},
            "subspace_siblings": {"type": "array", "items": {"$ref": "#/components/schemas/CompassItem"}},
            "cross_domain_sparks": {"type": "array", "items": {"$ref": "#/components/schemas/CompassItem"}},
            "goal_bridges": {"type": "array", "items": {"$ref": "#/components/schemas/CompassItem"}},
        },
        "additionalProperties": False,
    },
    "CompassBridgeResponse": {
        "type": "object",
        "required": ["tree_id", "content_hash", "backend", "index_mode", "from_node_ids", "to_node_ids", "bridges"],
        "properties": {
            "tree_id": _STR,
            "content_hash": _STR,
            "backend": _STR,
            "index_mode": _STR,
            "from_node_ids": {"type": "array", "items": _STR},
            "to_node_ids": {"type": "array", "items": _STR},
            "bridges": {"type": "array", "items": {"$ref": "#/components/schemas/CompassItem"}},
        },
        "additionalProperties": False,
    },
    "GoalAnchor": {
        "type": "object",
        "required": ["goal_id", "tree_id", "node_id", "role", "source"],
        "properties": {
            "goal_id": _INT,
            "tree_id": _STR,
            "node_id": _STR,
            "role": {"type": "string", "enum": ["target", "supporting"]},
            "source": {"type": "string", "enum": ["manual", "agent", "search"]},
            "created_at": {"type": ["string", "null"]},
        },
        "additionalProperties": False,
    },
    "Goal": {
        "type": "object",
        "required": ["id", "owner_id", "title", "description", "status", "priority", "anchors"],
        "properties": {
            "id": _INT,
            "owner_id": _INT,
            "title": _STR,
            "description": _STR,
            "status": {"type": "string", "enum": ["active", "paused", "achieved", "archived"]},
            "priority": {"type": "string", "enum": ["primary", "exploring"]},
            "created_at": {"type": ["string", "null"]},
            "updated_at": {"type": ["string", "null"]},
            "anchors": {"type": "array", "items": {"$ref": "#/components/schemas/GoalAnchor"}},
        },
        "additionalProperties": False,
    },
    "GoalListResponse": {
        "type": "object",
        "required": ["goals"],
        "properties": {
            "goals": {"type": "array", "items": {"$ref": "#/components/schemas/Goal"}},
        },
        "additionalProperties": False,
    },
}

OPERATIONS = [
    Operation(
        "compassSearch",
        "GET",
        "/api/compass/search",
        compass_search,
        "Search Soul Tree nodes by free-text query (Atma Compass)",
        "read",
        "CompassSearchResponse",
        tool="compass_search",
        query=CompassSearchQuery,
        errors=(),
    ),
    Operation(
        "compassExplore",
        "POST",
        "/api/compass/explore",
        compass_explore,
        "Explore progression, subspace/siblings, cross-domain sparks, and goal bridges",
        "read",
        "CompassExploreResponse",
        tool="compass_explore",
        body=CompassExploreBody,
        body_required=False,
        invalid="Invalid compass explore request",
        errors=("400", "422"),
    ),
    Operation(
        "compassBridge",
        "POST",
        "/api/compass/bridge",
        compass_bridge,
        "Find stepping-stone nodes between completed nodes and target goal nodes",
        "read",
        "CompassBridgeResponse",
        tool="compass_bridge",
        body=CompassBridgeBody,
        invalid="Invalid compass bridge request",
        errors=("400", "422"),
    ),
    Operation(
        "listGoals",
        "GET",
        "/api/goals",
        list_goals,
        "List owner Dharma goals and their tree-swap-safe node anchors",
        "read",
        "GoalListResponse",
        tool="goals_list",
        query=GoalsListQuery,
        errors=(),
    ),
    Operation(
        "getGoal",
        "GET",
        "/api/goals/{goal_id:int}",
        get_goal,
        "Get one Dharma goal and its anchored Soul Tree nodes",
        "read",
        "Goal",
        tool="goals_get",
        errors=("404",),
    ),
    Operation(
        "createGoal",
        "POST",
        "/api/goals",
        create_goal,
        "Create a Dharma goal with optional Soul Tree node anchors",
        "manage",
        "Goal",
        tool="goals_create",
        body=GoalCreateBody,
        status=201,
        invalid="Invalid goal",
        errors=("400", "422"),
    ),
    Operation(
        "updateGoal",
        "PATCH",
        "/api/goals/{goal_id:int}",
        update_goal,
        "Update a Dharma goal",
        "manage",
        "Goal",
        tool="goals_update",
        body=GoalUpdateBody,
        invalid="Invalid goal update",
        errors=("400", "404", "422"),
    ),
    Operation(
        "setGoalAnchors",
        "PUT",
        "/api/goals/{goal_id:int}/anchors",
        set_goal_anchors,
        "Replace a goal's node anchors for one tree_id",
        "manage",
        "Goal",
        tool="goals_set_anchors",
        body=GoalAnchorsReplaceBody,
        invalid="Invalid goal anchors",
        errors=("400", "404", "422"),
    ),
    Operation(
        "deleteGoal",
        "DELETE",
        "/api/goals/{goal_id:int}",
        delete_goal,
        "Delete a Dharma goal and its anchors",
        "manage",
        "Goal",
        tool="goals_delete",
        errors=("404",),
    ),
]
