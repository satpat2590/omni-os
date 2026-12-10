"""Atma's rules own classification, scoring and taxonomy mutations."""
from contextlib import nullcontext
from difflib import SequenceMatcher
import re

from psycopg2 import sql
from psycopg2.extras import Json
from .db import db

from . import cadence, dokim_rules, router, rule_versions, taxonomy

LOCK = "LOCK TABLE tags IN SHARE ROW EXCLUSIVE MODE"
ERRAND = "errand"  # the category an errand is stored under (see migration 008)
KINDS = ("task", "routine", "errand")


def task_kind(row):
    """task, routine or errand, for a task row (the database derives the same as `tasks.kind`)."""
    if not row:
        return None
    if row.get("category") == ERRAND:
        return "errand"
    return "routine" if row.get("routine") or row.get("is_recurring") else "task"


def normalized(text):
    return " ".join(re.findall(r"\w+", text.casefold()))


def resolve_tag(cur, category, path):
    # Catalog nodes can move. Anchor at the deepest label that still
    # identifies one catalog path and one tag in this category.
    cur.execute("SELECT id,name FROM tags WHERE category=%s", (category,))
    ids_by_name = {}
    for row in cur.fetchall():
        ids_by_name.setdefault(normalized(row["name"]), []).append(row["id"])
    catalog = taxonomy.catalog_paths().get(category, {})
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


def catalog_target(hit):
    """(category, path, method) for an activity catalog hit: its first path, or the errand list."""
    if hit.is_errand:
        return ERRAND, [], "catalog"
    first = hit.paths[0]
    return first.category, list(first.path), "catalog"


def catalog_snapshot(hit):
    """What a decision records about a catalog hit: source, confidence 1.0, and the entry."""
    out = dict(source="catalog", confidence=1.0, catalog=hit.snapshot(), kind="errand" if hit.is_errand else "task")
    if hit.paths:
        out["paths"] = hit.items()
    return out


def catalog_tags(cur, hit):
    """The tags a catalog hit links, primary first (none for an errand)."""
    if hit.is_errand:
        return []
    if len(hit.paths) == 1:
        first = hit.paths[0]
        return [resolve_tag(cur, first.category, list(first.path))]
    tags = []
    for item in hit.paths:
        tag = router.resolve_tree_tag(cur, item.category, list(item.path))
        if tag not in tags:
            tags.append(tag)
    return tags


def activity(title, description=None):
    """The title to classify (schedule words removed) and the schedule those words ask for."""
    inferred = cadence.infer(title, description)
    return (cadence.strip(title, inferred.phrase) if inferred else title), inferred


def selection(cur, title, description, hint, tag_id, kind=None):
    """(category, decision) for a task. ``kind`` is the owner's choice: errand, task/routine, or None.

    An errand links no tags and is stored under the ``errand`` category. ``task``/``routine`` tells
    the router this is growth, so it never files the task as an errand.
    """
    routed = {}
    if kind == "errand":
        category, path, method, tags = ERRAND, [], "manual", []
    elif tag_id is None:
        text, _ = activity(title, description)
        # The owner saying task/routine means growth: a catalog errand never applies then.
        growth = kind in ("task", "routine")
        hit = taxonomy.match(text, description, hint, errands=router.errands_enabled() and not growth)
        if hit is not None:
            category, path, method = catalog_target(hit)
            tags = catalog_tags(cur, hit)
            routed = catalog_snapshot(hit)
        else:
            category, path, method, tags = hint or "unclassified", [], "pending", []
            result = router.route(text, description, hint, errands=False if kind in ("task", "routine") else None)
            if result is not None:
                routed = result.snapshot()
                if result.is_errand:
                    category, method = ERRAND, "errand"
                elif result.confident:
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
                    catalog_revision=taxonomy.revision(), assigned_category=category, hint=hint, input_title=title,
                    input_description=description, **routed)
    decision["kind"] = "errand" if category == ERRAND else "task"
    if kind:
        decision["kind_source"] = "owner"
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
    text, inferred = activity(title, description)
    schedule = dict(inferred.routine.model_dump(), phrase=inferred.phrase) if inferred else None
    hit = taxonomy.match(text, description, hint, errands=router.errands_enabled())
    if hit is not None:
        # A known everyday activity: tagged with confidence 1.0, or filed as an errand, no model.
        method, items, auto = "catalog", hit.items(), not hit.is_errand
        kind = "errand" if hit.is_errand else "task"
        extra = dict(source="catalog", catalog=hit.snapshot())
    else:
        method = "pending"
        result = router.route(text, description, hint)
        if result is None:
            return dict(method=method, auto=False, gate=gate, kind="task", schedule=schedule, suggestions=[])
        method, auto, kind = result.method, result.confident, result.kind
        items = [dict(item) for item in (*result.paths, *result.suggested_secondary)]
        extra = {key: value for key, value in (("abstain_reason", result.abstain_reason),
                                                ("hint_conflict", result.hint_conflict),
                                                ("errand", result.errand if result.is_errand else None),
                                                ("compound", result.compound)) if value}
    # The Dharma kind capture would store: an errand stays an errand even with a schedule.
    extra["kind"] = "errand" if kind == "errand" else ("routine" if schedule else "task")
    extra["schedule"] = schedule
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


def create(task, assigned, creator, *, cursor=None, reporter=None):
    rule = task.routine
    kind = getattr(task, "kind", None)
    kind = None if kind in (None, "auto") else kind
    if kind == "errand" and task.tag_id is not None:
        raise ValueError("An errand has no Soul Tree tag: choose a tag or the errand kind, not both")
    inferred = None
    if not rule and not task.is_recurring and not task.recurrence_pattern and task.due_date is None and kind != "task":
        _, inferred = activity(task.title, task.description)
        rule = inferred.routine if inferred else None
    if kind == "routine" and not (rule or task.is_recurring):
        raise ValueError("A routine needs a schedule: say how often (\"3x a week\", \"every day\") or pass one")
    verification = dokim_rules.validate_task_verification(getattr(task, "verification", None))
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute(LOCK)
        category, decision = selection(cur, task.title, task.description, task.category, task.tag_id, kind)
        if inferred:
            decision["schedule_inferred"] = dict(inferred.routine.model_dump(), phrase=inferred.phrase)
        cur.execute("""INSERT INTO tasks(title,description,category,priority,due_date,is_recurring,routine,
                       recurrence_pattern,assigned_to,created_by,classification,verification)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       RETURNING *""", (task.title,task.description,category,task.priority,task.due_date,
                       bool(rule) or task.is_recurring, Json(rule.model_dump()) if rule else None,
                       rule.pattern() if rule else task.recurrence_pattern, assigned,creator,Json(decision),
                       Json(verification) if verification is not None else None))
        row = dict(cur.fetchone())
        recorded = rule_versions.record_task(
            cur, row["id"], verification, owner_id=int(assigned or 1), reporter=reporter,
        )
        if recorded is not None and recorded.get("spec") is not None:
            row["verification_version"] = int(recorded["version"])
        for tag in decision_tags(decision):
            cur.execute("INSERT INTO task_tags(task_id,tag_id) VALUES (%s,%s)", (row["id"], tag))
        if decision["method"] == "manual":
            router.record_feedback(cur, row["id"], None, kind="manual", corrected_tag_ids=decision_tags(decision),
                                   corrected_category=ERRAND if category == ERRAND else None)
        return row


def edit(task_id, changes, owner=None, *, cursor=None, reporter=None):
    values = changes.copy()
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute(LOCK)
        cur.execute("SELECT * FROM tasks WHERE id=%s FOR UPDATE", (task_id,))
        task = cur.fetchone()
        if not task or (owner and (not task["is_active"] or task["assigned_to"] not in (None, owner))):
            return None
        kind = values.pop("kind", None)
        if kind not in (None, *KINDS):
            raise ValueError(f"Kind must be one of {', '.join(KINDS)}")
        if "routine" in values:
            rule = values["routine"]
            values.update(routine=Json(rule.model_dump()) if rule else None, is_recurring=bool(rule),
                          recurrence_pattern=rule.pattern() if rule else None)
        elif task["routine"] and {"recurrence_pattern","is_recurring"}.intersection(values):
            raise ValueError("Edit this task's routine to change its schedule")
        if kind == "routine" and not values.get("is_recurring", task["routine"] or task["is_recurring"]):
            raise ValueError("A routine needs a schedule: pass one with the kind")
        refiled = False  # the kind change below already set category, tags and feedback
        if kind == "errand":
            if values.get("tag_id") is not None:
                raise ValueError("An errand has no Soul Tree tag: choose a tag or the errand kind, not both")
            values.pop("tag_id", None)
            values.pop("category", None)
            if task["category"] != ERRAND:
                previous = task["classification"]
                _, decision = selection(cur, values.get("title", task["title"]),
                                        values.get("description", task["description"]), None, None, "errand")
                values.update(category=ERRAND, classification=Json(decision))
                cur.execute("DELETE FROM task_tags WHERE task_id=%s", (task_id,))
                automatic = bool(previous) and previous.get("method") not in (None, "manual")
                was_errand = bool(previous) and previous.get("kind") == "errand"
                router.record_feedback(cur, task_id, previous, corrected_category=ERRAND,
                                       kind="confirmation" if was_errand else ("correction" if automatic else "manual"))
                router.teach_errand(values.get("title", task["title"]), values.get("description", task["description"]))
                refiled = True
        elif kind in ("task", "routine") and task["category"] == ERRAND and "tag_id" not in values \
                and values.get("category") in (None, ERRAND):
            # Back to growth: classify again, never as an errand. Weak routes wait as suggestions.
            values.pop("category", None)
            title, description = values.get("title", task["title"]), values.get("description", task["description"])
            category, decision = selection(cur, title, description, None, None, kind)
            decision["kind_source"] = "owner"
            values.update(category=category, classification=Json(decision))
            for tag in decision_tags(decision):
                cur.execute("INSERT INTO task_tags(task_id,tag_id) VALUES (%s,%s) ON CONFLICT DO NOTHING", (task_id, tag))
            refiled = True
        if refiled:
            pass
        elif "tag_id" in values:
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
        if "verification" in values:
            validated_ver = dokim_rules.validate_task_verification(values["verification"])
            rule_versions.record_task(
                cur, task_id, validated_ver, owner_id=int(task["assigned_to"] or 1), reporter=reporter,
            )
            values["verification"] = Json(validated_ver) if validated_ver is not None else None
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
