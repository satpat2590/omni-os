"""Soul Tree nodes with two homes, as the app shows them (OMNI-506).

Yoga is one node. It sits in Physical and names a second home in Mental (``also_in`` in the tree), so a
task on it links both and its points are split between them. This module says, for each tag, which home
is its second one, and describes a task's links with the chosen node first.
"""
from collections import defaultdict
from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional

from utils import router, taxonomy
from utils.db import db


class Home(NamedTuple):
    tag_id: Optional[int]       # the second home's tag, when it is in the database
    category: str
    path: List[str]
    declared_by: Optional[int]  # the tag whose node names the home: Yoga, for every style of yoga


def second_homes(tags: Iterable[Dict], path_of: Callable[[int], List[str]]) -> Dict[int, Home]:
    """{tag id: its second home}, for the tags that have one."""
    tree = router.tree_view() if taxonomy.second_homes_enabled() else None
    if tree is None:
        return {}
    ids = {(tag.get("category"), tuple(path_of(tag["id"]))): tag["id"] for tag in tags}
    found = {}
    for (category, path), tag_id in ids.items():
        node = tree.find_by_path(str(category), list(path))
        home = tree.second_home(node.id) if node is not None else None
        if home is not None:
            source = tree.second_home_source(node.id)
            found[tag_id] = Home(ids.get((home.category, tuple(home.path))), home.category, list(home.path),
                                 ids.get((source.category, tuple(source.path))))
    return found


def describe(task: Dict, paths: List[Dict[str, Any]], tree=None) -> List[Dict[str, Any]]:
    """A task's Soul Tree links, the chosen node first, with that node's second home.

    ``second_home`` on the first link names the other place the node belongs to, and ``linked`` says
    whether this task counts there too. It is null for a node with one home.
    """
    chosen = (task.get("classification") or {}).get("tag_id")
    ordered = sorted(paths, key=lambda p: (p["tag_id"] != chosen, p["category"] != task.get("category"), p["tag_id"]))
    if ordered:
        first = ordered[0]
        home = router.second_home(first["category"], first["path"], tree=tree)
        ordered[0] = dict(first, second_home=None if home is None else dict(
            category=home.category, path=list(home.path),
            linked=any(p["category"] == home.category and list(p["path"]) == list(home.path) for p in ordered[1:])))
    return ordered


def add_task_paths(tasks: List[Dict]) -> List[Dict]:
    """Set ``soul_tree_paths`` on each task from its links to the active Soul Tree."""
    if not tasks:
        return tasks
    active = taxonomy.active_tree_identity()[0]
    # to_jsonb: tree_id is missing before migration 035.
    rows = db.query(
        """WITH RECURSIVE up AS (
               SELECT l.task_id, l.tag_id, g.category, g.parent_tag_id, ARRAY[g.name::text] AS path
                 FROM public.task_tags l JOIN public.tags g ON g.id = l.tag_id
                WHERE l.task_id = ANY(%s) AND COALESCE(to_jsonb(l)->>'tree_id', %s) = %s
                  AND COALESCE(to_jsonb(g)->>'tree_id', %s) = %s
               UNION ALL
               SELECT up.task_id, up.tag_id, up.category, p.parent_tag_id, p.name::text || up.path
                 FROM up JOIN public.tags p ON p.id = up.parent_tag_id)
           SELECT task_id, tag_id, category, path FROM up WHERE parent_tag_id IS NULL""",
        ([task["id"] for task in tasks], active, active, active, active),
    )
    links = defaultdict(list)
    for row in rows:
        links[row["task_id"]].append({key: row[key] for key in ("tag_id", "category", "path")})
    tree = router.tree_view() if links else None
    for task in tasks:
        task["soul_tree_paths"] = describe(task, links[task["id"]], tree)
    return tasks


def add_categories(completions: List[Dict]) -> List[Dict]:
    """Set ``task_categories`` on each completion: every category its points go to now, its own first."""
    from utils.dharma import fetch_category_shares

    ids = sorted({row["task_id"] for row in completions if row.get("task_id") is not None})
    tasks = db.query("SELECT id, category FROM public.tasks WHERE id = ANY(%s)", (ids,)) if ids else []
    shares = fetch_category_shares(tasks) if tasks else {}
    own = {task["id"]: task["category"] for task in tasks}
    for row in completions:
        found = shares.get(row["task_id"]) or ([row["task_category"]] if row.get("task_category") else [])
        row["task_categories"] = sorted(found, key=lambda c: (c != own.get(row["task_id"]), c))
    return completions
