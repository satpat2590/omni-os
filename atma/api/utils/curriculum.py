"""Versioned mastery curricula, separate from Soul Tree YAML (OMNI-176)."""
from __future__ import annotations

import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

import yaml

CURRICULA_DIR = Path(__file__).resolve().parents[2] / "curricula"
CURRICULA_ENV = "ATMA_CURRICULA_DIR"
SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


class CurriculumError(ValueError):
    """The curriculum file is missing or invalid."""


def curricula_dir() -> Path:
    override = os.environ.get(CURRICULA_ENV, "").strip()
    return Path(override).expanduser() if override else CURRICULA_DIR


@lru_cache(maxsize=8)
def _load_file(path: str, mtime_ns: int) -> Dict[str, Any]:
    del mtime_ns
    raw = yaml.load(Path(path).read_text(encoding="utf-8"), Loader=SAFE_LOADER)
    if not isinstance(raw, Mapping):
        raise CurriculumError(f"{path} must be a mapping")
    return dict(raw)


_CURRICULUM_FILES = {"ja": "japanese", "hi": "hindi"}
_STEM_TO_ID = {"japanese": "ja", "hindi": "hi"}


def load(curriculum_id: str = "ja") -> Dict[str, Any]:
    folder = curricula_dir()
    mapped = _CURRICULUM_FILES.get(curriculum_id, curriculum_id)
    path = folder / f"{mapped}.yaml"
    if not path.is_file():
        alt = folder / f"{curriculum_id}.yaml"
        path = alt if alt.is_file() else path
    if not path.is_file():
        raise CurriculumError(f"Unknown curriculum {curriculum_id!r}")
    data = _load_file(str(path), path.stat().st_mtime_ns)
    expected_id = _STEM_TO_ID.get(curriculum_id, curriculum_id)
    if str(data.get("curriculum_id")) != expected_id:
        raise CurriculumError(f"{path} curriculum_id is {data.get('curriculum_id')!r}")
    _validate(data)
    return data


def _validate(data: Mapping[str, Any]) -> None:
    objectives = data.get("objectives")
    if not isinstance(objectives, list) or not objectives:
        raise CurriculumError("curriculum needs a nonempty objectives list")
    seen = set()
    ids = set()
    for obj in objectives:
        if not isinstance(obj, Mapping) or not obj.get("id"):
            raise CurriculumError("each objective needs an id")
        oid = str(obj["id"])
        if oid in seen:
            raise CurriculumError(f"duplicate objective {oid}")
        seen.add(oid)
        ids.add(oid)
        items = obj.get("items") or []
        if obj.get("progress_mode") == "mastery" and (not isinstance(items, list) or not items):
            raise CurriculumError(f"{oid} mastery objective needs a finite item set")
    for obj in objectives:
        for prereq in obj.get("prerequisites") or []:
            target = prereq.get("objective") if isinstance(prereq, Mapping) else None
            if target not in ids:
                raise CurriculumError(f"{obj['id']} prerequisite {target!r} is missing")
    # Cycle check
    edges = {str(o["id"]): [str(p["objective"]) for p in (o.get("prerequisites") or [])
                            if isinstance(p, Mapping) and p.get("objective")]
             for o in objectives}
    visiting, done = set(), set()

    def dfs(nid: str, stack: List[str]) -> None:
        visiting.add(nid)
        stack.append(nid)
        for dep in edges.get(nid, ()):
            if dep in visiting:
                raise CurriculumError("prerequisite cycle: " + " -> ".join(stack + [dep]))
            if dep not in done:
                dfs(dep, stack)
        stack.pop()
        visiting.remove(nid)
        done.add(nid)

    for oid in sorted(edges):
        if oid not in done:
            dfs(oid, [])


def for_subtree(subtree: str) -> Optional[str]:
    """The curriculum with an objective in, or containing, ``subtree`` (preferring ja for shared roots)."""
    paths = sorted(
        curricula_dir().glob("*.yaml"),
        key=lambda p: (0 if p.stem == "japanese" else 1, p.stem),
    )
    for path in paths:
        curriculum_id = _STEM_TO_ID.get(path.stem, path.stem)
        for obj in load(curriculum_id).get("objectives") or []:
            node = str(obj.get("node") or "")
            below, above = f"{node}/".startswith(f"{subtree}/"), f"{subtree}/".startswith(f"{node}/")
            if node and (below or above):
                return curriculum_id
    return None


def for_objective(objective_id: str) -> Optional[str]:
    """Return the curriculum_id owning ``objective_id``, or None if not found."""
    for path in sorted(curricula_dir().glob("*.yaml")):
        curriculum_id = _STEM_TO_ID.get(path.stem, path.stem)
        for obj in load(curriculum_id).get("objectives") or []:
            if str(obj.get("id") or "") == objective_id:
                return curriculum_id
    return None


def content_hash(data: Mapping[str, Any]) -> str:
    blob = json.dumps(data, sort_keys=True, ensure_ascii=False, default=str).encode()
    return hashlib.sha256(blob).hexdigest()


def objective(curriculum: Mapping[str, Any], objective_id: str) -> Dict[str, Any]:
    for obj in curriculum.get("objectives") or []:
        if obj.get("id") == objective_id:
            return dict(obj)
    raise CurriculumError(f"Unknown objective {objective_id!r}")


def objectives_for_node(curriculum: Mapping[str, Any], node_id: str) -> List[Dict[str, Any]]:
    return [dict(o) for o in curriculum.get("objectives") or [] if o.get("node") == node_id]


def policy(curriculum: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        "policy_version": str(curriculum.get("policy_version") or "1"),
        "pass_score": int(curriculum.get("pass_score") or 80),
        "unlock_score": int(curriculum.get("unlock_score") or 80),
        "review_days": int(curriculum.get("review_days") or 14),
        "stage2_hours": int(curriculum.get("stage2_hours") or 24),
        "stage3_days": int(curriculum.get("stage3_days") or 7),
        "qualify_responses": int(curriculum.get("qualify_responses") or 10),
        "qualify_distinct_items": int(curriculum.get("qualify_distinct_items") or 5),
        "curriculum_id": str(curriculum.get("curriculum_id")),
        "version": str(curriculum.get("version")),
    }
