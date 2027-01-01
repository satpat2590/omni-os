"""Soul Tree point rollups and node detail, read from Dharma's tasks and completions."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Dict, List, Optional

from utils import governance, homes, router, routines
from utils.db import db
from utils.dharma import (
    DEFAULT_CATEGORIES,
    SELF_REPORT,
    VALID_CREDIT_FILTERS,
    CreditFilter,
    _completion_connection_name,
    _effective_points,
    _iso_utc,
    _normalize_credit_state,
    _task_credit_mode,
    category_shares,
    due_sort_key,
    fetch_category_shares,
    parse_datetime,
)


def _round_pts(value: float):
    rounded = round(float(value), 2)
    return int(rounded) if rounded.is_integer() else rounded


def task_point_totals(tasks: List[Dict], completions: List[Dict]) -> Dict[int, Dict[str, float]]:
    """Point totals per task id: ``booked`` is what its check-ins stored; ``points`` is what the Soul
    Tree counts, which is less while a ``verified_only`` task waits for proof."""
    modes = {task["id"]: _task_credit_mode(task) for task in tasks}
    totals = {task_id: dict(booked=0.0, points=0.0, verified_points=0.0, self_verified_points=0.0,
                            unverified_points=0.0) for task_id in modes}
    for completion in completions:
        total = totals.get(completion["task_id"])
        if total is None:
            continue
        points = float(completion.get("points") or 0)
        state = _normalize_credit_state(completion.get("credit_state"))
        total["booked"] += points
        total["points"] += _effective_points(points, state, "all", modes[completion["task_id"]])
        total[f"{state}_points"] += points
    return totals


def _completion_totals(task_ids: Optional[List[int]] = None) -> List[Dict]:
    """Completions summed per task and credit state, for ``task_ids`` or for every row.

    ``points`` is the sum of the whole numbers stored on the completions. ``earned`` counts the ones
    with positive points (``_completion_earns_points``) and ``completed_at`` is the latest of those.
    """
    where = "" if task_ids is None else " WHERE task_id = ANY(%s)"
    return db.query(
        "SELECT task_id, credit_state, sum(points) AS points,"
        " count(*) FILTER (WHERE points > 0) AS earned,"
        " max(completed_at) FILTER (WHERE points > 0) AS completed_at"
        f" FROM public.task_completions{where} GROUP BY task_id, credit_state",
        () if task_ids is None else (task_ids,),
    )


_CREDIT_FIELDS = ("points", "verified_points", "self_verified_points", "unverified_points")


def _add_credit(into: Dict[str, float], effective: float, raw: float, state: str) -> None:
    """Add one share of a check-in to a set of ``_CREDIT_FIELDS`` totals."""
    into["points"] += effective
    into[f"{state}_points"] += raw


def _rounded(credit: Dict[str, float]) -> Dict:
    return {field: _round_pts(credit[field]) for field in _CREDIT_FIELDS}


def build_skill_tree_payload(
    credit: CreditFilter = "all",
    *,
    owner_id: Optional[int] = None,
    tree_id: Optional[str] = None,
) -> Dict:
    """Build hierarchical Soul Tree point rollups segmented by Dokim credit_state.

    Keeps ``task_completions.points`` immutable ("book credit once") and derives
    ``verified_points``, ``self_verified_points``, ``unverified_points``, and
    ``verified_completions`` per node, category, and root.

    ``completed_tasks`` and ``verified_completions`` count a completion only when
    that completion's stored points are strictly positive (see
    ``_completion_earns_points``). Zero-point check-ins, including errands and
    test tasks, stay out of both counters at the root, on category nodes, and on
    tag nodes. A negative penalty still changes the point totals and does not
    count. ``credit`` does not change these counters.

    Points are split equally between a task's tags, and a category gets the parts of its own tags, so
    it always equals the sum of its nodes plus untagged tasks. A check-in that gives points to two
    categories counts once in each and once at the root.

    A node with a second home carries ``second_home``: where it is, and the points that check-ins on
    this node gave there. The second home carries ``linked``: the nodes that give it points that way.
    Both describe points already counted in the second home's own totals, so never add them up.

    ``credit`` controls effective ``points``:
    - ``all``: all credit states (except tasks with ``verification.credit_mode == 'verified_only'``,
      which contribute 0 effective points until ``credit_state == 'verified'``)
    - ``trusted``: ``verified`` + ``self_verified`` (respecting ``verified_only``)
    - ``verified``: ``verified`` only

    When migration 035 columns exist, filters tags and task links to ``tree_id`` (defaulting to
    the active tree from ``taxonomy.active_tree_identity()``), leaving inactive trees' historical
    links untouched so switching back restores them (OMNI-214).
    """
    if credit not in VALID_CREDIT_FILTERS:
        raise ValueError(f"credit must be one of {VALID_CREDIT_FILTERS}, got {credit!r}")

    from utils import taxonomy

    active_tree_id = (tree_id or taxonomy.active_tree_identity()[0]).strip()
    tags_raw = db.table("tags").select("*").execute().data or []
    has_tree_id = any("tree_id" in tag for tag in tags_raw)
    tags = (
        [tag for tag in tags_raw if (tag.get("tree_id") or "omni-soul-tree") == active_tree_id]
        if has_tree_id
        else tags_raw
    )
    allowed_tag_ids = {tag["id"] for tag in tags}
    if owner_id is not None:
        tasks = db.query(
            "SELECT id, category, verification, is_active FROM public.tasks WHERE assigned_to = %s OR assigned_to IS NULL",
            (int(owner_id),),
        )
        task_ids_allowed = {t["id"] for t in tasks}
        task_tag_rows = (
            db.query("SELECT * FROM public.task_tags WHERE task_id = ANY(%s)", (list(task_ids_allowed),))
            if task_ids_allowed
            else []
        )
        completion_totals = _completion_totals(list(task_ids_allowed)) if task_ids_allowed else []
    else:
        tasks = db.table("tasks").select("id, category, verification, is_active").execute().data or []
        task_tag_rows = db.table("task_tags").select("*").execute().data or []
        completion_totals = _completion_totals()
    all_tagged_task_ids = {row["task_id"] for row in task_tag_rows} if has_tree_id else set()
    if has_tree_id:
        task_tag_rows = [
            row
            for row in task_tag_rows
            if row["tag_id"] in allowed_tag_ids
            and (row.get("tree_id") in (None, active_tree_id))
        ]
        active_tree_task_ids = {row["task_id"] for row in task_tag_rows}
        other_tree_task_ids = all_tagged_task_ids - active_tree_task_ids
    else:
        other_tree_task_ids = set()

    tags_by_id = {tag["id"]: tag for tag in tags}
    children_by_parent = defaultdict(list)
    for tag in tags:
        children_by_parent[tag.get("parent_tag_id")].append(tag)

    shares_by_task = category_shares(
        tasks, [(row["task_id"], tags_by_id[row["tag_id"]].get("category")) for row in task_tag_rows
                if row["tag_id"] in tags_by_id]
    )
    task_credit_mode_by_id = {task["id"]: _task_credit_mode(task) for task in tasks}
    active_task_ids = {task["id"] for task in tasks if task.get("is_active")}
    task_tags_map = defaultdict(list)
    tag_active_tasks = defaultdict(set)
    for row in task_tag_rows:
        tid = row["task_id"]
        tag_id_val = row["tag_id"]
        task_tags_map[tid].append(tag_id_val)
        if tid in active_task_ids:
            tag_active_tasks[tag_id_val].add(tid)

    category_active_tasks = defaultdict(set)
    for task in tasks:
        if task.get("is_active") and task.get("category"):
            category_active_tasks[task["category"]].add(task["id"])

    path_cache: Dict[int, List[str]] = {}

    def get_local_path_parts(tag_id: int) -> List[str]:
        if tag_id in path_cache:
            return path_cache[tag_id]

        parts = []
        current_id = tag_id
        seen = set()
        while current_id and current_id not in seen:
            seen.add(current_id)
            tag = tags_by_id.get(current_id)
            if not tag:
                break
            parts.insert(0, tag["name"])
            current_id = tag.get("parent_tag_id")

        path_cache[tag_id] = parts
        return parts

    home_of = homes.second_homes(tags, get_local_path_parts) if active_tree_id == taxonomy.active_tree_identity()[0].strip() else {}
    # By tag: what its check-ins gave to its second home, and by declaring tag: how many there were.
    home_credit: Dict[int, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    linked_counts = Counter()
    linked_last: Dict[int, datetime] = {}

    task_counts = Counter()
    verified_task_counts = Counter()
    tag_points = defaultdict(float)
    tag_verified_points = defaultdict(float)
    tag_self_verified_points = defaultdict(float)
    tag_unverified_points = defaultdict(float)
    tag_last_completed: Dict[int, datetime] = {}

    category_points = defaultdict(float)
    category_verified_points = defaultdict(float)
    category_self_verified_points = defaultdict(float)
    category_unverified_points = defaultdict(float)
    category_completions = Counter()
    category_verified_completions = Counter()
    category_last_completed: Dict[str, datetime] = {}

    total_completions = 0
    total_verified_completions = 0
    root_last_completed: Optional[datetime] = None

    for total in completion_totals:
        task_id = total["task_id"]
        if task_id in other_tree_task_ids:
            continue
        raw_points = float(total["points"] or 0)
        state = _normalize_credit_state(total["credit_state"])
        task_mode = task_credit_mode_by_id.get(task_id, "standard")
        eff_points = _effective_points(raw_points, state, credit, task_mode)
        # Counters and recency follow book credit. Point totals below are unchanged.
        earned = total["earned"]
        comp_at = parse_datetime(total["completed_at"]) if earned else None

        if earned:
            total_completions += earned
            if state == "verified":
                total_verified_completions += earned
            if comp_at is not None and (root_last_completed is None or comp_at > root_last_completed):
                root_last_completed = comp_at

        for category, share in shares_by_task.get(task_id, {}).items():
            category_points[category] += eff_points * share
            if earned:
                category_completions[category] += earned
                if comp_at is not None and (
                    category not in category_last_completed or comp_at > category_last_completed[category]
                ):
                    category_last_completed[category] = comp_at
            if state == "verified":
                category_verified_points[category] += raw_points * share
                if earned:
                    category_verified_completions[category] += earned
            elif state == "self_verified":
                category_self_verified_points[category] += raw_points * share
            else:
                category_unverified_points[category] += raw_points * share

        tag_ids = task_tags_map.get(task_id, [])
        if not tag_ids:
            continue

        split_eff = eff_points / len(tag_ids)
        split_raw = raw_points / len(tag_ids)
        for tag_id in tag_ids:
            home = home_of.get(tag_id)
            if home is not None and home.tag_id in tag_ids:
                _add_credit(home_credit[tag_id], split_eff, split_raw, state)
                if earned:
                    linked_counts[home.declared_by] += earned
                    last = linked_last.get(home.declared_by)
                    if comp_at is not None and (last is None or comp_at > last):
                        linked_last[home.declared_by] = comp_at
            if earned:
                task_counts[tag_id] += earned
                if comp_at is not None and (
                    tag_id not in tag_last_completed or comp_at > tag_last_completed[tag_id]
                ):
                    tag_last_completed[tag_id] = comp_at
            tag_points[tag_id] += split_eff
            if state == "verified":
                if earned:
                    verified_task_counts[tag_id] += earned
                tag_verified_points[tag_id] += split_raw
            elif state == "self_verified":
                tag_self_verified_points[tag_id] += split_raw
            else:
                tag_unverified_points[tag_id] += split_raw

    linked_by_home: Dict[int, List[Dict]] = defaultdict(list)
    for source_id, home in home_of.items():
        if home.declared_by != source_id or home.tag_id is None:
            continue
        members = [tag_id for tag_id, other in home_of.items() if other.declared_by == source_id]
        credit_sum = defaultdict(float)
        for member in members:
            for field, value in home_credit[member].items():
                credit_sum[field] += value
        active = set().union(*(tag_active_tasks.get(member, set()) for member in members))
        linked_by_home[home.tag_id].append({
            "tag_id": source_id,
            "name": tags_by_id[source_id]["name"],
            "category": tags_by_id[source_id].get("category"),
            "path": "/".join(get_local_path_parts(source_id)),
            **_rounded(credit_sum),
            "completed_tasks": linked_counts[source_id],
            "active_tasks": len(active & tag_active_tasks.get(home.tag_id, set())),
            "last_completed_at": _iso_utc(linked_last.get(source_id)),
        })

    def build_tag_node(tag: Dict):
        tag_id = tag["id"]
        pts = tag_points.get(tag_id, 0.0)
        v_pts = tag_verified_points.get(tag_id, 0.0)
        sv_pts = tag_self_verified_points.get(tag_id, 0.0)
        uv_pts = tag_unverified_points.get(tag_id, 0.0)
        completed = task_counts[tag_id]
        v_completed = verified_task_counts[tag_id]
        subtree_active = set(tag_active_tasks.get(tag_id, ()))
        last_at = tag_last_completed.get(tag_id)
        home = home_of.get(tag_id)
        # What this subtree gave to second homes, by their category.
        given: Dict[str, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
        if home is not None:
            given[home.category].update(home_credit[tag_id])
        children = []

        for child in sorted(children_by_parent.get(tag["id"], []), key=lambda item: item["name"]):
            child_node, child_active, child_last, child_given = build_tag_node(child)
            for home_category, credit_sum in child_given.items():
                for field, value in credit_sum.items():
                    given[home_category][field] += value
            children.append(child_node)
            pts += float(child_node["points"])
            v_pts += float(child_node["verified_points"])
            sv_pts += float(child_node["self_verified_points"])
            uv_pts += float(child_node["unverified_points"])
            completed += child_node["completed_tasks"]
            v_completed += child_node["verified_completions"]
            subtree_active |= child_active
            if child_last is not None and (last_at is None or child_last > last_at):
                last_at = child_last

        node = {
            "tag_id": tag_id,
            "name": tag["name"],
            "category": tag.get("category"),
            "points": _round_pts(pts),
            "verified_points": _round_pts(v_pts),
            "self_verified_points": _round_pts(sv_pts),
            "unverified_points": _round_pts(uv_pts),
            "completed_tasks": completed,
            "verified_completions": v_completed,
            "active_tasks": len(subtree_active),
            "last_completed_at": _iso_utc(last_at),
            "path": "/".join(get_local_path_parts(tag_id)),
            "children": children,
        }
        if home is not None:
            node["second_home"] = {"tag_id": home.tag_id, "category": home.category, "path": home.path,
                                   **_rounded(given[home.category])}
        if linked_by_home.get(tag_id):
            node["linked"] = sorted(linked_by_home[tag_id], key=lambda item: item["name"])
        return node, subtree_active, last_at, given

    root_active_tasks = sum(
        1 for task in tasks if task.get("is_active") and task.get("category") != governance.ERRAND
    )

    root = {
        "name": "All Skills",
        "credit": credit,
        "points": _round_pts(sum(category_points.values())),
        "verified_points": _round_pts(sum(category_verified_points.values())),
        "self_verified_points": _round_pts(sum(category_self_verified_points.values())),
        "unverified_points": _round_pts(sum(category_unverified_points.values())),
        "completed_tasks": total_completions,
        "verified_completions": total_verified_completions,
        "active_tasks": root_active_tasks,
        "last_completed_at": _iso_utc(root_last_completed),
        "children": [],
    }

    available_categories = sorted(
        {tag["category"] for tag in tags if tag.get("category")}
        | {task["category"] for task in tasks if task.get("category")}
    )
    categories = [category for category in DEFAULT_CATEGORIES if category in available_categories] + [
        category for category in available_categories if category not in DEFAULT_CATEGORIES
    ]

    for category in categories:
        cat_active = set(category_active_tasks.get(category, ()))
        cat_last = category_last_completed.get(category)
        category_children = []

        root_tags = sorted(
            [tag for tag in tags if tag.get("category") == category and tag.get("parent_tag_id") is None],
            key=lambda item: item["name"],
        )

        for tag in root_tags:
            tag_node, tag_active, tag_last, _ = build_tag_node(tag)
            category_children.append(tag_node)
            cat_active |= tag_active
            if tag_last is not None and (cat_last is None or tag_last > cat_last):
                cat_last = tag_last

        if cat_last is not None and (root_last_completed is None or cat_last > root_last_completed):
            root_last_completed = cat_last
            root["last_completed_at"] = _iso_utc(root_last_completed)

        category_node = {
            "tag_id": None,
            "name": category.title(),
            "points": _round_pts(category_points.get(category, 0.0)),
            "verified_points": _round_pts(category_verified_points.get(category, 0.0)),
            "self_verified_points": _round_pts(category_self_verified_points.get(category, 0.0)),
            "unverified_points": _round_pts(category_unverified_points.get(category, 0.0)),
            "completed_tasks": category_completions.get(category, 0),
            "verified_completions": category_verified_completions.get(category, 0),
            "active_tasks": len(cat_active),
            "last_completed_at": _iso_utc(cat_last),
            "category": category,
            "children": category_children,
        }

        root["children"].append(category_node)

    return root


def build_skill_tree_node_detail(
    *,
    tag_id: Optional[int] = None,
    category: Optional[str] = None,
    credit: CreditFilter = "all",
    owner_id: Optional[int] = None,
    limit: int = 30,
) -> Optional[Dict]:
    """Build drill-down detail (rollups, active tasks, recent completions) for a tag subtree or category."""
    if credit not in VALID_CREDIT_FILTERS:
        raise ValueError(f"credit must be one of {VALID_CREDIT_FILTERS}, got {credit!r}")
    if (tag_id is None) == (category is None):
        raise ValueError("Provide exactly one of tag_id or category")
    limit = int(limit)
    if limit < 1 or limit > 100:
        raise ValueError("limit must be between 1 and 100")

    tags = db.table("tags").select("*").execute().data or []
    tags_by_id = {tag["id"]: tag for tag in tags}
    children_by_parent = defaultdict(list)
    for tag in tags:
        children_by_parent[tag.get("parent_tag_id")].append(tag)

    def get_tag_path_parts(tid: int) -> List[str]:
        parts = []
        current_id = tid
        seen = set()
        while current_id and current_id not in seen:
            seen.add(current_id)
            t = tags_by_id.get(current_id)
            if not t:
                break
            parts.insert(0, t["name"])
            current_id = t.get("parent_tag_id")
        return parts

    if tag_id is not None:
        root_tag = tags_by_id.get(int(tag_id))
        if root_tag is None:
            return None
        subtree_tag_ids = set()
        stack = [root_tag["id"]]
        while stack:
            current = stack.pop()
            if current in subtree_tag_ids:
                continue
            subtree_tag_ids.add(current)
            for child in children_by_parent.get(current, []):
                stack.append(child["id"])

        node_kind = "tag"
        node_tag_id: Optional[int] = root_tag["id"]
        node_name = root_tag["name"]
        node_category = root_tag.get("category") or ""
        node_path = "/".join(get_tag_path_parts(root_tag["id"]))
        home_of = homes.second_homes(tags, get_tag_path_parts)

        if owner_id is not None:
            matching_tasks = db.query(
                """SELECT DISTINCT t.*
                     FROM public.tasks t
                     JOIN public.task_tags tt ON tt.task_id = t.id
                    WHERE tt.tag_id = ANY(%s)
                      AND (t.assigned_to = %s OR t.assigned_to IS NULL)
                    ORDER BY t.id""",
                (list(subtree_tag_ids), int(owner_id)),
            )
        else:
            matching_tasks = db.query(
                """SELECT DISTINCT t.*
                     FROM public.tasks t
                     JOIN public.task_tags tt ON tt.task_id = t.id
                    WHERE tt.tag_id = ANY(%s)
                    ORDER BY t.id""",
                (list(subtree_tag_ids),),
            )
    else:
        category_key = (category or "").strip().lower()
        if not category_key:
            return None
        subtree_tag_ids = {t["id"] for t in tags if t.get("category") == category_key}
        node_kind = "category"
        node_tag_id = None
        node_name = category_key.title()
        node_category = category_key
        node_path = ""
        home_of = {}

        if owner_id is not None:
            matching_tasks = db.query(
                """SELECT t.*
                     FROM public.tasks t
                    WHERE (t.category = %s OR EXISTS (SELECT 1 FROM public.task_tags tt
                                                       WHERE tt.task_id = t.id AND tt.tag_id = ANY(%s)))
                      AND (t.assigned_to = %s OR t.assigned_to IS NULL)
                    ORDER BY t.id""",
                (category_key, list(subtree_tag_ids), int(owner_id)),
            )
        else:
            matching_tasks = db.query(
                """SELECT t.*
                     FROM public.tasks t
                    WHERE (t.category = %s OR EXISTS (SELECT 1 FROM public.task_tags tt
                                                       WHERE tt.task_id = t.id AND tt.tag_id = ANY(%s)))
                    ORDER BY t.id""",
                (category_key, list(subtree_tag_ids)),
            )

    matching_task_ids = [t["id"] for t in matching_tasks]
    task_credit_mode_by_id = {t["id"]: _task_credit_mode(t) for t in matching_tasks}
    shares_by_task = fetch_category_shares(matching_tasks) if node_kind == "category" else {}

    task_tags_map: Dict[int, List[int]] = defaultdict(list)
    if matching_task_ids:
        all_task_tag_rows = db.query(
            "SELECT task_id, tag_id FROM public.task_tags WHERE task_id = ANY(%s)",
            (matching_task_ids,),
        )
        for row in all_task_tag_rows:
            task_tags_map[row["task_id"]].append(row["tag_id"])

    pts = 0.0
    v_pts = 0.0
    sv_pts = 0.0
    uv_pts = 0.0
    completed_tasks = 0
    verified_completions = 0
    last_completed_at: Optional[datetime] = None
    home = home_of.get(node_tag_id) if node_tag_id is not None else None
    home_credit: Dict[str, float] = defaultdict(float)

    if matching_task_ids:
        for total in _completion_totals(matching_task_ids):
            tid = total["task_id"]
            raw_points = float(total["points"] or 0)
            state = _normalize_credit_state(total["credit_state"])
            task_mode = task_credit_mode_by_id.get(tid, "standard")
            eff_points = _effective_points(raw_points, state, credit, task_mode)
            earned = total["earned"]
            comp_at = parse_datetime(total["completed_at"]) if earned else None

            # ``weight`` is this node's part of the points; ``times`` is how often the check-in counts here.
            if node_kind == "tag":
                all_tids = task_tags_map.get(tid, [])
                times = sum(1 for link_id in all_tids if link_id in subtree_tag_ids)
                weight = times / len(all_tids) if all_tids else 0
            else:
                times, weight = 1, shares_by_task.get(tid, {}).get(category_key, 0)
            if not weight:
                continue
            if home is not None:
                given = sum(1 for link_id in all_tids if link_id in subtree_tag_ids and link_id in home_of
                            and home_of[link_id].category == home.category and home_of[link_id].tag_id in all_tids)
                _add_credit(home_credit, eff_points * given / len(all_tids), raw_points * given / len(all_tids), state)
            pts += eff_points * weight
            if state == "verified":
                v_pts += raw_points * weight
            elif state == "self_verified":
                sv_pts += raw_points * weight
            else:
                uv_pts += raw_points * weight
            if earned:
                completed_tasks += earned * times
                if state == "verified":
                    verified_completions += earned * times
                if comp_at is not None and (last_completed_at is None or comp_at > last_completed_at):
                    last_completed_at = comp_at

    active_rows = [t for t in matching_tasks if t.get("is_active")]
    progress_by_task: Dict[int, Dict] = {}
    scheduled = [t for t in active_rows if t.get("routine")]
    if scheduled:
        now = datetime.now(timezone.utc)
        earliest = min(routines.window(t["routine"], parse_datetime(t["created_at"]), now)[0] for t in scheduled)
        recent_stamps = db.query(
            """SELECT task_id, completed_at FROM public.task_completions
                WHERE task_id = ANY(%s) AND completed_at >= %s AND completed_at <= %s""",
            ([t["id"] for t in scheduled], earliest, now),
        )
        stamps = defaultdict(list)
        for event in recent_stamps:
            stamps[event["task_id"]].append(parse_datetime(event["completed_at"]))
        for t in scheduled:
            progress_by_task[t["id"]] = routines.progress(
                t["routine"], parse_datetime(t["created_at"]), now, stamps[t["id"]]
            )

    active_rows.sort(key=lambda t: (due_sort_key(t), t["id"]))
    tree = router.tree_view() if active_rows else None
    active_summaries = [
        {
            "id": t["id"],
            "title": t["title"],
            "kind": governance.task_kind(t),
            "is_active": bool(t.get("is_active")),
            "due_date": _iso_utc(t.get("due_date")),
            "progress": progress_by_task.get(t["id"]),
            "soul_tree_paths": homes.describe(t, [
                {
                    "tag_id": link_id,
                    "category": tags_by_id[link_id].get("category"),
                    "path": get_tag_path_parts(link_id),
                }
                for link_id in sorted(set(task_tags_map.get(t["id"], [])))
                if link_id in tags_by_id
            ], tree),
        }
        for t in active_rows
    ]

    recent_completions: List[Dict] = []
    if matching_task_ids:
        recent_rows = db.query(
            """SELECT c.id, c.task_id, c.points, c.credit_state, c.completed_at, c.notes,
                      c.source, c.check_in, c.connection_id,
                      COALESCE(c.check_in->'actor'->>'name', conn.name) AS connection_name,
                      t.title AS task_title,
                      a.verdict
                 FROM public.task_completions c
                 LEFT JOIN public.tasks t ON t.id = c.task_id
                 LEFT JOIN public.atma_connections conn ON conn.id = c.connection_id
                 LEFT JOIN LATERAL (
                     SELECT verdict
                       FROM public.dokim_assessments d
                      WHERE d.completion_id = c.id
                      ORDER BY d.created_at DESC, d.id DESC
                      LIMIT 1
                 ) a ON true
                WHERE c.task_id = ANY(%s)
                ORDER BY c.completed_at DESC, c.id DESC
                LIMIT %s""",
            (matching_task_ids, limit),
        )
        for row in recent_rows:
            snap = row.get("check_in") if isinstance(row.get("check_in"), dict) else {}
            recent_completions.append(
                {
                    "id": row["id"],
                    "task_id": row["task_id"],
                    "task_title": snap.get("title") or row.get("task_title") or "Unknown Task",
                    "points": int(row.get("points") or 0),
                    "credit_state": _normalize_credit_state(row.get("credit_state")),
                    "verdict": row.get("verdict"),
                    "completed_at": _iso_utc(row.get("completed_at")),
                    "notes": row.get("notes"),
                    "source": row.get("source") or SELF_REPORT,
                    "connection_name": _completion_connection_name(row),
                }
            )

    return {
        "kind": node_kind,
        "tag_id": node_tag_id,
        "name": node_name,
        "category": node_category,
        "path": node_path,
        "credit": credit,
        "points": _round_pts(pts),
        "verified_points": _round_pts(v_pts),
        "self_verified_points": _round_pts(sv_pts),
        "unverified_points": _round_pts(uv_pts),
        "completed_tasks": completed_tasks,
        "verified_completions": verified_completions,
        "last_completed_at": _iso_utc(last_completed_at),
        "second_home": None if home is None else {
            "tag_id": home.tag_id, "category": home.category, "path": home.path, **_rounded(home_credit)},
        "active_tasks": active_summaries,
        "recent_completions": recent_completions,
    }
