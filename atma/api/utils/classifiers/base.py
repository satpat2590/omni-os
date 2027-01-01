"""Core data models, Soul Tree loader, classifier protocol, and plugin registry."""

from __future__ import annotations

import importlib
import json
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence, runtime_checkable

from utils.taxonomy import activity_key

try:
    import yaml as _yaml
except ImportError:  # pragma: no cover - fallback exercised when PyYAML is absent
    _yaml = None


DEFAULT_TREE_PATH = Path(__file__).resolve().parents[3] / "soul_tree" / "omni_soul_tree.yaml"

DEFAULT_ROOT_DESCRIPTIONS: dict[str, tuple[str, str]] = {
    "physical": (
        "Physical health, exercise, strength, endurance, movement, nutrition, sleep, and medical care.",
        "I intend to improve or maintain my physical body and health.",
    ),
    "mental": (
        "Cognitive growth, computer science, software engineering, mathematics, languages, music, writing, reading, and learning.",
        "I intend to learn, practice a skill, build technical craft, or develop my mind.",
    ),
    "financial": (
        "Personal finance, budgeting, paying bills, saving, investing, taxes, income, and career earnings.",
        "I intend to manage or improve my financial well-being, income, or career finances.",
    ),
    "social": (
        "Relationships, community service, professional networking, and communication skills.",
        "I intend to connect with people, contribute to community, or improve communication.",
    ),
}

# The small built-in tree ``SoulTreeView.from_catalog`` builds when no Soul Tree YAML is
# available, and that classifier unit tests use as a fixed fixture. It predates the v2 Soul Tree and
# is not what capture matches: everyday activities are tagged by the data-driven activity catalog
# (``utils/taxonomy.py``, ``atma/soul_tree/activity_catalog.yaml``).
BUILTIN_TREE: dict[str, dict[tuple[str, ...], tuple[str, ...]]] = {
    "physical": {
        ("Strength Training",): ("Lift weights", "Do strength training"),
        ("Strength Training", "Deadlifts"): ("Do deadlifts",),
        ("Strength Training", "Squats"): ("Do squats", "Do three sets of squats at the gym"),
        ("Strength Training", "Bench Press"): ("Practice bench press",),
        ("Strength Training", "Push-ups"): ("Do push-ups",),
        ("Endurance",): ("Go for a run", "Go swimming", "Go cycling"),
        ("Movement",): ("Go to the gym", "Going to the gym"),
        ("Movement", "Walking"): ("Go for a walk",),
        ("Movement", "Hiking"): ("Go hiking",),
        ("Movement", "Yoga"): ("Practice yoga",),
        ("Movement", "Pilates"): ("Do Pilates",),
        ("Movement", "Stretching"): ("Do stretches",),
        ("Nutrition",): ("Plan healthy meals",),
        ("Health",): ("Schedule a checkup",),
    },
    "mental": {
        ("Computer Science",): ("Practice Python algorithms",),
        ("Computer Science", "Algorithms"): ("Study algorithms",),
        ("Computer Science", "Python"): ("Practice Python",),
        ("Computer Science", "JavaScript"): ("Practice JavaScript",),
        ("Computer Science", "Databases"): ("Study databases",),
        ("Computer Science", "Machine Learning"): ("Study machine learning",),
        ("Music",): ("Study music",),
        ("Music", "Piano"): ("Learn piano", "Practice piano"),
        ("Music", "Guitar"): ("Practice guitar",),
        ("Music", "Violin"): ("Practice violin",),
        ("Music", "Singing"): ("Practice singing",),
        ("Music", "Music Theory"): ("Study music theory",),
        ("Languages",): ("Practice a language", "Practice French and Spanish"),
        ("Languages", "French"): ("Practice French",),
        ("Languages", "Spanish"): ("Practice Spanish",),
        ("Languages", "Japanese"): ("Practice Japanese", "Review hiragana and katakana"),
        ("Languages", "Japanese", "Hiragana"): (
            "Practice hiragana", "Practice hiragana alphabet", "Learn the hiragana alphabet", "Practice ひらがな",
        ),
        ("Languages", "Japanese", "Katakana"): ("Practice katakana", "Practice writing katakana"),
        ("Languages", "Japanese", "Kanji"): ("Practice kanji",),
        ("Writing",): ("Write an essay", "Write a poem"),
        ("Learning",): ("Read a book",),
    },
    "financial": {
        ("Budgeting",): ("Review my budget",),
        ("Bills",): ("Pay rent", "Pay bills"),
        ("Investing",): ("Review my investments",),
        ("Saving",): ("Build an emergency fund",),
        ("Taxes",): ("File my taxes",),
    },
    "social": {
        ("Relationships",): ("Catch up with a friend", "Call mom", "Call dad"),
        ("Community",): ("Volunteer in my community",),
        ("Networking",): ("Attend a networking event",),
        ("Communication",): ("Practice public speaking",),
    },
}


CATALOG_OUTCOMES: dict[str, str] = {
    "Strength Training": "I intend to build muscular strength through resistance exercise.",
    "Deadlifts": "I intend to perform deadlift strength training.",
    "Squats": "I intend to perform squat strength training.",
    "Bench Press": "I intend to perform bench press strength training.",
    "Push-ups": "I intend to perform push-up bodyweight strength exercises.",
    "Endurance": "I intend to do aerobic or cardiovascular endurance exercise.",
    "Movement": "I intend to exercise or move my body.",
    "Walking": "I plan to go for a walk.",
    "Hiking": "I plan to hike a trail.",
    "Yoga": "I intend to practice yoga.",
    "Pilates": "I intend to practice Pilates.",
    "Stretching": "I intend to do stretching exercises.",
    "Nutrition": "I intend to improve the way I eat or plan meals.",
    "Health": "I intend to take care of my medical or general health.",
    "Computer Science": "I intend to study or practice software engineering and computer science.",
    "Algorithms": "I intend to study or solve computer science algorithms and data structures.",
    "Python": "I intend to write, study, or practice Python programming.",
    "JavaScript": "I intend to write, study, or practice JavaScript programming.",
    "Databases": "I intend to study or work with databases and SQL.",
    "Machine Learning": "I intend to study or practice machine learning and AI.",
    "Music": "I intend to study or practice music.",
    "Piano": "I intend to learn or practice playing the piano.",
    "Guitar": "I intend to learn or practice playing the guitar.",
    "Violin": "I intend to learn or practice playing the violin.",
    "Singing": "I intend to practice singing and vocal technique.",
    "Music Theory": "I intend to study music theory, harmony, scales, or notation.",
    "Languages": "I intend to practice or learn a human language.",
    "French": "I intend to study or practice the French language.",
    "Spanish": "I intend to study or practice the Spanish language.",
    "Japanese": "I intend to study or practice the Japanese language.",
    "Hiragana": "I want to learn or practice the Japanese hiragana syllabary.",
    "Katakana": "I want to learn or practice the Japanese katakana syllabary.",
    "Kanji": "I want to learn or practice Japanese kanji characters.",
    "Writing": "I intend to create or edit a piece of writing.",
    "Learning": "I intend to learn something by studying or reading.",
    "Budgeting": "I intend to plan or track my spending and budget.",
    "Bills": "I intend to handle a payment, rent, or billing issue.",
    "Investing": "I intend to manage or research my investments.",
    "Saving": "I intend to save money or build financial reserves.",
    "Taxes": "I intend to prepare or file my taxes.",
    "Relationships": "I intend to spend time with or reconnect with someone close to me.",
    "Community": "I intend to contribute to or volunteer in my community.",
    "Networking": "I intend to develop professional connections.",
    "Communication": "I intend to improve how I communicate or speak publicly.",
}


def slugify(value: str) -> str:
    """Convert a node display name to a canonical lowercase slug segment."""
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    return slug or "node"


def _parse_yaml_scalar(raw: str) -> Any:
    text = raw.strip()
    if not text or text in ("null", "Null", "NULL", "~"):
        return None
    if text in ("true", "True", "TRUE"):
        return True
    if text in ("false", "False", "FALSE"):
        return False
    if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
        if text[0] == "'":
            return text[1:-1].replace("''", "'")
        return bytes(text[1:-1], "utf-8").decode("unicode_escape")
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_parse_yaml_scalar(part) for part in inner.split(",")]
    if text == "{}":
        return {}
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    return text


def _fallback_parse_soul_tree_yaml(text: str) -> dict[str, Any]:
    """Minimal stdlib YAML parser for canonical Soul Tree YAML files (v1 & v2) when PyYAML is unavailable."""
    data: dict[str, Any] = {}
    nodes: list[dict[str, Any]] = []
    in_nodes = False
    in_roots_list = False
    in_shards_list = False
    in_root_descriptions = False
    current_root_desc_key: str | None = None
    current_node: dict[str, Any] | None = None
    current_list_key: str | None = None

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))

        if indent == 0:
            in_nodes = False
            in_roots_list = False
            in_shards_list = False
            in_root_descriptions = False
            current_root_desc_key = None
            current_node = None
            current_list_key = None
            if ":" not in stripped:
                continue
            key, rest = stripped.split(":", 1)
            key = key.strip()
            rest = rest.strip()
            if key == "nodes":
                in_nodes = True
                data["nodes"] = nodes
                if rest == "[]":
                    in_nodes = False
            elif key == "roots":
                if rest:
                    data["roots"] = _parse_yaml_scalar(rest)
                else:
                    data["roots"] = []
                    in_roots_list = True
            elif key == "shards":
                if rest:
                    data["shards"] = _parse_yaml_scalar(rest)
                else:
                    data["shards"] = []
                    in_shards_list = True
            elif key == "root_descriptions":
                if rest:
                    data["root_descriptions"] = _parse_yaml_scalar(rest)
                else:
                    data["root_descriptions"] = {}
                    in_root_descriptions = True
            else:
                data[key] = _parse_yaml_scalar(rest)
            continue

        if in_roots_list and stripped.startswith("- "):
            data.setdefault("roots", []).append(_parse_yaml_scalar(stripped[2:]))
            continue

        if in_shards_list and stripped.startswith("- "):
            data.setdefault("shards", []).append(_parse_yaml_scalar(stripped[2:]))
            continue

        if in_root_descriptions and ":" in stripped:
            rk, rv = stripped.split(":", 1)
            rk = rk.strip()
            rv = rv.strip()
            if indent <= 2:
                if rv == "":
                    data["root_descriptions"][rk] = {}
                    current_root_desc_key = rk
                else:
                    data["root_descriptions"][rk] = _parse_yaml_scalar(rv)
                    current_root_desc_key = None
            elif current_root_desc_key is not None and isinstance(data["root_descriptions"].get(current_root_desc_key), dict):
                data["root_descriptions"][current_root_desc_key][rk] = _parse_yaml_scalar(rv)
            continue

        if in_nodes:
            if stripped.startswith("- ") and indent <= 2:
                current_node = {}
                nodes.append(current_node)
                current_list_key = None
                entry = stripped[2:].strip()
                if ":" in entry:
                    k, v = entry.split(":", 1)
                    k = k.strip()
                    v = v.strip()
                    if v == "":
                        current_node[k] = []
                        current_list_key = k
                    else:
                        current_node[k] = _parse_yaml_scalar(v)
                continue

            if current_node is not None:
                if stripped.startswith("- ") and current_list_key is not None:
                    val = current_node.get(current_list_key)
                    if not isinstance(val, list):
                        val = []
                        current_node[current_list_key] = val
                    val.append(_parse_yaml_scalar(stripped[2:]))
                    continue
                if ":" in stripped:
                    k, v = stripped.split(":", 1)
                    k = k.strip()
                    v = v.strip()
                    if v == "":
                        current_node[k] = []
                        current_list_key = k
                    else:
                        current_node[k] = _parse_yaml_scalar(v)
                        current_list_key = None
    return data


def _parse_yaml_document(raw: str, path: str | Path) -> dict[str, Any]:
    if _yaml is not None:
        # libyaml's safe loader when PyYAML was built with it: same result, about ten times faster.
        parsed = _yaml.load(raw, Loader=getattr(_yaml, "CSafeLoader", _yaml.SafeLoader))
    else:
        parsed = _fallback_parse_soul_tree_yaml(raw)
    if not isinstance(parsed, dict):
        raise ValueError(f"Soul Tree YAML must be a mapping: {path}")
    return parsed


@dataclass(frozen=True)
class TreeNode:
    """One node in a Soul Tree hierarchy."""

    id: str
    name: str
    category: str
    parent: str | None
    path: tuple[str, ...]
    description: str = ""
    outcome: str = ""
    examples: tuple[str, ...] = ()
    includes: tuple[str, ...] = ()
    excludes: tuple[str, ...] = ()
    governance: Any = None
    # Nodes in other roots that a task here also belongs to (Yoga: physical, and mental).
    also_in: tuple[str, ...] = ()
    tag_dependencies: tuple[str, ...] = ()
    facets: tuple[tuple[str, tuple[str, ...]], ...] = ()

    def facets_dict(self) -> dict[str, list[str]]:
        return {k: list(v) for k, v in self.facets}

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "parent": self.parent,
            "path": list(self.path),
            "description": self.description,
            "outcome": self.outcome,
            "includes": list(self.includes),
            "excludes": list(self.excludes),
            "examples": list(self.examples),
            "governance": self.governance,
        }
        if self.tag_dependencies:
            payload["tag_dependencies"] = list(self.tag_dependencies)
        if self.facets:
            payload["facets"] = self.facets_dict()
        return payload


SoulTreeNode = TreeNode


@dataclass(frozen=True)
class DrillStep:
    """Diagnostic record of a single routing or drill-down step."""

    level: int
    scope: str
    candidates_count: int
    chosen: str | None
    score: float
    scores: dict[str, float] = field(default_factory=dict)
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "scope": self.scope,
            "candidates_count": self.candidates_count,
            "chosen": self.chosen,
            "score": round(float(self.score), 4),
            "scores": {k: round(float(v), 4) for k, v in self.scores.items()},
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ClassificationResult:
    """Output of any SoulTreeClassifier."""

    category: str
    path: list[str]
    node_id: str | None
    confidence: float
    method: str
    trace: list[DrillStep] = field(default_factory=list)
    abstain_reason: str | None = None
    candidates_evaluated: int = 0
    tree_name: str = ""
    # Further tags the task also carries (cross-root or same-root), strongest first.
    secondary: tuple["ClassificationResult", ...] = ()

    def all_paths(self) -> list[tuple[str, list[str], str | None, float]]:
        """(category, path, node_id, confidence) for the primary and every secondary tag."""
        if not self.path:
            return []
        out = [(self.category, list(self.path), self.node_id, float(self.confidence))]
        out.extend((s.category, list(s.path), s.node_id, float(s.confidence)) for s in self.secondary if s.path)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "path": list(self.path),
            "node_id": self.node_id,
            "confidence": round(float(self.confidence), 4),
            "method": self.method,
            "trace": [step.to_dict() for step in self.trace],
            "abstain_reason": self.abstain_reason,
            "candidates_evaluated": self.candidates_evaluated,
            "tree_name": self.tree_name,
            "secondary": [s.to_dict() for s in self.secondary],
        }


def _parse_str_tuple(raw: Any) -> tuple[str, ...]:
    if not raw:
        return ()
    if isinstance(raw, str):
        val = raw.strip()
        return (val,) if val else ()
    return tuple(str(item).strip() for item in raw if str(item).strip())


def _normalize_root_descriptions(
    raw: dict[str, Any] | None,
) -> dict[str, tuple[str, str]]:
    merged: dict[str, tuple[str, str]] = dict(DEFAULT_ROOT_DESCRIPTIONS)
    if not raw:
        return merged
    for key, val in raw.items():
        root = str(key).strip().lower()
        if not root:
            continue
        default_desc, default_outcome = merged.get(
            root,
            (f"Tasks related to {root}.", f"I intend to work on {root}."),
        )
        if isinstance(val, str):
            desc = val.strip()
            if desc:
                merged[root] = (desc, default_outcome)
        elif isinstance(val, (tuple, list)) and len(val) >= 2:
            desc = str(val[0]).strip() or default_desc
            outcome = str(val[1]).strip() or default_outcome
            merged[root] = (desc, outcome)
        elif isinstance(val, dict):
            desc = str(val.get("description") or "").strip() or default_desc
            outcome = str(val.get("outcome") or "").strip() or default_outcome
            merged[root] = (desc, outcome)
    return merged


class SoulTreeView:
    """Immutable indexed view of a Soul Tree for hierarchical classification."""

    def __init__(
        self,
        *,
        name: str,
        roots: Sequence[str],
        nodes: Sequence[TreeNode],
        version: int = 1,
        root_descriptions: dict[str, str | tuple[str, str] | dict[str, str]] | None = None,
    ) -> None:
        self.name = str(name)
        self.version = int(version)
        self.roots: tuple[str, ...] = tuple(str(r).strip().lower() for r in roots)
        self.nodes: tuple[TreeNode, ...] = tuple(nodes)
        self._root_descriptions: dict[str, tuple[str, str]] = _normalize_root_descriptions(root_descriptions)

        self._by_id: dict[str, TreeNode] = {}
        self._by_path: dict[tuple[str, tuple[str, ...]], TreeNode] = {}
        children_mut: dict[tuple[str, str | None], list[TreeNode]] = {}
        self._activities: dict[str, list[TreeNode]] = {}

        for node in self.nodes:
            if node.id in self._by_id:
                raise ValueError(f"Duplicate Soul Tree node id: {node.id}")
            if node.category not in self.roots:
                raise ValueError(f"Node '{node.id}' category '{node.category}' is not in roots {self.roots}")
            self._by_id[node.id] = node
            self._by_path[(node.category, node.path)] = node
            children_mut.setdefault((node.category, node.parent), []).append(node)
            for example in node.examples:
                key = activity_key(example)
                if key:
                    self._activities.setdefault(key, []).append(node)

        for node in self.nodes:
            if node.parent is not None and node.parent not in self._by_id:
                raise ValueError(f"Node '{node.id}' references missing parent '{node.parent}'")

        self._children: dict[tuple[str, str | None], tuple[TreeNode, ...]] = {
            k: tuple(v) for k, v in children_mut.items()
        }

    @property
    def total_nodes(self) -> int:
        return len(self.nodes)

    def get_node(self, node_id: str) -> TreeNode | None:
        return self._by_id.get(node_id)

    def second_homes(self, node_id: str) -> list[TreeNode]:
        """Nodes in other roots a task on this node also belongs to.

        Read from the node's ``also_in``, or from its nearest ancestor that has one, so declaring
        Yoga covers every style of yoga under it.
        """
        node = self.second_home_source(node_id)
        found = [self._by_id.get(other) for other in node.also_in] if node is not None else []
        return [home for home in found if home is not None]

    def second_home_source(self, node_id: str) -> TreeNode | None:
        """The node whose ``also_in`` applies to this one: itself or its nearest ancestor that has one."""
        node = self._by_id.get(node_id)
        while node is not None and not node.also_in:
            node = self._by_id.get(node.parent) if node.parent else None
        return node

    def second_home(self, node_id: str) -> TreeNode | None:
        """The one second home a task on this node is linked to: the first in another root."""
        node = self._by_id.get(node_id)
        return next((h for h in self.second_homes(node_id) if h.category != node.category), None) if node else None

    def children_of(self, category: str, parent_id: str | None = None) -> list[TreeNode]:
        return list(self._children.get((category, parent_id), ()))

    def find_by_path(self, category: str, path: Sequence[str]) -> TreeNode | None:
        return self._by_path.get((category, tuple(path)))

    def descendants_of(self, category: str, parent_id: str | None = None) -> list[TreeNode]:
        result: list[TreeNode] = []
        stack = list(reversed(self.children_of(category, parent_id)))
        while stack:
            node = stack.pop()
            result.append(node)
            children = self.children_of(category, node.id)
            if children:
                stack.extend(reversed(children))
        return result

    @property
    def root_descriptions(self) -> dict[str, str]:
        return {root: self.root_profile(root)[0] for root in self.roots}

    def root_profile(self, root: str) -> tuple[str, str]:
        if root in self._root_descriptions:
            return self._root_descriptions[root]
        top_names = [n.name for n in self.children_of(root, None)]
        summary = ", ".join(top_names) if top_names else root
        return (f"Tasks related to {root}: {summary}.", f"I intend to work on {root}.")

    def exact_activity_match(self, title: str, hint: str | None = None) -> TreeNode | None:
        key = activity_key(title)
        matches = self._activities.get(key)
        if not matches:
            return None
        if hint:
            filtered = [n for n in matches if n.category == hint]
            if not filtered:
                return None
            return filtered[0]
        if len(matches) == 1:
            return matches[0]
        # If multiple nodes share the same example across different categories, avoid guessing.
        categories = {n.category for n in matches}
        if len(categories) > 1:
            return None
        # Prefer the deepest (most specific) node within the same category.
        return max(matches, key=lambda n: len(n.path))

    @classmethod
    def from_yaml(cls, path: str | Path) -> "SoulTreeView":
        """The view of a tree file (single YAML or sharded index). Reused while texts are unchanged."""
        target = Path(path)
        header_raw = target.read_text(encoding="utf-8")
        has_yaml = _yaml is not None
        header_doc = _parse_yaml_document(header_raw, target)
        raw_shards = header_doc.get("shards")
        shard_texts: tuple[tuple[str, str], ...] = ()
        if isinstance(raw_shards, list) and raw_shards:
            base_dir = target.parent.resolve()
            loaded: list[tuple[str, str]] = []
            for entry in raw_shards:
                rel = str(entry).strip()
                if not rel or os.path.isabs(rel):
                    raise ValueError(f"Soul Tree shard path must be a relative path: {rel!r}")
                shard_path = (base_dir / rel).resolve()
                if shard_path != base_dir and base_dir not in shard_path.parents:
                    raise ValueError(f"Soul Tree shard path escapes tree directory: {rel!r}")
                if not shard_path.is_file():
                    raise FileNotFoundError(f"Soul Tree shard file not found: {shard_path}")
                loaded.append((rel, shard_path.read_text(encoding="utf-8")))
            shard_texts = tuple(loaded)
        return cls._from_text(header_raw, str(target), has_yaml, shard_texts)

    @classmethod
    @lru_cache(maxsize=8)
    def _from_text(
        cls,
        raw: str,
        path: str,
        _has_yaml: bool,
        shard_texts: tuple[tuple[str, str], ...] = (),
    ) -> "SoulTreeView":
        doc = _parse_yaml_document(raw, path)
        version = int(doc.get("version", 1))
        name = str(doc.get("name") or Path(path).stem)
        raw_roots = doc.get("roots")
        if not isinstance(raw_roots, list) or not raw_roots:
            raise ValueError("Soul Tree YAML must define a non-empty 'roots' list.")
        roots = [str(r).strip().lower() for r in raw_roots]

        raw_root_descriptions = doc.get("root_descriptions")
        if raw_root_descriptions is not None and not isinstance(raw_root_descriptions, dict):
            raise ValueError("Soul Tree YAML 'root_descriptions' must be a mapping.")

        raw_nodes = list(doc.get("nodes") or [])
        if not isinstance(doc.get("nodes") or [], list):
            raise ValueError("Soul Tree YAML 'nodes' must be a list.")
        for shard_rel, shard_raw in shard_texts:
            shard_doc = _parse_yaml_document(shard_raw, shard_rel)
            shard_nodes = shard_doc.get("nodes") or []
            if not isinstance(shard_nodes, list):
                raise ValueError(f"Soul Tree shard 'nodes' must be a list: {shard_rel}")
            raw_nodes.extend(shard_nodes)

        by_id_raw: dict[str, dict[str, Any]] = {}
        ordered_ids: list[str] = []
        for entry in raw_nodes:
            if not isinstance(entry, dict):
                raise ValueError("Each Soul Tree node entry must be a mapping.")
            node_id = str(entry.get("id", "")).strip()
            if not node_id:
                raise ValueError("Soul Tree node missing 'id'.")
            if node_id in by_id_raw:
                raise ValueError(f"Duplicate Soul Tree node id: {node_id}")
            by_id_raw[node_id] = entry
            ordered_ids.append(node_id)

        path_cache: dict[str, tuple[str, ...]] = {}

        def resolve_path(nid: str, visiting: set[str]) -> tuple[str, ...]:
            if nid in path_cache:
                return path_cache[nid]
            if nid in visiting:
                raise ValueError(f"Cycle detected in Soul Tree at '{nid}'")
            entry = by_id_raw[nid]
            name_val = str(entry.get("name", "")).strip()
            if not name_val:
                raise ValueError(f"Soul Tree node '{nid}' missing 'name'.")
            parent_id = entry.get("parent")
            if parent_id is not None:
                parent_id = str(parent_id).strip() or None
            if parent_id is None:
                resolved = (name_val,)
            else:
                if parent_id not in by_id_raw:
                    raise ValueError(f"Soul Tree node '{nid}' references unknown parent '{parent_id}'")
                parent_entry = by_id_raw[parent_id]
                if str(parent_entry.get("category", "")).strip().lower() != str(entry.get("category", "")).strip().lower():
                    raise ValueError(f"Soul Tree node '{nid}' category does not match parent '{parent_id}'")
                visiting.add(nid)
                resolved = (*resolve_path(parent_id, visiting), name_val)
                visiting.remove(nid)
            path_cache[nid] = resolved
            return resolved

        tree_nodes: list[TreeNode] = []
        for nid in ordered_ids:
            entry = by_id_raw[nid]
            category = str(entry.get("category", "")).strip().lower()
            parent_id = entry.get("parent")
            if parent_id is not None:
                parent_id = str(parent_id).strip() or None
            examples = _parse_str_tuple(entry.get("examples"))
            includes = _parse_str_tuple(entry.get("includes"))
            excludes = _parse_str_tuple(entry.get("excludes"))
            raw_facets = entry.get("facets")
            facet_items: tuple[tuple[str, tuple[str, ...]], ...] = ()
            if isinstance(raw_facets, dict):
                facet_items = tuple(
                    sorted(
                        (str(fk), _parse_str_tuple(fv))
                        for fk, fv in raw_facets.items()
                        if _parse_str_tuple(fv)
                    )
                )
            tree_nodes.append(
                TreeNode(
                    id=nid,
                    name=str(entry["name"]).strip(),
                    category=category,
                    parent=parent_id,
                    path=resolve_path(nid, set()),
                    description=str(entry.get("description") or "").strip(),
                    outcome=str(entry.get("outcome") or "").strip(),
                    examples=examples,
                    includes=includes,
                    excludes=excludes,
                    governance=entry.get("governance"),
                    also_in=_parse_str_tuple(entry.get("also_in")),
                    tag_dependencies=_parse_str_tuple(entry.get("tag_dependencies")),
                    facets=facet_items,
                )
            )

        return cls(
            name=name,
            roots=roots,
            nodes=tree_nodes,
            version=version,
            root_descriptions=raw_root_descriptions,
        )

    @classmethod
    def from_catalog(cls, name: str = "omni-catalog") -> "SoulTreeView":
        roots = list(BUILTIN_TREE.keys())
        nodes: list[TreeNode] = []
        seen_ids: set[str] = set()

        for root, branches in BUILTIN_TREE.items():
            # Ensure parents are created before children.
            sorted_paths = sorted(branches.keys(), key=lambda p: (len(p), p))
            for path in sorted_paths:
                # Auto-create any missing intermediate prefix so parent links are always valid.
                for depth in range(1, len(path) + 1):
                    prefix = path[:depth]
                    node_id = "/".join([root, *(slugify(part) for part in prefix)])
                    if node_id in seen_ids:
                        continue
                    seen_ids.add(node_id)
                    parent_id = (
                        "/".join([root, *(slugify(part) for part in prefix[:-1])])
                        if depth > 1
                        else None
                    )
                    examples = tuple(branches.get(prefix, ()))
                    leaf_name = prefix[-1]
                    outcome = CATALOG_OUTCOMES.get(leaf_name, f"I intend to practice {leaf_name}.")
                    description = f"{leaf_name} under {' / '.join([root, *prefix[:-1]])}." if depth > 1 else f"{leaf_name} activities under {root}."
                    nodes.append(
                        TreeNode(
                            id=node_id,
                            name=leaf_name,
                            category=root,
                            parent=parent_id,
                            path=tuple(prefix),
                            description=description,
                            outcome=outcome,
                            examples=examples,
                            governance=None,
                        )
                    )
        return cls(name=name, roots=roots, nodes=nodes, version=1)

    @staticmethod
    def _resolve_pack_tree_path(pack_dir: str | Path) -> Path:
        root = Path(pack_dir).expanduser().resolve()
        if not root.is_dir():
            raise FileNotFoundError(f"Soul Tree Pack directory does not exist: {root}")
        manifest_path = root / "soul-tree-pack.json"
        if not manifest_path.is_file():
            raise FileNotFoundError(
                f"Soul Tree Pack directory {root} is missing required soul-tree-pack.json."
            )
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"{manifest_path} must contain a JSON object.")
        tree_rel = str(raw.get("tree_file") or "tree.yaml").strip()
        if not tree_rel:
            raise ValueError(f"{manifest_path}: tree_file must be non-empty.")
        tree_path = (root / tree_rel).resolve()
        if tree_path != root and root not in tree_path.parents:
            raise ValueError(f"{manifest_path}: tree_file escapes pack directory.")
        if not tree_path.is_file():
            raise FileNotFoundError(f"Soul Tree Pack tree file not found: {tree_path}")
        return tree_path

    @classmethod
    def load_default(cls, path: str | Path | None = None) -> "SoulTreeView":
        if path is not None:
            cand = Path(path).expanduser()
            if cand.is_dir():
                return cls.from_yaml(cls._resolve_pack_tree_path(cand))
            return cls.from_yaml(cand)
        pack_env = os.environ.get("ATMA_SOUL_TREE_PACK", "").strip()
        if pack_env:
            return cls.from_yaml(cls._resolve_pack_tree_path(pack_env))
        env_path = os.environ.get("ATMA_SOUL_TREE_PATH", "").strip()
        if env_path:
            return cls.from_yaml(env_path)
        reg_tree = cls._resolve_registry_tree_path()
        if reg_tree is not None and reg_tree.is_file():
            return cls.from_yaml(reg_tree)
        if DEFAULT_TREE_PATH.is_file():
            return cls.from_yaml(DEFAULT_TREE_PATH)
        return cls.from_catalog()

    @classmethod
    def _resolve_registry_tree_path(cls) -> Path | None:
        """Resolve active tree path from registry.json when an override package is active."""
        repo_root = Path(__file__).resolve().parents[4]
        raw_reg = os.environ.get("ATMA_SOUL_TREE_REGISTRY", "").strip()
        reg_dir = Path(raw_reg).expanduser() if raw_reg else repo_root / ".omni-local" / "soul-trees"
        state_file = reg_dir / "registry.json"
        if not state_file.is_file():
            return None
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        active = state.get("active") if isinstance(state, dict) else None
        if not isinstance(active, dict):
            return None
        active_id = str(active.get("tree_id") or "").strip()
        active_ver = str(active.get("version") or "").strip()
        if not active_id or not active_ver:
            return None
        for pkg in state.get("packages") or ():
            if (
                isinstance(pkg, dict)
                and str(pkg.get("tree_id") or "").strip() == active_id
                and str(pkg.get("version") or "").strip() == active_ver
            ):
                rel = str(pkg.get("path") or "").strip()
                if not rel:
                    continue
                cand = (reg_dir / rel).resolve()
                resolved_reg = reg_dir.resolve()
                if (cand == resolved_reg or resolved_reg in cand.parents) and cand.is_dir():
                    try:
                        return cls._resolve_pack_tree_path(cand)
                    except (OSError, ValueError):
                        return None
        return None


@runtime_checkable
class SoulTreeClassifier(Protocol):
    """Swappable protocol for any Atma Soul Tree classifier."""

    name: str

    def classify(
        self,
        title: str,
        description: str = "",
        hint: str | None = None,
        tree: SoulTreeView | None = None,
    ) -> ClassificationResult:
        ...


ClassifierFactory = Callable[..., SoulTreeClassifier]

_REGISTRY: dict[str, tuple[ClassifierFactory, str]] = {}

# Lazy built-in backend aliases resolved on demand in get_classifier() so optional
# or heavier classifier modules are never imported until actually requested.
_LAZY_BACKENDS: dict[str, tuple[str, str, str]] = {
    "flat_fusion": (
        ".flat_fusion",
        "FlatFusionClassifier",
        "Default. Scores every node at once; an optional local model settles close calls.",
    ),
    "onnx_flat": (
        ".flat_discriminative",
        "ONNXFlatMultiLabelClassifier",
        "Zero-new-deps System-1 flat multi-label ONNX classifier (MiniLM + DeBERTa-v3-xsmall) with C-HMCNN coherence.",
    ),
    "onnx-flat": (
        ".flat_discriminative",
        "ONNXFlatMultiLabelClassifier",
        "Alias for onnx_flat (System-1 flat multi-label ONNX classifier).",
    ),
    "modern_discriminative": (
        ".flat_discriminative",
        "ModernDiscriminativeClassifier",
        "Hardware-agnostic modern discriminative multi-label classifier (GLiClass / HF reranker / prototype_head).",
    ),
    "modern-discriminative": (
        ".flat_discriminative",
        "ModernDiscriminativeClassifier",
        "Alias for modern_discriminative.",
    ),
    "modern": (
        ".flat_discriminative",
        "ModernDiscriminativeClassifier",
        "Alias for modern_discriminative.",
    ),
    "hosted": (
        ".runtime",
        "HostedClassifierClient",
        "HTTP JSON client for a centralized hosted Atma classifier service.",
    ),
}


def register_classifier(
    name: str,
    factory: ClassifierFactory,
    *,
    description: str = "",
) -> None:
    """Register a named classifier factory in the global plugin registry."""
    key = name.strip().lower()
    if not key:
        raise ValueError("Classifier name cannot be empty.")
    _REGISTRY[key] = (factory, description)


def list_classifiers() -> list[str]:
    """Return sorted names of registered built-in and plugin classifiers."""
    return sorted(set(_REGISTRY.keys()) | set(_LAZY_BACKENDS.keys()))


def describe_classifiers() -> list[dict[str, str]]:
    """Return metadata for all registered classifiers."""
    combined: dict[str, str] = {
        name: desc for name, (_, _, desc) in _LAZY_BACKENDS.items()
    }
    for name, (_, desc) in _REGISTRY.items():
        combined[name] = desc
    return [
        {"name": name, "description": desc}
        for name, desc in sorted(combined.items())
    ]


def get_classifier(name_or_import_path: str, **kwargs: Any) -> SoulTreeClassifier:
    """Resolve a registered classifier by name OR dynamically load `module.path:ClassName`."""
    spec = name_or_import_path.strip()
    if not spec:
        raise ValueError("Specify a classifier name or 'module.path:ClassName'.")

    lowered = spec.lower()
    if lowered in _REGISTRY:
        factory, _ = _REGISTRY[lowered]
        return factory(**kwargs)

    if lowered in _LAZY_BACKENDS:
        rel_module, attr_name, _ = _LAZY_BACKENDS[lowered]
        module = importlib.import_module(rel_module, package=__package__)
        target = getattr(module, attr_name)
        return target(**kwargs)

    if ":" in spec:
        module_path, attr_name = spec.split(":", 1)
        module = importlib.import_module(module_path.strip())
        target = getattr(module, attr_name.strip())
        instance = target(**kwargs) if callable(target) else target
        if not hasattr(instance, "classify") or not callable(instance.classify):
            raise TypeError(f"Loaded object '{spec}' does not implement SoulTreeClassifier.classify()")
        return instance

    available = ", ".join(list_classifiers())
    raise KeyError(f"Unknown classifier '{spec}'. Available: {available} (or pass 'module.path:ClassName').")
