"""Atma's rules own classification, scoring and taxonomy mutations."""
from contextlib import nullcontext
from difflib import SequenceMatcher
import re

from psycopg2 import sql
from psycopg2.extras import Json
from .db import db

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
    if tag_id is None:
        category, path, method = lookup(title, description, hint)
        tag = resolve_tag(cur, category, path) if path else None
    else:
        cur.execute("SELECT category FROM tags WHERE id=%s", (tag_id,))
        row = cur.fetchone()
        if not row:
            raise ValueError("The selected tag no longer exists")
        category, path, method, tag = row["category"], [], "manual", tag_id
    decision = dict(method=method, tag_id=tag, path=path, policy_version=2, catalog_revision=REVISION,
                    assigned_category=category, hint=hint, input_title=title, input_description=description)
    return category, decision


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
        if decision["tag_id"] is not None:
            cur.execute("INSERT INTO task_tags(task_id,tag_id) VALUES (%s,%s)", (row["id"], decision["tag_id"]))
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
            category, decision = selection(cur, values.get("title", task["title"]),
                                           values.get("description", task["description"]),
                                           values.get("category"), values.pop("tag_id"))
            values.update(category=category, classification=Json(decision))
            cur.execute("DELETE FROM task_tags WHERE task_id=%s", (task_id,))
            if decision["tag_id"]:
                cur.execute("INSERT INTO task_tags(task_id,tag_id) VALUES (%s,%s)", (task_id,decision["tag_id"]))
        elif "category" in values:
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
