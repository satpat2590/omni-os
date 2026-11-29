"""Atma's rules own classification, scoring and taxonomy mutations."""
from contextlib import nullcontext
from difflib import SequenceMatcher
import re

from psycopg2 import sql
from psycopg2.extras import Json
from .db import db

from . import router
from .taxonomy import CATALOG, REVISION, lookup

LOCK = "LOCK TABLE tags IN SHARE ROW EXCLUSIVE MODE"


def normalized(text):
    return " ".join(re.findall(r"\w+", text.casefold()))


def resolve_tag(cur, category, path):
    # Catalog nodes can move. Anchor at the deepest label that still
    # identifies one catalog path and one tag in this category.
    cur.execute("SELECT id,name FROM tags WHERE category=%s", (category,))
    ids_by_name = {}
    for row in cur.fetchall():
        ids_by_name.setdefault(normalized(row["name"]), []).append(row["id"])
    catalog = CATALOG[category]
    parent = None
    remaining = path
    for depth in range(len(path), 0, -1):
        prefix = tuple(path[:depth])
        if prefix not in catalog:
            continue
        name = prefix[-1]
        ids = ids_by_name.get(normalized(name), [])
        if len(ids) == 1 and sum(p[-1] == name for p in catalog) == 1:
            parent = ids[0]
            remaining = path[depth:]
            break
    for name in remaining:
        cur.execute("SELECT id,name FROM tags WHERE category=%s AND parent_tag_id IS NOT DISTINCT FROM %s ORDER BY id", (category, parent))
        candidates = cur.fetchall()
        target = normalized(name)
        matches = [(SequenceMatcher(None, target, normalized(row["name"])).ratio(), -row["id"]) for row in candidates]
        if matches and max(matches)[0] >= 0.92:
            parent = -max(matches)[1]
        else:
            cur.execute("INSERT INTO tags(name,category,parent_tag_id,auto_created) VALUES (%s,%s,%s,true) RETURNING id", (name, category, parent))
            parent = cur.fetchone()["id"]
    return parent


def selection(cur, title, description, hint, tag_id):
    routed = {}
    if tag_id is None:
        category, path, method = lookup(title, description, hint)
        tags = [resolve_tag(cur, category, path)] if path else []
        if not path:
            result = router.route(title, description, hint)
            if result is not None:
                routed = result.snapshot()
                if result.confident:
                    category, path, method = result.paths[0]["category"], result.paths[0]["path"], "hierarchical"
                    tags = []
                    for item in result.paths:
                        tag = router.resolve_tree_tag(cur, item["category"], item["path"])
                        item["tag_id"] = tag
                        if tag not in tags:
                            tags.append(tag)
    else:
        cur.execute("SELECT category FROM tags WHERE id=%s", (tag_id,))
        row = cur.fetchone()
        if not row:
            raise ValueError("The selected tag no longer exists")
        category, path, method, tags = row["category"], [], "manual", [tag_id]
    decision = dict(method=method, tag_id=tags[0] if tags else None, path=path, policy_version=2,
                    catalog_revision=REVISION, assigned_category=category, hint=hint, input_title=title,
                    input_description=description, **routed)
    if len(tags) > 1:
        decision["tag_ids"] = tags
    return category, decision


def decision_tags(decision):
    """Every tag a classification decision links, primary first."""
    if not decision:
        return []
    tags = list(decision.get("tag_ids") or [])
    if decision.get("tag_id") and decision["tag_id"] not in tags:
        tags.insert(0, decision["tag_id"])
    return tags


def suggested_paths(decision):
    """Every path a pending decision suggested but did not link, primary first."""
    if not decision:
        return []
    return [item for item in (*(decision.get("suggestion") or []), *(decision.get("secondary_suggestions") or []))
            if isinstance(item, dict) and item.get("category") and item.get("path")]


def path_label(category, path):
    return " → ".join([str(category).title(), *path])


def preview(title, description=None, hint=None, *, cursor=None, resolve_tags=True):
    """What capture would decide for this task, without writing anything.

    ``auto`` says whether saving with automatic tagging would link the first suggestion.
    Each suggestion carries the existing ``tag_id`` for its path, or None when the tag isn't synced
    or ``resolve_tags=False``.
    """
    gate = router.min_confidence()
    if not (title or "").strip():
        return dict(method="empty", auto=False, gate=gate, suggestions=[])
    category, path, method = lookup(title, description, hint)
    if path:
        items, auto, extra = [dict(category=category, path=list(path), confidence=1.0)], True, {}
    else:
        result = router.route(title, description, hint)
        if result is None:
            return dict(method=method, auto=False, gate=gate, suggestions=[])
        method, auto = result.method, result.confident
        items = [dict(item) for item in (*result.paths, *result.suggested_secondary)]
        extra = {key: value for key, value in (("abstain_reason", result.abstain_reason),
                                                ("hint_conflict", result.hint_conflict)) if value}
    if resolve_tags and items:
        with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
            for item in items:
                item["tag_id"] = router.find_tree_tag(cur, item["category"], item["path"])
                item["label"] = path_label(item["category"], item["path"])
    else:
        for item in items:
            item.setdefault("tag_id", None)
            item["label"] = path_label(item["category"], item["path"])
    return dict(method=method, auto=auto, gate=gate, suggestions=items, **extra)


def accept_suggestion(task_id, owner=None, index=0, *, cursor=None):
    """Link one of a pending task's suggested paths, recorded as the owner's confirmation."""
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute(LOCK)
        cur.execute("SELECT * FROM tasks WHERE id=%s FOR UPDATE", (task_id,))
        task = cur.fetchone()
        if not task or (owner and (not task["is_active"] or task["assigned_to"] not in (None, owner))):
            return None
        options = suggested_paths(task["classification"])
        if decision_tags(task["classification"]) or not 0 <= index < len(options):
            raise ValueError("This task has no suggestion to accept.")
        item = options[index]
        tag = router.resolve_tree_tag(cur, item["category"], list(item["path"]))
        return edit(task_id, {"tag_id": tag}, owner, cursor=cur)


def create(task, assigned, creator, *, cursor=None):
    rule = task.routine
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute(LOCK)
        category, decision = selection(cur, task.title, task.description, task.category, task.tag_id)
        cur.execute("""INSERT INTO tasks(title,description,category,priority,due_date,is_recurring,routine,
                       recurrence_pattern,assigned_to,created_by,classification) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       RETURNING *""", (task.title,task.description,category,task.priority,task.due_date,
                       bool(rule) or task.is_recurring, Json(rule.model_dump()) if rule else None,
                       rule.pattern() if rule else task.recurrence_pattern, assigned,creator,Json(decision)))
        row = dict(cur.fetchone())
        for tag in decision_tags(decision):
            cur.execute("INSERT INTO task_tags(task_id,tag_id) VALUES (%s,%s)", (row["id"], tag))
        if decision["method"] == "manual":
            router.record_feedback(cur, row["id"], None, kind="manual", corrected_tag_ids=decision_tags(decision))
        return row


def edit(task_id, changes, owner=None, *, cursor=None):
    values = changes.copy()
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute(LOCK)
        cur.execute("SELECT * FROM tasks WHERE id=%s FOR UPDATE", (task_id,))
        task = cur.fetchone()
        if not task or (owner and (not task["is_active"] or task["assigned_to"] not in (None, owner))):
            return None
        if "routine" in values:
            rule = values["routine"]
            values.update(routine=Json(rule.model_dump()) if rule else None, is_recurring=bool(rule),
                          recurrence_pattern=rule.pattern() if rule else None)
        elif task["routine"] and {"recurrence_pattern","is_recurring"}.intersection(values):
            raise ValueError("Edit this task's routine to change its schedule")
        if "tag_id" in values:
            previous = task["classification"]
            category, decision = selection(cur, values.get("title", task["title"]),
                                           values.get("description", task["description"]),
                                           values.get("category"), values.pop("tag_id"))
            values.update(category=category, classification=Json(decision))
            cur.execute("DELETE FROM task_tags WHERE task_id=%s", (task_id,))
            for tag in decision_tags(decision):
                cur.execute("INSERT INTO task_tags(task_id,tag_id) VALUES (%s,%s)", (task_id,tag))
            if decision["method"] == "manual":
                automatic = bool(previous) and previous.get("method") not in (None, "manual")
                predicted = decision_tags(previous) if automatic else []
                # A pending task links no tags, but its suggestion is still a prediction: choosing
                # one of the suggested paths confirms it rather than correcting it.
                suggested = [] if predicted or not automatic else [
                    tag for tag in (router.find_tree_tag(cur, item["category"], item["path"])
                                    for item in suggested_paths(previous)) if tag]
                chosen = set(decision_tags(decision))
                kind = ("confirmation" if (predicted and set(predicted) == chosen)
                        or (suggested and chosen and chosen <= set(suggested))
                        else "correction" if automatic else "manual")
                router.record_feedback(cur, task_id, previous, kind=kind, corrected_tag_ids=decision_tags(decision))
        elif "category" in values:
            if values["category"] != task["category"] and task["classification"]:
                router.record_feedback(cur, task_id, task["classification"], kind="category",
                                       corrected_category=values["category"])
            cur.execute("""DELETE FROM task_tags l USING tags t WHERE l.tag_id=t.id AND l.task_id=%s
                           AND t.category IS DISTINCT FROM %s""", (task_id, values["category"]))
        if not values:
            return task
        assignments = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(key)) for key in values)
        cur.execute(sql.SQL("UPDATE tasks SET {} WHERE id=%s RETURNING *").format(assignments),
                    (*values.values(), task_id))
        return cur.fetchone()


def move(tag, parent):
    with db.cursor() as cur:
        cur.execute(LOCK)
        cur.execute("SELECT id,category,name FROM tags WHERE id=%s", (tag,))
        node = cur.fetchone()
        if not node:
            raise ValueError("Unknown tag")
        if parent is not None:
            cur.execute("""WITH RECURSIVE ancestors AS (
                SELECT id,parent_tag_id,category FROM tags WHERE id=%s UNION
                SELECT t.id,t.parent_tag_id,t.category FROM tags t JOIN ancestors a ON t.id=a.parent_tag_id)
                SELECT id,category FROM ancestors""", (parent,))
            ancestors = cur.fetchall()
            if not ancestors or any(a["category"] != node["category"] or a["id"] == tag for a in ancestors):
                raise ValueError("Parent must be in the same root and outside the subtree")
        cur.execute("SELECT name FROM tags WHERE category=%s AND parent_tag_id IS NOT DISTINCT FROM %s AND id<>%s", (node["category"], parent, tag))
        if any(normalized(r["name"]) == normalized(node["name"]) for r in cur.fetchall()):
            raise ValueError("Destination already has a tag with that name")
        cur.execute("UPDATE tags SET parent_tag_id=%s WHERE id=%s", (parent,tag))
        return {"id": tag, "parent_tag_id": parent}
