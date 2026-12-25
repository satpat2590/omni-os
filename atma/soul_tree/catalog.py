"""Validate the activity catalog that ships beside a Soul Tree.

The catalog (``activity_catalog.yaml``, or a Soul Tree Pack's ``catalog_file``) pre-tags everyday
activities onto Soul Tree node ids so capture can tag them with no model. Its parser and matcher
live with capture in ``atma/api/utils/taxonomy.py``; this module finds the catalog for a tree and
checks it, so ``atma soul-tree validate`` fails when an entry points at a node the tree lacks. The
Dokim groups (``dokim_groups.yaml``, or a pack's ``dokim_file``) are checked the same way.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Mapping, Optional, Union

from .schema import (
    DEFAULT_PACK_CATALOG_FILE,
    SoulTree,
    resolve_active_pack,
    resolve_soul_tree_pack,
    resolve_tree_path,
)

CATALOG_ENV = "ATMA_ACTIVITY_CATALOG"


def resolve_catalog_path(
    tree_path: Optional[Union[str, Path]] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
) -> Optional[Path]:
    """The catalog for a Soul Tree YAML or pack directory, or the active one; None when there is none.

    Active: ``ATMA_ACTIVITY_CATALOG`` (``""`` means none), else the active pack's catalog, else
    ``activity_catalog.yaml`` beside the active tree YAML. Matches ``taxonomy.catalog_path``.
    """
    env_map = os.environ if env is None else env
    if tree_path is None:
        raw = env_map.get(CATALOG_ENV)
        if raw is not None:
            return Path(raw.strip()).expanduser() if raw.strip() else None
        pack = resolve_active_pack(env=env_map)
        if pack is not None:
            return pack.catalog_path
        tree_path = resolve_tree_path(env=env_map)
    candidate = Path(tree_path).expanduser()
    if candidate.is_dir():
        return resolve_soul_tree_pack(candidate).catalog_path
    sibling = candidate.parent / DEFAULT_PACK_CATALOG_FILE
    return sibling if sibling.is_file() else None


def _taxonomy():
    api_dir = str(Path(__file__).resolve().parents[1] / "api")
    if api_dir not in sys.path:
        sys.path.insert(0, api_dir)
    from utils import taxonomy

    return taxonomy


def validate_catalog(tree: SoulTree, catalog_path: Union[str, Path]) -> dict[str, Any]:
    """Check a catalog file against a tree: schema, duplicates, cadence hints and dangling node ids."""
    path = Path(catalog_path)
    report: dict[str, Any] = {"file": str(path), "revision": None, "entries": 0, "errors": []}
    try:
        taxonomy = _taxonomy()
    except ImportError as exc:
        report["errors"] = [f"Cannot check activity catalog {path}: Atma's API package is missing ({exc})."]
        return report
    try:
        doc = taxonomy.load_document(path)
    except FileNotFoundError:
        report["errors"] = [f"Activity catalog not found: {path}"]
        return report
    except Exception as exc:
        report["errors"] = [f"Activity catalog unreadable ({path}): {exc}"]
        return report
    catalog, _ = taxonomy.parse(doc)
    report["revision"] = catalog.revision
    report["entries"] = len(catalog.entries)
    report["errors"] = taxonomy.validate(doc, (node.id for node in tree.nodes))
    return report


def validate_dokim_groups(tree: SoulTree, path: Optional[Union[str, Path]] = None,
                          *, tree_path: Optional[Union[str, Path]] = None) -> Optional[dict[str, Any]]:
    """Check the Dokim groups in ``path``, or those shipped with ``tree_path``; None when there are none."""
    try:
        taxonomy = _taxonomy()
        from utils import dokim_groups
    except ImportError as exc:
        if path is None:
            return None
        return {"file": str(path), "revision": None, "groups": 0,
                "errors": [f"Cannot check Dokim groups: Atma's API package is missing ({exc})."]}
    path = Path(path) if path is not None else dokim_groups.groups_path(tree_path)
    if path is None:
        return None
    try:
        doc = taxonomy.load_document(path)
    except Exception as exc:
        return {"file": str(path), "revision": None, "groups": 0, "errors": [f"Dokim groups unreadable ({path}): {exc}"]}
    groups, _ = dokim_groups.parse(doc)
    return {"file": str(path), "revision": groups.revision, "groups": len(groups.groups),
            "errors": dokim_groups.validate(doc, (node.id for node in tree.nodes))}
