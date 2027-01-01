"""Dharma applies Odin decisions, manual choices and scoring rules under a write lock."""
from contextlib import nullcontext
from difflib import SequenceMatcher
import re

from psycopg2 import sql
from psycopg2.extras import Json
from .db import db

from . import cadence, dokim_rules, router, rule_versions, taxonomy
from .classifiers.identity import classification_fingerprint

LOCK = "LOCK TABLE tags IN SHARE ROW EXCLUSIVE MODE"
ERRAND = "errand"  # the category an errand is stored under (see migration 008)
KINDS = ("task", "routine", "errand")
RECLASSIFY_ACTIONS = ("set", "clear", "resuggest", "accept")
UNCLASSIFIED = "unclassified"
ERRAND_ROUTINE_VERIFICATION = (
    "An errand routine has no Dokim verification: clear verification, or file it as growth"
)
# How each classification_feedback kind reads in a task's history.
HISTORY_METHOD = {"resuggest": "auto", "confirmation": "accepted", "correction": "manual", "manual": "manual",
                  "category": "manual", "cleared": "manual"}


def task_kind(row):
    """task, routine or errand, for a task row (the database derives the same as `tasks.kind`)."""
    if not row:
        return None
    if row.get("category") == ERRAND:
        return "errand"
    return "routine" if row.get("routine") or row.get("is_recurring") else "task"


def refuse_errand_routine_verification(*, errand, routine, verification):
    """Errands earn no points; a scheduled errand with a Dokim rule is refused."""
    if errand and routine and verification is not None:
        raise ValueError(ERRAND_ROUTINE_VERIFICATION)


def normalized(text):
    return " ".join(re.findall(r"\w+", text.casefold()))


def resolve_tag(cur, category, path):
    # Catalog nodes can move. Anchor at the deepest label that still
    # identifies one catalog path and one tag in this category (scoped to active tree_id when migrated).
    has_tree_cols = router._tags_has_tree_columns(cur)
    active_tid = taxonomy.active_tree_identity()[0] if has_tree_cols else None
    if has_tree_cols:
        cur.execute(
            "SELECT id,name FROM tags WHERE tree_id=%s AND category=%s AND retired_at IS NULL",
            (active_tid, category),
        )
    else:
        cur.execute("SELECT id,name FROM tags WHERE category=%s", (category,))
    ids_by_name = {}
    for row in cur.fetchall():
        ids_by_name.setdefault(normalized(row["name"]), []).append(row["id"])
    catalog = taxonomy.catalog_paths().get(category, {})
    parent = None
    remaining = path
    slug_parts = [category.strip().lower()]
    for depth in range(len(path), 0, -1):
        prefix = tuple(path[:depth])
        if prefix not in catalog:
            continue
        name = prefix[-1]
        ids = ids_by_name.get(normalized(name), [])
        if len(ids) == 1 and sum(p[-1] == name for p in catalog) == 1:
            parent = ids[0]
            remaining = path[depth:]
            for seg in prefix:
                seg_slug = re.sub(r"[^a-z0-9]+", "-", str(seg).strip().lower()).strip("-")
                if seg_slug:
                    slug_parts.append(seg_slug)
            break
    for name in remaining:
        seg_slug = re.sub(r"[^a-z0-9]+", "-", str(name).strip().lower()).strip("-")
        if seg_slug:
            slug_parts.append(seg_slug)
        node_id = "/".join(slug_parts) if len(slug_parts) >= 2 else None
        if has_tree_cols:
            cur.execute(
                "SELECT id,name FROM tags WHERE tree_id=%s AND category=%s "
                "AND parent_tag_id IS NOT DISTINCT FROM %s AND retired_at IS NULL ORDER BY id",
                (active_tid, category, parent),
            )
        else:
            cur.execute(
                "SELECT id,name FROM tags WHERE category=%s AND parent_tag_id IS NOT DISTINCT FROM %s ORDER BY id",
                (category, parent),
            )
        candidates = cur.fetchall()
        target = normalized(name)
        matches = [(SequenceMatcher(None, target, normalized(row["name"])).ratio(), -row["id"]) for row in candidates]
        if matches and max(matches)[0] >= 0.92:
            parent = -max(matches)[1]
        else:
            if has_tree_cols:
                cur.execute(
                    "INSERT INTO tags(name,category,parent_tag_id,auto_created,tree_id,node_id) "
                    "VALUES (%s,%s,%s,true,%s,%s) RETURNING id",
                    (name, category, parent, active_tid, node_id),
                )
            else:
                cur.execute(
                    "INSERT INTO tags(name,category,parent_tag_id,auto_created) VALUES (%s,%s,%s,true) RETURNING id",
                    (name, category, parent),
                )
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


def tree_node_id(category, path):
    """The active Soul Tree node id for a category and display path, when that node exists."""
    if not path:
        return None
    try:
        from .classifiers import SoulTreeView
        node = SoulTreeView.load_default().find_by_path(str(category), list(path))
    except Exception:
        return None
    return node.id if node is not None else None


def selection(cur, title, description, hint, tag_id, kind=None, second_home=None):
    """(category, decision) for a task. ``kind`` is the owner's choice: errand, task/routine, or None.

    A node the owner picks (``tag_id``) brings its second home with it, as it does when Atma picks
    the node. ``second_home=False`` links the picked node alone, and the decision remembers that.

    An errand links no tags and is stored under the ``errand`` category. ``task``/``routine`` tells
    the router this is growth, so it never files the task as an errand.
    """
    routed = {}
    node_id = None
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
            node_id = hit.paths[0].node_id if hit.paths else None
        else:
            category, path, method, tags = hint or "unclassified", [], "pending", []
            result = router.route(text, description, hint, errands=False if kind in ("task", "routine") else None)
            if result is not None:
                routed = result.snapshot()
                if result.is_errand:
                    category, method = ERRAND, "errand"
                elif result.confident:
                    category, path, method = (
                        result.paths[0]["category"],
                        result.paths[0]["path"],
                        result.method or "hierarchical",
                    )
                    tags = []
                    for item in result.paths:
                        tag = router.resolve_tree_tag(cur, item["category"], item["path"])
                        item["tag_id"] = tag
                        if tag not in tags:
                            tags.append(tag)
                    node_id = result.paths[0].get("node_id")
    else:
        category, path = router.tag_path(cur, tag_id)
        if not category:
            raise ValueError("The selected tag no longer exists")
        method, tags = "manual", [tag_id]
        node_id = tree_node_id(category, path)
        home = router.second_home(category, path)
        if home is None and second_home:
            raise ValueError("This Soul Tree node has no second home")
        if home is not None and second_home is False:
            routed = dict(second_home=False)
        elif home is not None:
            tags.append(router.resolve_tree_tag(cur, home.category, list(home.path)))
    decision = dict(method=method, tag_id=tags[0] if tags else None, node_id=node_id, path=path, policy_version=2,
                    catalog_revision=taxonomy.revision(), assigned_category=category, hint=hint, input_title=title,
                    input_description=description, **routed)
    try:
        from .classifiers import SoulTreeView
        tree = SoulTreeView.load_default()
    except Exception:
        tree = None
    decision.update(classification_fingerprint(tree))
    decision["kind"] = "errand" if category == ERRAND else "task"
    if kind:
        decision["kind_source"] = "owner"
    if len(tags) > 1:
        decision["tag_ids"] = tags
    return category, decision


def _task_tags_has_tree_columns(cur) -> bool:
    cur.execute(
        "SELECT COUNT(*) AS n FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'task_tags' "
        "AND column_name IN ('tree_id', 'tree_version', 'tree_content_hash', 'node_id')"
    )
    row = cur.fetchone()
    return int(row["n"] if isinstance(row, dict) else row[0]) == 4


def _insert_task_tag(cur, task_id, tag_id, decision=None, *, ignore_conflicts: bool = False):
    conflict = " ON CONFLICT DO NOTHING" if ignore_conflicts else ""
    if _task_tags_has_tree_columns(cur):
        active_tid, active_tver = taxonomy.active_tree_identity()
        tree_content_hash = (decision or {}).get("tree_content_hash")
        cur.execute("SELECT tree_id, node_id FROM public.tags WHERE id = %s", (tag_id,))
        tag_row = cur.fetchone()
        tag_tree_id = (tag_row["tree_id"] if tag_row and tag_row.get("tree_id") else active_tid)
        tag_node_id = (tag_row["node_id"] if tag_row and tag_row.get("node_id") else (decision or {}).get("node_id"))
        cur.execute(
            f"INSERT INTO public.task_tags(task_id, tag_id, tree_id, tree_version, tree_content_hash, node_id) "
            f"VALUES (%s, %s, %s, %s, %s, %s){conflict}",
            (task_id, tag_id, tag_tree_id, active_tver or None, tree_content_hash, tag_node_id),
        )
    else:
        cur.execute(f"INSERT INTO task_tags(task_id,tag_id) VALUES (%s,%s){conflict}", (task_id, tag_id))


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


def accept_suggestion(task_id, owner=None, index=0, *, cursor=None, actor=None):
    """Link one of a pending task's suggested paths, recorded as the owner's confirmation.

    Works on an archived task too: accepting a suggestion only changes its classification.
    """
    return reclassify(task_id, "accept", index=index, owner=owner, cursor=cursor, actor=actor)


def create(task, assigned, creator, *, cursor=None, reporter=None):
    rule = task.routine
    if task.scheduled_on and (task.due_date or rule or task.is_recurring):
        raise ValueError("Choose an untimed date, a timed deadline or a routine")
    kind = getattr(task, "kind", None)
    kind = None if kind in (None, "auto") else kind
    if kind == "errand" and task.tag_id is not None:
        raise ValueError("An errand has no Soul Tree tag: choose a tag or the errand kind, not both")
    inferred = None
    if not rule and not task.is_recurring and not task.recurrence_pattern and task.due_date is None and task.scheduled_on is None and kind != "task":
        _, inferred = activity(task.title, task.description)
        rule = inferred.routine if inferred else None
    if kind == "routine" and not (rule or task.is_recurring):
        raise ValueError("A routine needs a schedule: say how often (\"3x a week\", \"every day\") or pass one")
    verification = dokim_rules.validate_task_verification(getattr(task, "verification", None))
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute(LOCK)
        category, decision = selection(cur, task.title, task.description, task.category, task.tag_id, kind)
        refuse_errand_routine_verification(
            errand=category == ERRAND or kind == "errand",
            routine=bool(rule) or task.is_recurring,
            verification=verification,
        )
        if inferred:
            decision["schedule_inferred"] = dict(inferred.routine.model_dump(), phrase=inferred.phrase)
        cur.execute("""INSERT INTO tasks(title,description,category,priority,due_date,scheduled_on,is_recurring,routine,
                       recurrence_pattern,assigned_to,created_by,classification,verification)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       RETURNING *""", (task.title,task.description,category,task.priority,task.due_date,task.scheduled_on,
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
            _insert_task_tag(cur, row["id"], tag, decision)
        if decision["method"] == "manual":
            router.record_feedback(cur, row["id"], None, kind="manual", corrected_tag_ids=decision_tags(decision),
                                   corrected_category=ERRAND if category == ERRAND else None, actor=reporter)
        return row


def linked_tags(cur, task_id):
    """The tag ids a task links now."""
    cur.execute("SELECT tag_id FROM task_tags WHERE task_id=%s ORDER BY tag_id", (task_id,))
    return [row["tag_id"] for row in cur.fetchall()]


def _words(text):
    """Text as an edit compares it: a blank or missing description is the same as none."""
    return (text or "").strip()


def growth_kind(task):
    """The kind to classify a growth task as again, so a re-suggestion never files it as an errand."""
    return "routine" if task.get("routine") or task.get("is_recurring") else "task"


def automatic(task):
    """Whether Atma chose this task's node (and may choose again): not the owner, not an errand."""
    decision = task.get("classification")
    return bool(decision) and decision.get("method") not in ("manual", "errand") and task_kind(task) != "errand"


def owner_feedback_kind(cur, previous, decision):
    """confirmation, correction or manual: how the owner's chosen tags compare with what Atma predicted."""
    automatic_before = bool(previous) and previous.get("method") not in (None, "manual")
    predicted = decision_tags(previous) if automatic_before else []
    # A pending task links no tags, but its suggestion is still a prediction: choosing
    # one of the suggested paths confirms it rather than correcting it.
    suggested = [] if predicted or not automatic_before else [
        tag for tag in (router.find_tree_tag(cur, item["category"], item["path"])
                        for item in suggested_paths(previous)) if tag]
    # The owner picks one node; its second home comes with it and is not a disagreement.
    chosen = set(decision_tags(decision))
    picked = {decision["tag_id"]} if decision.get("tag_id") else set()
    if (predicted and set(predicted) in (chosen, picked)) or (picked and picked <= set(suggested)):
        return "confirmation"
    return "correction" if automatic_before else "manual"


def _refile(cur, task, tag_id, *, title, description, hint=None, kind=None, actor=None, second_home=None):
    """Replace a task's Soul Tree link and record the change in its history.

    ``tag_id`` is the owner's choice; None asks Atma to classify the task again (``kind`` keeps a
    growth task growth). Saving the same node again keeps an earlier choice to leave out its second
    home, unless ``second_home`` says otherwise. Returns the ``category`` and ``classification`` to write to the task.
    """
    previous = task["classification"]
    before = linked_tags(cur, task["id"])
    if second_home is None and tag_id is not None and previous and previous.get("tag_id") == tag_id:
        second_home = previous.get("second_home")
    category, decision = selection(cur, title, description, hint, tag_id, kind, second_home)
    if tag_id is None and kind and not (previous or {}).get("kind_source"):
        decision.pop("kind_source", None)  # Atma kept the kind; the owner did not choose it
    for key in ("kind_source", "schedule_inferred"):
        if previous and key in previous:
            decision.setdefault(key, previous[key])
    cur.execute("DELETE FROM task_tags WHERE task_id=%s", (task["id"],))
    for tag in decision_tags(decision):
        _insert_task_tag(cur, task["id"], tag, decision)
    tags = decision_tags(decision)
    feedback = owner_feedback_kind(cur, previous, decision) if decision["method"] == "manual" else "resuggest"
    router.record_feedback(cur, task["id"], previous, kind=feedback, corrected_tag_ids=tags,
                           corrected_category=None if tags else category, actor=actor, previous_tag_ids=before)
    return dict(category=category, classification=Json(decision))


def reclassify(task_id, action, *, tag_id=None, index=0, owner=None, cursor=None, actor=None, second_home=None):
    """Set, clear or re-suggest a task's Soul Tree node. Archived tasks too, without unarchiving them.

    ``set`` links ``tag_id`` and its second home, if the node has one (``second_home=False`` leaves
    that out for this task, True puts it back); ``clear`` unlinks every tag and files the task as unclassified;
    ``resuggest`` asks Atma to classify the current title and description again; ``accept`` links
    the pending suggestion at ``index``. Each records a classification_feedback row with ``actor``
    and the tags linked before. The task's points follow it: credit reads its current tags.

    ``set`` on an errand files it as growth under that tag: the owner chose a node for it.
    ``clear`` and ``resuggest`` are history, not labels, and they supersede the task's earlier
    owner label for training: asking Atma again means the owner's earlier choice no longer stands.
    Returns None when the task is missing or ``owner`` doesn't own it.
    """
    if action not in RECLASSIFY_ACTIONS:
        raise ValueError(f"Action must be one of {', '.join(RECLASSIFY_ACTIONS)}")
    if (action == "set") != (tag_id is not None):
        raise ValueError("Pass tag_id with set, and only with set")
    if second_home is not None and action != "set":
        raise ValueError("Pass second_home only with set")
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute(LOCK)
        cur.execute("SELECT * FROM tasks WHERE id=%s FOR UPDATE", (task_id,))
        task = cur.fetchone()
        if not task or (owner and task["assigned_to"] not in (None, owner)):
            return None
        if action in ("clear", "resuggest") and task_kind(task) == "errand":
            raise ValueError("An errand has no Soul Tree node. Refile it as a task to classify it.")
        text = dict(title=task["title"], description=task["description"], actor=actor)
        if action == "accept":
            options = suggested_paths(task["classification"])
            if decision_tags(task["classification"]) or not 0 <= index < len(options):
                raise ValueError("This task has no suggestion to accept.")
            item = options[index]
            if not router.tree_has_path(item["category"], item["path"]):
                raise ValueError("This suggestion is no longer in the Soul Tree. Request a new suggestion.")
            values = _refile(cur, task, router.resolve_tree_tag(cur, item["category"], list(item["path"])), **text)
        elif action == "set":
            values = _refile(cur, task, tag_id, second_home=second_home, **text)
        elif action == "resuggest":
            values = _refile(cur, task, None, kind=growth_kind(task), **text)
        else:
            previous = task["classification"]
            before = linked_tags(cur, task_id)
            decision = dict(method="manual", tag_id=None, node_id=None, path=[], policy_version=2,
                            catalog_revision=taxonomy.revision(), assigned_category=UNCLASSIFIED, hint=None,
                            input_title=task["title"], input_description=task["description"], kind="task",
                            cleared=True)
            for key in ("kind_source", "schedule_inferred"):
                if previous and key in previous:
                    decision[key] = previous[key]
            cur.execute("DELETE FROM task_tags WHERE task_id=%s", (task_id,))
            router.record_feedback(cur, task_id, previous, kind="cleared", corrected_category=UNCLASSIFIED,
                                   actor=actor, previous_tag_ids=before)
            values = dict(category=UNCLASSIFIED, classification=Json(decision))
        cur.execute("UPDATE tasks SET category=%s, classification=%s WHERE id=%s RETURNING *",
                    (values["category"], values["classification"], task_id))
        return cur.fetchone()


def history(cur, task_id):
    """A task's classification changes, oldest first: who, when, method, the node before and after."""
    cur.execute("""SELECT id,kind,actor,source,created_at,corrected_category,corrected_paths,previous_paths
                   FROM classification_feedback WHERE task_id=%s ORDER BY created_at,id""", (task_id,))
    return [dict(row, method=HISTORY_METHOD.get(row["kind"], "manual")) for row in cur.fetchall()]


def edit(task_id, changes, owner=None, *, cursor=None, reporter=None):
    values = changes.copy()
    with (nullcontext(cursor) if cursor is not None else db.cursor()) as cur:
        cur.execute(LOCK)
        cur.execute("SELECT * FROM tasks WHERE id=%s FOR UPDATE", (task_id,))
        task = cur.fetchone()
        # Archived tasks stay editable (CLI already did). Classification still goes through
        # _refile / reclassify; completing or checking in an archived task is a separate refusal.
        if not task or (owner and task["assigned_to"] not in (None, owner)):
            return None
        if (values.get("scheduled_on", task["scheduled_on"])
                and (values.get("due_date", task["due_date"]) or values.get("routine", task["routine"])
                     or values.get("is_recurring", task["is_recurring"]) and "routine" not in values)):
            raise ValueError("Choose an untimed date, a timed deadline or a routine")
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
                before = linked_tags(cur, task_id)
                cur.execute("DELETE FROM task_tags WHERE task_id=%s", (task_id,))
                predicted = bool(previous) and previous.get("method") not in (None, "manual")
                was_errand = bool(previous) and previous.get("kind") == "errand"
                router.record_feedback(cur, task_id, previous, corrected_category=ERRAND,
                                       kind="confirmation" if was_errand else ("correction" if predicted else "manual"),
                                       actor=reporter, previous_tag_ids=before)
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
                _insert_task_tag(cur, task_id, tag, decision, ignore_conflicts=True)
            refiled = True
        if refiled:
            pass
        elif "tag_id" in values:
            values.update(_refile(cur, task, values.pop("tag_id"), title=values.get("title", task["title"]),
                                  description=values.get("description", task["description"]),
                                  hint=values.get("category"), actor=reporter))
        elif "category" in values:
            if values["category"] != task["category"] and task["classification"]:
                router.record_feedback(cur, task_id, task["classification"], kind="category",
                                       corrected_category=values["category"], actor=reporter,
                                       previous_tag_ids=linked_tags(cur, task_id))
                if "classification" not in values:
                    # The owner chose the root: the snapshot is theirs now, so a later edit of the
                    # words never re-suggests over it, and it names no tag it no longer links.
                    owned = {key: value for key, value in task["classification"].items() if key != "tag_ids"}
                    values["classification"] = Json(dict(owned, method="manual", tag_id=None, node_id=None, path=[],
                                                         assigned_category=values["category"]))
            cur.execute("""DELETE FROM task_tags l USING tags t WHERE l.tag_id=t.id AND l.task_id=%s
                           AND t.category IS DISTINCT FROM %s""", (task_id, values["category"]))
        elif automatic(task) and any(key in values and _words(values[key]) != _words(task[key])
                                     for key in ("title", "description")):
            # New words, new suggestion: a node Atma chose follows the edit. An owner's choice stays.
            values.update(_refile(cur, task, None, title=values.get("title", task["title"]),
                                  description=values.get("description", task["description"]),
                                  kind=growth_kind(task), actor=reporter))
        if "verification" in values:
            validated_ver = dokim_rules.validate_task_verification(values["verification"])
            rule_versions.record_task(
                cur, task_id, validated_ver, owner_id=int(task["assigned_to"] or 1), reporter=reporter,
            )
            values["verification"] = Json(validated_ver) if validated_ver is not None else None
        next_category = values.get("category", task["category"])
        if isinstance(next_category, Json):
            next_category = task["category"]
        next_routine = values["routine"] if "routine" in values else task["routine"]
        next_recurring = values.get("is_recurring", task["is_recurring"])
        next_verification = values["verification"] if "verification" in values else task.get("verification")
        if isinstance(next_verification, Json):
            next_verification = next_verification.adapted
        refuse_errand_routine_verification(
            errand=next_category == ERRAND or kind == "errand",
            routine=bool(next_routine) or bool(next_recurring),
            verification=next_verification,
        )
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
