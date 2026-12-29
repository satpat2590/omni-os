"""Owner-scoped Dharma goals. Anchors are stable coordinates, independent of installed tags."""
from utils.db import _rows, db

STATUSES = ("active", "paused", "achieved", "archived")
PRIORITIES = ("primary", "exploring")
ROLES = ("target", "supporting")
SOURCES = ("manual", "agent", "search")


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} is required")
    return value.strip()


def _choice(value, choices):
    if value not in choices:
        raise ValueError(f"Expected one of {', '.join(choices)}")
    return value


def _one(rows):
    if not rows:
        raise LookupError("Goal or anchor not found")
    return rows[0]


def _anchor_values(tree_id, node_id, role="target", source="manual"):
    return (_text(tree_id, "tree_id"), _text(node_id, "node_id"),
            _choice(role, ROLES), _choice(source, SOURCES))


def _save_anchors(cur, owner_id, goal_id, values):
    for anchor in values:
        cur.execute(_UPSERT_ANCHOR, (*anchor, owner_id, goal_id))
        _one(_rows(cur))
    cur.execute(_SELECT + " AND g.id = %s", (owner_id, goal_id))
    return _one(_rows(cur))


def create_goal(owner_id: int, title: str, description: str = "", priority: str = "exploring",
                status: str = "active", *, anchors: list[dict] | None = None) -> dict:
    values = [_anchor_values(**anchor) for anchor in anchors or []]
    params = (owner_id, _text(title, "title"), description, _choice(priority, PRIORITIES),
              _choice(status, STATUSES))
    with db.cursor() as cur:
        cur.execute("""
            INSERT INTO public.goals (owner_id, title, description, priority, status)
            VALUES (%s, %s, %s, %s, %s) RETURNING *
        """, params)
        created = _one(_rows(cur))
        if anchors is None:
            return created
        return _save_anchors(cur, owner_id, created["id"], values)


def replace_goal_anchors(owner_id: int, goal_id: int, tree_id: str, anchors: list[dict]) -> dict:
    target = _text(tree_id, "tree_id")
    values = [_anchor_values(**anchor) for anchor in anchors]
    if any(tree != target for tree, *_ in values):
        raise ValueError("All anchors must belong to the target tree")
    with db.cursor() as cur:
        # Serialize competing replacements even when this tree has no anchors yet.
        cur.execute("SELECT id FROM public.goals WHERE owner_id = %s AND id = %s FOR UPDATE",
                    (owner_id, goal_id))
        _one(_rows(cur))
        cur.execute("DELETE FROM public.goal_nodes WHERE goal_id = %s AND tree_id = %s",
                    (goal_id, target))
        return _save_anchors(cur, owner_id, goal_id, values)


_SELECT = """
    SELECT g.*, COALESCE((
        SELECT jsonb_agg(to_jsonb(n) ORDER BY n.tree_id, n.node_id)
        FROM public.goal_nodes n WHERE n.goal_id = g.id
    ), '[]'::jsonb) AS anchors
    FROM public.goals g WHERE g.owner_id = %s
"""


def list_goals(owner_id: int, status: str | None = None) -> list[dict]:
    if status is None:
        return db.query(_SELECT + " ORDER BY g.id", (owner_id,))
    return db.query(_SELECT + " AND g.status = %s ORDER BY g.id", (owner_id, _choice(status, STATUSES)))


def get_goal(owner_id: int, goal_id: int) -> dict:
    return _one(db.query(_SELECT + " AND g.id = %s", (owner_id, goal_id)))


def update_goal(owner_id: int, goal_id: int, *, title=None, description=None,
                status=None, priority=None) -> dict:
    if title is description is status is priority is None:
        raise ValueError("Specify at least one goal field")
    return _one(db.query("""
        UPDATE public.goals SET title = COALESCE(%s, title), description = COALESCE(%s, description),
            status = COALESCE(%s, status), priority = COALESCE(%s, priority), updated_at = now()
        WHERE owner_id = %s AND id = %s RETURNING *
    """, (_text(title, "title") if title is not None else None, description,
          _choice(status, STATUSES) if status is not None else None,
          _choice(priority, PRIORITIES) if priority is not None else None, owner_id, goal_id)))


def archive_goal(owner_id: int, goal_id: int) -> dict:
    return update_goal(owner_id, goal_id, status="archived")


def delete_goal(owner_id: int, goal_id: int) -> dict:
    return _one(db.query("DELETE FROM public.goals WHERE owner_id = %s AND id = %s RETURNING *",
                         (owner_id, goal_id)))


_UPSERT_ANCHOR = """
    INSERT INTO public.goal_nodes (goal_id, tree_id, node_id, role, source)
    SELECT id, %s, %s, %s, %s FROM public.goals WHERE owner_id = %s AND id = %s
    ON CONFLICT (goal_id, tree_id, node_id)
    DO UPDATE SET role = excluded.role, source = excluded.source RETURNING *
"""


def anchor_goal(owner_id: int, goal_id: int, tree_id: str, node_id: str,
                role: str = "target", source: str = "manual") -> dict:
    values = _anchor_values(tree_id, node_id, role, source)
    return _one(db.query(_UPSERT_ANCHOR, (*values, owner_id, goal_id)))


def unanchor_goal(owner_id: int, goal_id: int, tree_id: str, node_id: str) -> dict:
    return _one(db.query("""
        DELETE FROM public.goal_nodes n USING public.goals g
        WHERE g.owner_id = %s AND g.id = %s AND n.goal_id = g.id
          AND n.tree_id = %s AND n.node_id = %s RETURNING n.*
    """, (owner_id, goal_id, _text(tree_id, "tree_id"), _text(node_id, "node_id"))))
