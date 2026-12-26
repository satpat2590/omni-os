"""Declarative Soul Tree schema, pure transformations, diffing, and database sync.

Atma's tag hierarchy (the Soul Tree) is stored as a version-controlled YAML catalog,
decoupled from user tasks and completion history. Users and agents can inspect, validate,
mutate, diff, and swap Soul Trees independently of `public.tasks` and `public.task_completions`.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
from typing import Any, Iterable, Mapping, Optional, Sequence, Union

import yaml

# libyaml's safe loader when PyYAML was built with it: same result, about ten times faster.
SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

DEFAULT_TREE_PATH = Path(__file__).resolve().parent / "omni_soul_tree.yaml"
PACK_MANIFEST_FILENAME = "soul-tree-pack.json"
# Pack format 2 adds identity: tree_id, version, owner, schema_version (and optional license and
# governance). Format 1 packs still load; only format 2 packs can be installed in the registry.
PACK_FORMAT_VERSION = 2
SUPPORTED_PACK_VERSIONS = (1, 2)
TREE_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MAX_TREE_ID_LEN = 64
SEMVER_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-[0-9A-Za-z.-]+)?$")
DEFAULT_PACK_TREE_FILE = "tree.yaml"
DEFAULT_PACK_SNAPSHOTS_DIR = "snapshots"
DEFAULT_PACK_DRIFT_POLICY_FILE = "drift_policy.yaml"
DEFAULT_PACK_CATALOG_FILE = "activity_catalog.yaml"
DEFAULT_PACK_DOKIM_FILE = "dokim_groups.yaml"
VALID_ROOTS = ("physical", "mental", "financial", "social")
SCHEMA_VERSION = 2
SUPPORTED_SCHEMA_VERSIONS = (1, 2, 3)
VALID_FACET_KEYS = ("genre", "subject", "medium", "value", "relationship")
MAX_TAG_NAME_LEN = 50
SLUG_SEGMENT_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MODALITY_SLUG_RE = re.compile(r"^[a-z0-9]+(?:[_-][a-z0-9]+)*$")

VALID_PROGRESS_MODES = ("accumulating", "mastery", "dual")
VALID_PREREQ_KINDS = ("recommended", "required_for_milestone")
VALID_DHARMA_KINDS = ("routine", "task", "milestone")
VALID_EVIDENCE_MODES = (
    "quiz_session",
    "study_app",
    "audio_immersion",
    "rubric_review",
    "wearable_telemetry",
    "self_report",
)
GRADED_EVIDENCE_MODES = frozenset({"quiz_session", "study_app", "rubric_review"})
ALLOWED_GOVERNANCE_KEYS = frozenset(
    {"progress_mode", "modalities", "dokim", "dharma", "prerequisites", "curriculum_refs"}
)
ALLOWED_DOKIM_KEYS = frozenset(
    {"evidence_modes", "participation_signals", "mastery_requires_assessment", "production_rubric_required"}
)
ALLOWED_DHARMA_KEYS = frozenset({"recommended_kind", "supports_micro_goal_session"})
ALLOWED_PREREQ_KEYS = frozenset({"node", "kind"})


def slugify(name: str) -> str:
    """Convert a display name into a canonical lowercase hyphenated slug segment."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Node name must be a non-empty string.")
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    if not slug or not SLUG_SEGMENT_RE.match(slug):
        raise ValueError(f"Cannot derive a canonical slug from name {name!r}.")
    return slug


@dataclass
class SoulNode:
    id: str
    name: str
    category: str
    parent: Optional[str] = None
    description: str = ""
    outcome: str = ""
    includes: list[str] = field(default_factory=list)
    excludes: list[str] = field(default_factory=list)
    examples: list[str] = field(default_factory=list)
    tag_dependencies: list[str] = field(default_factory=list)
    # Homes in other roots that a task here also belongs to (Yoga: physical, and mental).
    also_in: list[str] = field(default_factory=list)
    governance: Optional[dict[str, Any]] = None
    facets: dict[str, list[str]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "parent": self.parent,
            "description": self.description,
            "outcome": self.outcome,
        }
        if self.includes or self.excludes:
            payload["includes"] = list(self.includes)
            payload["excludes"] = list(self.excludes)
        payload["examples"] = list(self.examples)
        if self.tag_dependencies:
            payload["tag_dependencies"] = list(self.tag_dependencies)
        if self.also_in:
            payload["also_in"] = list(self.also_in)
        if self.facets:
            payload["facets"] = {
                str(k): list(v) for k, v in sorted(self.facets.items()) if v
            }
        payload["governance"] = self.governance
        return payload

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "SoulNode":
        if not isinstance(raw, Mapping):
            raise ValueError(f"Each Soul Tree node must be a mapping, got {type(raw).__name__}.")
        examples_raw = raw.get("examples")
        if examples_raw is None:
            examples: list[str] = []
        elif isinstance(examples_raw, list):
            examples = list(examples_raw)
        else:
            raise ValueError(f"Node {raw.get('id')!r} examples must be a list.")

        includes_raw = raw.get("includes")
        if includes_raw is None:
            includes: list[str] = []
        elif isinstance(includes_raw, list):
            includes = list(includes_raw)
        else:
            raise ValueError(f"Node {raw.get('id')!r} includes must be a list.")

        excludes_raw = raw.get("excludes")
        if excludes_raw is None:
            excludes: list[str] = []
        elif isinstance(excludes_raw, list):
            excludes = list(excludes_raw)
        else:
            raise ValueError(f"Node {raw.get('id')!r} excludes must be a list.")

        deps_raw = raw.get("tag_dependencies")
        if deps_raw is None:
            tag_dependencies: list[str] = []
        elif isinstance(deps_raw, list):
            tag_dependencies = [str(dep) for dep in deps_raw]
        else:
            raise ValueError(f"Node {raw.get('id')!r} tag_dependencies must be a list.")

        also_raw = raw.get("also_in")
        if also_raw is not None and not isinstance(also_raw, list):
            raise ValueError(f"Node {raw.get('id')!r} also_in must be a list.")

        facets_raw = raw.get("facets")
        facets: dict[str, list[str]] = {}
        if facets_raw is not None:
            if not isinstance(facets_raw, Mapping):
                raise ValueError(f"Node {raw.get('id')!r} facets must be a mapping.")
            for fk, fv in facets_raw.items():
                if not isinstance(fv, list):
                    raise ValueError(f"Node {raw.get('id')!r} facets[{fk!r}] must be a list.")
                facets[str(fk)] = [str(item) for item in fv]

        return cls(
            id=str(raw.get("id", "")),
            name=str(raw.get("name", "")),
            category=str(raw.get("category", "")),
            parent=None if raw.get("parent") in (None, "") else str(raw.get("parent")),
            description=str(raw.get("description", "")),
            outcome=str(raw.get("outcome", "")),
            includes=includes,
            excludes=excludes,
            examples=examples,
            tag_dependencies=tag_dependencies,
            also_in=[str(item) for item in also_raw or ()],
            governance=raw.get("governance"),
            facets=facets,
        )

    def copy(self) -> "SoulNode":
        return SoulNode(
            id=self.id,
            name=self.name,
            category=self.category,
            parent=self.parent,
            description=self.description,
            outcome=self.outcome,
            includes=list(self.includes),
            excludes=list(self.excludes),
            examples=list(self.examples),
            tag_dependencies=list(self.tag_dependencies),
            also_in=list(self.also_in),
            governance=deepcopy(self.governance) if isinstance(self.governance, dict) else self.governance,
            facets={str(k): list(v) for k, v in self.facets.items()},
        )


def _copy_root_descriptions(raw: Mapping[str, Any]) -> dict[str, Any]:
    copied: dict[str, Any] = {}
    for key, val in raw.items():
        if isinstance(val, Mapping):
            copied[str(key)] = {str(k): v for k, v in val.items()}
        else:
            copied[str(key)] = val
    return copied


@dataclass
class SoulTree:
    version: int = SCHEMA_VERSION
    name: str = "omni-soul-tree"
    roots: list[str] = field(default_factory=lambda: list(VALID_ROOTS))
    nodes: list[SoulNode] = field(default_factory=list)
    root_descriptions: dict[str, Any] = field(default_factory=dict)
    depth_budgets: dict[str, int] = field(default_factory=dict)

    def node_map(self) -> dict[str, SoulNode]:
        return {node.id: node for node in self.nodes}

    def get(self, node_id: str) -> Optional[SoulNode]:
        return self.node_map().get(node_id)

    def children_of(self, parent_id: Optional[str], category: Optional[str] = None) -> list[SoulNode]:
        children = [
            node
            for node in self.nodes
            if node.parent == parent_id and (category is None or node.category == category)
        ]
        return sorted(children, key=lambda n: n.id)

    def sorted_nodes(self) -> list[SoulNode]:
        """Deterministic DFS-preorder sorting grouped by root order, parents before children."""
        root_order = {root: idx for idx, root in enumerate(self.roots)}
        return sorted(
            self.nodes,
            key=lambda n: (root_order.get(n.category, len(root_order)), tuple(n.id.split("/"))),
        )

    def path_names(self, node_id: str) -> list[str]:
        """Return display-name path from top-level branch down to `node_id`."""
        nodes = self.node_map()
        if node_id not in nodes:
            raise ValueError(f"Unknown node id: {node_id!r}")
        names: list[str] = []
        seen: set[str] = set()
        current: Optional[str] = node_id
        while current is not None:
            if current in seen:
                raise ValueError(f"Cycle detected while resolving path for {node_id!r}")
            seen.add(current)
            node = nodes.get(current)
            if node is None:
                raise ValueError(f"Missing parent {current!r} for node {node_id!r}")
            names.append(node.name)
            current = node.parent
        names.reverse()
        return names

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "version": self.version,
            "name": self.name,
            "roots": list(self.roots),
        }
        if self.root_descriptions:
            ordered_rd: dict[str, Any] = {}
            for root in self.roots:
                if root in self.root_descriptions:
                    ordered_rd[root] = self.root_descriptions[root]
            for root, val in self.root_descriptions.items():
                if root not in ordered_rd:
                    ordered_rd[root] = val
            payload["root_descriptions"] = _copy_root_descriptions(ordered_rd)
        if self.depth_budgets:
            ordered_db: dict[str, int] = {}
            for root in self.roots:
                if root in self.depth_budgets:
                    ordered_db[root] = int(self.depth_budgets[root])
            for root, val in self.depth_budgets.items():
                if root not in ordered_db:
                    ordered_db[root] = int(val)
            payload["depth_budgets"] = ordered_db
        payload["nodes"] = [node.to_dict() for node in self.sorted_nodes()]
        return payload

    def copy(self) -> "SoulTree":
        return SoulTree(
            version=self.version,
            name=self.name,
            roots=list(self.roots),
            nodes=[node.copy() for node in self.nodes],
            root_descriptions=_copy_root_descriptions(self.root_descriptions),
            depth_budgets={str(k): int(v) for k, v in self.depth_budgets.items()},
        )


class _IndentedSafeDumper(yaml.SafeDumper):
    """SafeDumper that indents sequence items under mapping keys for clean, standard YAML diffs."""

    def increase_indent(self, flow: bool = False, indentless: bool = False):
        return super().increase_indent(flow, False)


@dataclass(frozen=True)
class SoulTreePack:
    """Declarative Soul Tree Pack directory bundle (soul-tree-pack.json + tree.yaml + optional metadata)."""

    pack_dir: Path
    name: str
    tree_path: Path
    manifest_path: Path
    pack_version: int = 1
    description: str = ""
    snapshots_dir: Optional[Path] = None
    drift_policy_path: Optional[Path] = None
    manifest: dict[str, Any] = field(default_factory=dict)
    catalog_path: Optional[Path] = None
    dokim_path: Optional[Path] = None
    # Identity (pack format 2). tree_id names the tree across versions; (tree_id, version) names one
    # immutable release; schema_version is the tree YAML's schema.
    tree_id: Optional[str] = None
    version: Optional[str] = None
    owner: Optional[str] = None
    schema_version: Optional[int] = None
    license: Optional[str] = None
    governance: dict[str, Any] = field(default_factory=dict)
    tree_files: tuple[str, ...] = ()

    @property
    def ref(self) -> Optional[str]:
        """``tree_id@version``, or None for a format 1 pack."""
        return f"{self.tree_id}@{self.version}" if self.tree_id and self.version else None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "pack_dir": str(self.pack_dir),
            "name": self.name,
            "pack_version": self.pack_version,
            "tree_id": self.tree_id,
            "version": self.version,
            "owner": self.owner,
            "schema_version": self.schema_version,
            "license": self.license,
            "governance": dict(self.governance),
            "description": self.description,
            "manifest_path": str(self.manifest_path),
            "tree_path": str(self.tree_path),
            "snapshots_dir": str(self.snapshots_dir) if self.snapshots_dir is not None else None,
            "drift_policy_path": str(self.drift_policy_path) if self.drift_policy_path is not None else None,
            "catalog_path": str(self.catalog_path) if self.catalog_path is not None else None,
            "dokim_path": str(self.dokim_path) if self.dokim_path is not None else None,
        }
        if self.tree_files:
            payload["tree_files"] = list(self.tree_files)
        return payload


def _resolve_pack_member(pack_root: Path, rel_path: str, *, field_name: str) -> Path:
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise ValueError(f"Soul Tree Pack {field_name!r} must be a non-empty relative path.")
    candidate = (pack_root / rel_path.strip()).resolve()
    resolved_root = pack_root.resolve()
    if candidate != resolved_root and resolved_root not in candidate.parents:
        raise ValueError(
            f"Soul Tree Pack {field_name!r} ({rel_path!r}) must stay within pack directory {resolved_root}."
        )
    return candidate


def _pack_identity(raw: Mapping[str, Any], manifest_path: Path) -> dict[str, Any]:
    """The identity fields of a format 2 manifest, checked; raises ValueError naming the field."""
    def text(key: str, *, required: bool) -> Optional[str]:
        value = raw.get(key)
        if value is None and not required:
            return None
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{manifest_path}: {key} must be a non-empty string.")
        return value.strip()

    tree_id = text("tree_id", required=True)
    if len(tree_id) > MAX_TREE_ID_LEN or not TREE_ID_RE.match(tree_id):
        raise ValueError(
            f"{manifest_path}: tree_id {tree_id!r} must be a lowercase slug (a-z, 0-9, hyphens), "
            f"at most {MAX_TREE_ID_LEN} characters."
        )
    version = text("version", required=True)
    if not SEMVER_RE.match(version):
        raise ValueError(f"{manifest_path}: version {version!r} must be semantic, e.g. 1.0.0.")
    schema_version = raw.get("schema_version")
    if schema_version not in SUPPORTED_SCHEMA_VERSIONS or isinstance(schema_version, bool):
        supported = ", ".join(str(v) for v in SUPPORTED_SCHEMA_VERSIONS)
        raise ValueError(f"{manifest_path}: schema_version must be one of ({supported}).")
    governance = raw.get("governance") or {}
    if not isinstance(governance, Mapping):
        raise ValueError(f"{manifest_path}: governance must be a JSON object.")
    forked = governance.get("forked_from")
    if forked is not None and not (
        isinstance(forked, Mapping)
        and isinstance(forked.get("tree_id"), str)
        and TREE_ID_RE.match(forked["tree_id"])
        and (forked.get("version") is None or SEMVER_RE.match(str(forked.get("version"))))
    ):
        raise ValueError(f"{manifest_path}: governance.forked_from must be {{tree_id, version}}.")
    for key in ("review", "contact"):
        if governance.get(key) is not None and not isinstance(governance[key], str):
            raise ValueError(f"{manifest_path}: governance.{key} must be a string.")
    return dict(tree_id=tree_id, version=version, owner=text("owner", required=True),
                schema_version=schema_version, license=text("license", required=False),
                governance=dict(governance))


def resolve_soul_tree_pack(pack_dir: Union[str, Path]) -> SoulTreePack:
    """Resolve and validate a declarative Soul Tree Pack directory."""
    root = Path(pack_dir).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Soul Tree Pack directory does not exist: {root}")
    manifest_path = root / PACK_MANIFEST_FILENAME
    if not manifest_path.is_file():
        raise FileNotFoundError(
            f"Soul Tree Pack directory {root} is missing required {PACK_MANIFEST_FILENAME}."
        )
    try:
        raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {manifest_path}: {exc}") from exc
    if not isinstance(raw_manifest, Mapping):
        raise ValueError(f"{manifest_path} must contain a JSON object.")

    pack_version_raw = raw_manifest.get("pack_version", 1)
    if not isinstance(pack_version_raw, int) or isinstance(pack_version_raw, bool) or pack_version_raw < 1:
        raise ValueError(f"{manifest_path}: pack_version must be a positive integer.")
    if pack_version_raw not in SUPPORTED_PACK_VERSIONS:
        supported = ", ".join(str(v) for v in SUPPORTED_PACK_VERSIONS)
        raise ValueError(f"{manifest_path}: pack_version {pack_version_raw} is not supported ({supported}).")
    identity = _pack_identity(raw_manifest, manifest_path) if pack_version_raw >= 2 else {}

    name = str(raw_manifest.get("name") or root.name).strip()
    if not name:
        raise ValueError(f"{manifest_path}: pack name must be non-empty.")

    tree_rel = str(raw_manifest.get("tree_file") or DEFAULT_PACK_TREE_FILE)
    tree_path = _resolve_pack_member(root, tree_rel, field_name="tree_file")
    if not tree_path.is_file():
        raise FileNotFoundError(f"Soul Tree Pack tree file not found: {tree_path}")

    raw_tree_files = raw_manifest.get("tree_files")
    tree_files: list[str] = []
    if raw_tree_files is not None:
        if not isinstance(raw_tree_files, list) or any(
            not isinstance(item, str) or not item.strip() for item in raw_tree_files
        ):
            raise ValueError(f"{manifest_path}: tree_files must be a list of relative file paths.")
        for item in raw_tree_files:
            resolved_member = _resolve_pack_member(root, item, field_name="tree_files")
            if not resolved_member.is_file():
                raise FileNotFoundError(f"Soul Tree Pack shard file not found: {resolved_member}")
            tree_files.append(item.strip())

    snapshots_dir: Optional[Path] = None
    if raw_manifest.get("snapshots_dir"):
        snapshots_dir = _resolve_pack_member(
            root, str(raw_manifest["snapshots_dir"]), field_name="snapshots_dir"
        )
    elif (root / DEFAULT_PACK_SNAPSHOTS_DIR).is_dir():
        snapshots_dir = (root / DEFAULT_PACK_SNAPSHOTS_DIR).resolve()

    drift_policy_path: Optional[Path] = None
    if raw_manifest.get("drift_policy"):
        cand_policy = _resolve_pack_member(
            root, str(raw_manifest["drift_policy"]), field_name="drift_policy"
        )
        if not cand_policy.is_file():
            raise FileNotFoundError(f"Soul Tree Pack drift_policy file not found: {cand_policy}")
        drift_policy_path = cand_policy
    elif (root / DEFAULT_PACK_DRIFT_POLICY_FILE).is_file():
        drift_policy_path = (root / DEFAULT_PACK_DRIFT_POLICY_FILE).resolve()

    catalog_path: Optional[Path] = None
    if raw_manifest.get("catalog_file"):
        cand_catalog = _resolve_pack_member(
            root, str(raw_manifest["catalog_file"]), field_name="catalog_file"
        )
        if not cand_catalog.is_file():
            raise FileNotFoundError(f"Soul Tree Pack catalog_file not found: {cand_catalog}")
        catalog_path = cand_catalog
    elif (root / DEFAULT_PACK_CATALOG_FILE).is_file():
        catalog_path = (root / DEFAULT_PACK_CATALOG_FILE).resolve()

    dokim_path: Optional[Path] = None
    if raw_manifest.get("dokim_file"):
        dokim_path = _resolve_pack_member(root, str(raw_manifest["dokim_file"]), field_name="dokim_file")
        if not dokim_path.is_file():
            raise FileNotFoundError(f"Soul Tree Pack dokim_file not found: {dokim_path}")
    elif (root / DEFAULT_PACK_DOKIM_FILE).is_file():
        dokim_path = (root / DEFAULT_PACK_DOKIM_FILE).resolve()

    return SoulTreePack(
        pack_dir=root,
        name=name,
        tree_path=tree_path,
        manifest_path=manifest_path,
        pack_version=pack_version_raw,
        description=str(raw_manifest.get("description") or "").strip(),
        snapshots_dir=snapshots_dir,
        drift_policy_path=drift_policy_path,
        manifest=dict(raw_manifest),
        catalog_path=catalog_path,
        dokim_path=dokim_path,
        tree_files=tuple(tree_files),
        **identity,
    )


@dataclass(frozen=True)
class ActiveTreeResolution:
    """Unified active Soul Tree resolution result (OMNI-223).

    Precedence: explicit path > ATMA_SOUL_TREE_PACK > ATMA_SOUL_TREE_PATH >
    registry active package > bundled reference package.
    """

    tree_path: Path
    pack: Optional[SoulTreePack]
    tree_id: str
    tree_version: str
    source: str  # "explicit" | "env_pack" | "env_path" | "registry" | "bundled"


def _registry_active_pack(
    *,
    env: Mapping[str, str],
    registry_path: Optional[Union[str, Path]] = None,
) -> Optional[SoulTreePack]:
    """Return the active pack recorded in the registry when one is explicitly active."""
    repo_root = Path(__file__).resolve().parents[2]
    if registry_path is not None:
        reg_dir = Path(registry_path).expanduser()
    else:
        raw = (env.get("ATMA_SOUL_TREE_REGISTRY") or "").strip()
        reg_dir = Path(raw).expanduser() if raw else repo_root / ".omni-local" / "soul-trees"
    state_file = reg_dir / "registry.json"
    if not state_file.is_file():
        return None
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(state, Mapping):
        return None
    active = state.get("active")
    if not isinstance(active, Mapping):
        return None
    active_id = str(active.get("tree_id") or "").strip()
    active_ver = str(active.get("version") or "").strip()
    if not active_id or not active_ver:
        return None
    for raw_pkg in state.get("packages") or ():
        if (
            isinstance(raw_pkg, Mapping)
            and str(raw_pkg.get("tree_id") or "").strip() == active_id
            and str(raw_pkg.get("version") or "").strip() == active_ver
        ):
            rel = str(raw_pkg.get("path") or "").strip()
            if not rel:
                continue
            cand = (reg_dir / rel).resolve()
            resolved_reg = reg_dir.resolve()
            if (cand == resolved_reg or resolved_reg in cand.parents) and cand.is_dir():
                try:
                    return resolve_soul_tree_pack(cand)
                except (OSError, ValueError):
                    return None
    return None


def _bundled_pack_safe() -> Optional[SoulTreePack]:
    pack_dir = DEFAULT_TREE_PATH.parent
    if (pack_dir / PACK_MANIFEST_FILENAME).is_file():
        try:
            return resolve_soul_tree_pack(pack_dir)
        except (OSError, ValueError):
            return None
    return None


def resolve_runtime_tree(
    path: Optional[Union[str, Path]] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
    registry: Optional[Union[str, Path]] = None,
) -> ActiveTreeResolution:
    """Resolve the active Soul Tree with canonical precedence across CLI and runtime."""
    env_map = os.environ if env is None else env
    if path is not None:
        cand = Path(path).expanduser()
        if cand.is_dir():
            pack = resolve_soul_tree_pack(cand)
            return ActiveTreeResolution(
                tree_path=pack.tree_path,
                pack=pack,
                tree_id=pack.tree_id or pack.name,
                tree_version=pack.version or "",
                source="explicit",
            )
        return ActiveTreeResolution(
            tree_path=cand,
            pack=None,
            tree_id="omni-soul-tree",
            tree_version="",
            source="explicit",
        )
    pack_env = (env_map.get("ATMA_SOUL_TREE_PACK") or "").strip()
    if pack_env:
        pack = resolve_soul_tree_pack(pack_env)
        return ActiveTreeResolution(
            tree_path=pack.tree_path,
            pack=pack,
            tree_id=pack.tree_id or pack.name,
            tree_version=pack.version or "",
            source="env_pack",
        )
    tree_env = (env_map.get("ATMA_SOUL_TREE_PATH") or "").strip()
    if tree_env:
        return ActiveTreeResolution(
            tree_path=Path(tree_env).expanduser(),
            pack=None,
            tree_id="omni-soul-tree",
            tree_version="",
            source="env_path",
        )
    reg_pack = _registry_active_pack(env=env_map, registry_path=registry)
    if reg_pack is not None:
        return ActiveTreeResolution(
            tree_path=reg_pack.tree_path,
            pack=reg_pack,
            tree_id=reg_pack.tree_id or reg_pack.name,
            tree_version=reg_pack.version or "",
            source="registry",
        )
    bundled = _bundled_pack_safe()
    return ActiveTreeResolution(
        tree_path=bundled.tree_path if bundled is not None else DEFAULT_TREE_PATH,
        pack=bundled,
        tree_id=(bundled.tree_id or bundled.name) if bundled is not None else "omni-soul-tree",
        tree_version=(bundled.version or "") if bundled is not None else "",
        source="bundled",
    )


def resolve_active_pack(
    path: Optional[Union[str, Path]] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
    registry: Optional[Union[str, Path]] = None,
) -> Optional[SoulTreePack]:
    """Return the active SoulTreePack from explicit path, env, registry, or None for bare YAML."""
    res = resolve_runtime_tree(path, env=env, registry=registry)
    if path is None and res.source == "bundled":
        # Preserve legacy behavior: callers passing no path get None unless a pack override/registry is active.
        return None
    return res.pack


def resolve_tree_path(
    path: Optional[Union[str, Path]] = None,
    *,
    env: Optional[Mapping[str, str]] = None,
    registry: Optional[Union[str, Path]] = None,
) -> Path:
    """Resolve Soul Tree YAML path via explicit > ATMA_SOUL_TREE_PACK > ATMA_SOUL_TREE_PATH > registry > bundled."""
    return resolve_runtime_tree(path, env=env, registry=registry).tree_path


def shard_rel_path(node: SoulNode) -> str:
    """Return the canonical per-L1 shard path relative to the tree index YAML."""
    parts = [p for p in node.id.split("/") if p]
    l1_slug = parts[1] if len(parts) >= 2 else slugify(node.name)
    return f"tree/{node.category}/{l1_slug}.yaml"


def _resolve_shard_path(base_dir: Path, rel_path: str) -> Path:
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise ValueError(f"Soul Tree shard path must be a non-empty relative path, got {rel_path!r}.")
    clean = rel_path.strip()
    if os.path.isabs(clean):
        raise ValueError(f"Soul Tree shard path {clean!r} must be relative, not absolute.")
    resolved_base = base_dir.resolve()
    candidate = (resolved_base / clean).resolve()
    if candidate != resolved_base and resolved_base not in candidate.parents:
        raise ValueError(f"Soul Tree shard path {clean!r} escapes tree directory {resolved_base}.")
    return candidate


def read_tree_shards(path: Union[str, Path]) -> list[str]:
    """Return the declared relative ``shards`` list from a Soul Tree index YAML, if any."""
    target = resolve_tree_path(path)
    if not target.is_file():
        return []
    try:
        with target.open("r", encoding="utf-8") as fh:
            data = yaml.load(fh, Loader=SAFE_LOADER)
    except yaml.YAMLError:
        return []
    if not isinstance(data, Mapping):
        return []
    raw_shards = data.get("shards")
    if not isinstance(raw_shards, list):
        return []
    return [str(s).strip() for s in raw_shards if isinstance(s, str) and s.strip()]


def load_tree(path: Optional[Union[str, Path]] = None) -> SoulTree:
    """Load a SoulTree from a YAML file or Soul Tree Pack (defaults to ATMA_SOUL_TREE_PACK/PATH or canonical YAML)."""
    target = resolve_tree_path(path)
    try:
        with target.open("r", encoding="utf-8") as fh:
            data = yaml.load(fh, Loader=SAFE_LOADER)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML in {target}: {exc}") from exc
    if not isinstance(data, Mapping):
        raise ValueError(f"Soul Tree YAML must be a mapping at top level: {target}")
    raw_roots = data.get("roots")
    if raw_roots is None:
        roots: list[str] = []
    elif isinstance(raw_roots, list):
        roots = [str(r) for r in raw_roots]
    else:
        raise ValueError("Soul Tree 'roots' must be a list.")
    raw_root_desc = data.get("root_descriptions")
    if raw_root_desc is None:
        root_descriptions: dict[str, Any] = {}
    elif isinstance(raw_root_desc, Mapping):
        root_descriptions = _copy_root_descriptions(raw_root_desc)
    else:
        raise ValueError("Soul Tree 'root_descriptions' must be a mapping.")
    raw_depth_budgets = data.get("depth_budgets")
    depth_budgets: dict[str, int] = {}
    if raw_depth_budgets is not None:
        if not isinstance(raw_depth_budgets, Mapping):
            raise ValueError("Soul Tree 'depth_budgets' must be a mapping of root -> max depth int.")
        for rk, rv in raw_depth_budgets.items():
            if not isinstance(rv, int) or isinstance(rv, bool):
                raise ValueError(f"Soul Tree depth_budgets[{rk!r}] must be an integer, got {rv!r}.")
            depth_budgets[str(rk)] = rv
    raw_nodes = data.get("nodes")
    if raw_nodes is None:
        nodes: list[SoulNode] = []
    elif isinstance(raw_nodes, list):
        nodes = [SoulNode.from_dict(item) for item in raw_nodes]
    else:
        raise ValueError("Soul Tree 'nodes' must be a list.")
    raw_shards = data.get("shards")
    if raw_shards is not None:
        if not isinstance(raw_shards, list):
            raise ValueError("Soul Tree 'shards' must be a list of relative YAML paths.")
        for shard_entry in raw_shards:
            if not isinstance(shard_entry, str) or not shard_entry.strip():
                raise ValueError(f"Soul Tree shard entry must be a non-empty string, got {shard_entry!r}.")
            shard_file = _resolve_shard_path(target.parent, shard_entry)
            if not shard_file.is_file():
                raise FileNotFoundError(f"Soul Tree shard file not found: {shard_file}")
            try:
                with shard_file.open("r", encoding="utf-8") as sfh:
                    shard_data = yaml.load(sfh, Loader=SAFE_LOADER)
            except yaml.YAMLError as exc:
                raise ValueError(f"Invalid YAML in shard {shard_file}: {exc}") from exc
            if not isinstance(shard_data, Mapping):
                raise ValueError(f"Soul Tree shard YAML must be a mapping at top level: {shard_file}")
            shard_nodes = shard_data.get("nodes")
            if shard_nodes is None:
                continue
            if not isinstance(shard_nodes, list):
                raise ValueError(f"Soul Tree shard 'nodes' must be a list in {shard_file}.")
            nodes.extend(SoulNode.from_dict(item) for item in shard_nodes)
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        version_val = -1
    else:
        version_val = version
    name = "" if data.get("name") is None else str(data.get("name"))
    return SoulTree(
        version=version_val,
        name=name,
        roots=roots,
        nodes=nodes,
        root_descriptions=root_descriptions,
        depth_budgets=depth_budgets,
    )


def _dump_yaml(payload: Mapping[str, Any]) -> str:
    return yaml.dump(
        payload,
        Dumper=_IndentedSafeDumper,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=120,
    )


def save_tree(
    tree: SoulTree,
    path: Optional[Union[str, Path]] = None,
    *,
    validate: bool = True,
    sharded: Optional[bool] = None,
) -> Path:
    """Write a SoulTree to YAML with deterministic ordering for clean PR diffs.

    When ``sharded=True`` (or when overwriting an existing index YAML that already declares
    ``shards`` and ``sharded is None``), writes one YAML file per L1 branch under
    ``tree/<root>/<l1-slug>.yaml`` and writes the header index YAML listing ``shards``.
    """
    if validate:
        errors = validate_tree(tree)
        if errors:
            raise ValueError("Cannot save invalid Soul Tree:\n- " + "\n- ".join(errors))
    target = resolve_tree_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)

    existing_shards: list[str] = []
    if target.is_file():
        existing_shards = read_tree_shards(target)
    use_sharded = bool(existing_shards) if sharded is None else bool(sharded)

    if not use_sharded:
        target.write_text(_dump_yaml(tree.to_dict()), encoding="utf-8")
        return target

    grouped: dict[str, list[dict[str, Any]]] = {}
    for node in tree.sorted_nodes():
        rel = shard_rel_path(node)
        grouped.setdefault(rel, []).append(node.to_dict())

    shard_rels = list(grouped.keys())
    for rel, node_dicts in grouped.items():
        shard_path = _resolve_shard_path(target.parent, rel)
        shard_path.parent.mkdir(parents=True, exist_ok=True)
        shard_path.write_text(_dump_yaml({"nodes": node_dicts}), encoding="utf-8")

    # Remove stale shard files that were previously declared or sit under tree/<root>/
    new_rel_set = set(shard_rels)
    stale_rels = [rel for rel in existing_shards if rel not in new_rel_set]
    tree_subdir = (target.parent / "tree").resolve()
    for rel in stale_rels:
        stale_path = _resolve_shard_path(target.parent, rel)
        if stale_path.is_file():
            stale_path.unlink()
            # Clean empty root subdirectory if nothing remains
            parent = stale_path.parent
            if parent != tree_subdir and tree_subdir in parent.parents and not any(parent.iterdir()):
                parent.rmdir()
    if tree_subdir.is_dir():
        for extra in sorted(tree_subdir.rglob("*.yaml")):
            rel_posix = extra.relative_to(target.parent.resolve()).as_posix()
            if rel_posix not in new_rel_set:
                extra.unlink()
                parent = extra.parent
                if parent != tree_subdir and tree_subdir in parent.parents and not any(parent.iterdir()):
                    parent.rmdir()

    header = tree.to_dict()
    header.pop("nodes", None)
    header["shards"] = shard_rels
    target.write_text(_dump_yaml(header), encoding="utf-8")
    return target


def validate_tree(tree: SoulTree) -> list[str]:
    """Validate SoulTree invariants (v1 and v2) and return a list of error strings (empty if valid)."""
    errors: list[str] = []

    if tree.version not in SUPPORTED_SCHEMA_VERSIONS:
        supported = ", ".join(str(v) for v in SUPPORTED_SCHEMA_VERSIONS)
        errors.append(f"Unsupported Soul Tree version {tree.version!r}; expected one of ({supported}).")

    if not isinstance(tree.name, str) or not tree.name.strip():
        errors.append("Soul Tree 'name' must be a non-empty string.")

    if not tree.roots:
        errors.append("Soul Tree 'roots' must not be empty.")
    seen_roots: set[str] = set()
    for root in tree.roots:
        if root not in VALID_ROOTS:
            errors.append(f"Invalid root {root!r}; allowed roots are {', '.join(VALID_ROOTS)}.")
        if root in seen_roots:
            errors.append(f"Duplicate root {root!r}.")
        seen_roots.add(root)

    if not isinstance(tree.root_descriptions, dict):
        errors.append("Soul Tree 'root_descriptions' must be a mapping.")
    else:
        for root_key, spec in tree.root_descriptions.items():
            if root_key not in seen_roots:
                errors.append(
                    f"root_descriptions entry {root_key!r} is not in declared roots {tree.roots!r}."
                )
            if isinstance(spec, str):
                if not spec.strip():
                    errors.append(f"root_descriptions[{root_key!r}] must be non-empty.")
            elif isinstance(spec, Mapping):
                desc = spec.get("description")
                if not isinstance(desc, str) or not desc.strip():
                    errors.append(f"root_descriptions[{root_key!r}].description must be a non-empty string.")
                if "outcome" in spec and spec["outcome"] is not None:
                    if not isinstance(spec["outcome"], str) or not spec["outcome"].strip():
                        errors.append(f"root_descriptions[{root_key!r}].outcome must be a non-empty string.")
            else:
                errors.append(
                    f"root_descriptions[{root_key!r}] must be a non-empty string or mapping with description/outcome."
                )

    if not isinstance(tree.depth_budgets, dict):
        errors.append("Soul Tree 'depth_budgets' must be a mapping of root -> integer (1..5).")
    else:
        for root_key, budget in tree.depth_budgets.items():
            if root_key not in seen_roots:
                errors.append(
                    f"depth_budgets entry {root_key!r} is not in declared roots {tree.roots!r}."
                )
            if not isinstance(budget, int) or isinstance(budget, bool) or not 1 <= budget <= 5:
                errors.append(
                    f"depth_budgets[{root_key!r}] must be an integer in 1..5 (got {budget!r})."
                )

    nodes_by_id: dict[str, SoulNode] = {}
    for idx, node in enumerate(tree.nodes):
        label = node.id or f"nodes[{idx}]"
        if not node.id or not isinstance(node.id, str):
            errors.append(f"Node at index {idx} has an empty id.")
        elif node.id in nodes_by_id:
            errors.append(f"Duplicate node id {node.id!r}.")
        else:
            nodes_by_id[node.id] = node

        if node.category not in seen_roots:
            errors.append(
                f"Node {label!r} has category {node.category!r} which is not in declared roots {tree.roots!r}."
            )

        if not isinstance(node.name, str) or not node.name.strip():
            errors.append(f"Node {label!r} must have a non-empty name.")
        elif len(node.name.strip()) > MAX_TAG_NAME_LEN:
            errors.append(
                f"Node {label!r} name exceeds {MAX_TAG_NAME_LEN} characters ({len(node.name.strip())})."
            )

        if not isinstance(node.description, str) or not node.description.strip():
            errors.append(f"Node {label!r} must have a non-empty description.")

        if not isinstance(node.outcome, str) or not node.outcome.strip():
            errors.append(f"Node {label!r} must have a non-empty outcome.")

        if not isinstance(node.includes, list) or any(
            not isinstance(item, str) or not item.strip() for item in node.includes
        ):
            errors.append(f"Node {label!r} includes must be a list of non-empty strings.")

        if not isinstance(node.excludes, list) or any(
            not isinstance(item, str) or not item.strip() for item in node.excludes
        ):
            errors.append(f"Node {label!r} excludes must be a list of non-empty strings.")

        if not isinstance(node.examples, list) or any(
            not isinstance(ex, str) or not ex.strip() for ex in node.examples
        ):
            errors.append(f"Node {label!r} examples must be a list of non-empty strings.")

        if not isinstance(node.tag_dependencies, list) or any(
            not isinstance(dep, str) or not dep.strip() for dep in node.tag_dependencies
        ):
            errors.append(f"Node {label!r} tag_dependencies must be a list of non-empty node ids.")
        elif len(set(node.tag_dependencies)) != len(node.tag_dependencies):
            errors.append(f"Node {label!r} tag_dependencies contains duplicate entries.")

        if node.governance is not None and not isinstance(node.governance, dict):
            errors.append(f"Node {label!r} governance must be null or a mapping.")

        if not isinstance(node.facets, dict):
            errors.append(f"Node {label!r} facets must be a mapping of facet key -> list of strings.")
        else:
            for fk, fv in node.facets.items():
                if fk not in VALID_FACET_KEYS:
                    errors.append(
                        f"Node {label!r} facets has invalid key {fk!r}; "
                        f"allowed keys are {', '.join(VALID_FACET_KEYS)}."
                    )
                if not isinstance(fv, list) or any(
                    not isinstance(item, str) or not item.strip() for item in fv
                ):
                    errors.append(f"Node {label!r} facets[{fk!r}] must be a list of non-empty strings.")
                else:
                    folded = [item.strip().casefold() for item in fv]
                    if len(set(folded)) != len(folded):
                        errors.append(f"Node {label!r} facets[{fk!r}] contains duplicate entries.")

        # Validate canonical slug id format: category/seg1[/seg2...]
        if node.id:
            parts = node.id.split("/")
            if len(parts) < 2:
                errors.append(f"Node id {node.id!r} must be at least '<category>/<slug>'.")
            else:
                if parts[0] != node.category:
                    errors.append(
                        f"Node id {node.id!r} prefix {parts[0]!r} does not match category {node.category!r}."
                    )
                for seg in parts:
                    if not SLUG_SEGMENT_RE.match(seg):
                        errors.append(
                            f"Node id {node.id!r} contains invalid slug segment {seg!r}."
                        )
                if node.parent is None and len(parts) != 2:
                    errors.append(
                        f"Top-level node {node.id!r} has parent=null so id must have 2 segments '<category>/<slug>'."
                    )
                elif node.parent is not None:
                    expected_prefix = f"{node.parent}/"
                    if not node.id.startswith(expected_prefix) or "/" in node.id[len(expected_prefix):]:
                        errors.append(
                            f"Node id {node.id!r} must be '<parent>/<slug>' under parent {node.parent!r}."
                        )

    # Parent existence, category consistency, and sibling uniqueness
    siblings: dict[tuple[str, Optional[str], str], str] = {}
    for node in tree.nodes:
        if node.parent is not None:
            if node.parent == node.id:
                errors.append(f"Node {node.id!r} cannot be its own parent.")
            elif node.parent not in nodes_by_id:
                errors.append(f"Node {node.id!r} references missing parent {node.parent!r}.")
            else:
                parent_node = nodes_by_id[node.parent]
                if parent_node.category != node.category:
                    errors.append(
                        f"Node {node.id!r} (category {node.category!r}) cannot have parent "
                        f"{parent_node.id!r} in category {parent_node.category!r}."
                    )

        sibling_key = (node.category, node.parent, node.name.strip().casefold())
        if sibling_key in siblings:
            errors.append(
                f"Duplicate sibling name {node.name!r} under parent {node.parent or node.category!r} "
                f"(conflicts with {siblings[sibling_key]!r})."
            )
        else:
            siblings[sibling_key] = node.id

    # Cycle detection (parent hierarchy)
    reported_cycles: set[str] = set()
    for node in tree.nodes:
        visited: list[str] = []
        visited_set: set[str] = set()
        current: Optional[str] = node.id
        while current is not None:
            if current in visited_set:
                cycle_nodes = visited[visited.index(current):]
                cycle_sig = ",".join(sorted(cycle_nodes))
                if cycle_sig not in reported_cycles:
                    reported_cycles.add(cycle_sig)
                    errors.append(f"Cycle detected involving nodes: {' -> '.join(cycle_nodes + [current])}.")
                break
            visited.append(current)
            visited_set.add(current)
            cur_node = nodes_by_id.get(current)
            if cur_node is None:
                break
            current = cur_node.parent

    # Tag dependency targets must exist and must not self-reference
    for node in tree.nodes:
        for dep in node.tag_dependencies:
            if dep == node.id:
                errors.append(f"Node {node.id!r} tag_dependencies cannot reference itself.")
            elif dep not in nodes_by_id:
                errors.append(f"Node {node.id!r} tag_dependencies references unknown node {dep!r}.")
        if len(set(node.also_in)) != len(node.also_in):
            errors.append(f"Node {node.id!r} also_in contains duplicate entries.")
        for other in node.also_in:
            home = nodes_by_id.get(other)
            if home is None:
                errors.append(f"Node {node.id!r} also_in references unknown node {other!r}.")
            elif home.category == node.category:
                errors.append(f"Node {node.id!r} also_in {other!r} is in the same root; it must name another root.")

    # Typed governance validation and prerequisite DAG acyclicity
    prereq_edges: dict[str, list[str]] = {}
    for node in tree.nodes:
        if isinstance(node.governance, dict):
            gov_errors, node_prereqs = _validate_governance(node, nodes_by_id)
            errors.extend(gov_errors)
            if node_prereqs:
                prereq_edges[node.id] = node_prereqs

    if prereq_edges:
        errors.extend(_detect_prerequisite_cycles(prereq_edges))

    return errors


def _validate_governance(
    node: SoulNode,
    nodes_by_id: Mapping[str, SoulNode],
) -> tuple[list[str], list[str]]:
    """Validate optional typed `SoulNode.governance` contract (v2 backward-compatible)."""
    errors: list[str] = []
    prereq_targets: list[str] = []
    label = node.id or node.name or "<node>"
    gov = node.governance
    if not isinstance(gov, dict):
        return [f"Node {label!r} governance must be null or a mapping."], []

    unknown_top = sorted(set(gov.keys()) - ALLOWED_GOVERNANCE_KEYS)
    if unknown_top:
        errors.append(
            f"Node {label!r} governance has unknown key(s): {', '.join(unknown_top)}."
        )

    progress_mode = gov.get("progress_mode")
    if progress_mode not in VALID_PROGRESS_MODES:
        errors.append(
            f"Node {label!r} governance.progress_mode must be one of {', '.join(VALID_PROGRESS_MODES)} "
            f"(got {progress_mode!r})."
        )

    requires_mastery = progress_mode in ("mastery", "dual")

    modalities = gov.get("modalities")
    if modalities is not None:
        if not isinstance(modalities, list) or any(
            not isinstance(m, str) or not MODALITY_SLUG_RE.match(m.strip())
            for m in modalities
        ):
            errors.append(
                f"Node {label!r} governance.modalities must be a list of lowercase slug strings."
            )
        elif len(set(modalities)) != len(modalities):
            errors.append(f"Node {label!r} governance.modalities contains duplicate entries.")
    if requires_mastery and (not isinstance(modalities, list) or len(modalities) == 0):
        errors.append(
            f"Node {label!r} governance.modalities must be a non-empty list when progress_mode is {progress_mode!r}."
        )

    dokim = gov.get("dokim")
    if dokim is not None:
        if not isinstance(dokim, dict):
            errors.append(f"Node {label!r} governance.dokim must be a mapping.")
        else:
            unknown_dokim = sorted(set(dokim.keys()) - ALLOWED_DOKIM_KEYS)
            if unknown_dokim:
                errors.append(
                    f"Node {label!r} governance.dokim has unknown key(s): {', '.join(unknown_dokim)}."
                )
            ev_modes = dokim.get("evidence_modes")
            if ev_modes is not None:
                if not isinstance(ev_modes, list) or not ev_modes or any(
                    not isinstance(m, str) or m not in VALID_EVIDENCE_MODES for m in ev_modes
                ):
                    errors.append(
                        f"Node {label!r} governance.dokim.evidence_modes must be a non-empty list of "
                        f"({', '.join(VALID_EVIDENCE_MODES)})."
                    )
            signals = dokim.get("participation_signals")
            if signals is not None:
                if not isinstance(signals, list) or any(
                    not isinstance(s, str) or not MODALITY_SLUG_RE.match(s.strip()) for s in signals
                ):
                    errors.append(
                        f"Node {label!r} governance.dokim.participation_signals must be a list of lowercase slug strings."
                    )
            mra = dokim.get("mastery_requires_assessment")
            if mra is not None and not isinstance(mra, bool):
                errors.append(
                    f"Node {label!r} governance.dokim.mastery_requires_assessment must be a boolean."
                )
            prr = dokim.get("production_rubric_required")
            if prr is not None and not isinstance(prr, bool):
                errors.append(
                    f"Node {label!r} governance.dokim.production_rubric_required must be a boolean."
                )
            if requires_mastery and mra is not True:
                errors.append(
                    f"Node {label!r} governance.dokim.mastery_requires_assessment must be true "
                    f"when progress_mode is {progress_mode!r}."
                )
    elif requires_mastery:
        errors.append(
            f"Node {label!r} governance.dokim is required with mastery_requires_assessment: true "
            f"when progress_mode is {progress_mode!r}."
        )

    dharma = gov.get("dharma")
    if dharma is not None:
        if not isinstance(dharma, dict):
            errors.append(f"Node {label!r} governance.dharma must be a mapping.")
        else:
            unknown_dharma = sorted(set(dharma.keys()) - ALLOWED_DHARMA_KEYS)
            if unknown_dharma:
                errors.append(
                    f"Node {label!r} governance.dharma has unknown key(s): {', '.join(unknown_dharma)}."
                )
            rec_kind = dharma.get("recommended_kind")
            if rec_kind is not None and rec_kind not in VALID_DHARMA_KINDS:
                errors.append(
                    f"Node {label!r} governance.dharma.recommended_kind must be one of "
                    f"{', '.join(VALID_DHARMA_KINDS)} (got {rec_kind!r})."
                )
            micro = dharma.get("supports_micro_goal_session")
            if micro is not None and not isinstance(micro, bool):
                errors.append(
                    f"Node {label!r} governance.dharma.supports_micro_goal_session must be a boolean."
                )

    prereqs = gov.get("prerequisites")
    if prereqs is not None:
        if not isinstance(prereqs, list):
            errors.append(f"Node {label!r} governance.prerequisites must be a list.")
        else:
            seen_targets: set[str] = set()
            for idx, item in enumerate(prereqs):
                if not isinstance(item, dict):
                    errors.append(
                        f"Node {label!r} governance.prerequisites[{idx}] must be a mapping with 'node' and 'kind'."
                    )
                    continue
                unknown_p = sorted(set(item.keys()) - ALLOWED_PREREQ_KEYS)
                if unknown_p:
                    errors.append(
                        f"Node {label!r} governance.prerequisites[{idx}] has unknown key(s): {', '.join(unknown_p)}."
                    )
                target = item.get("node")
                kind = item.get("kind")
                if not isinstance(target, str) or not target.strip():
                    errors.append(
                        f"Node {label!r} governance.prerequisites[{idx}].node must be a non-empty node id."
                    )
                elif target == node.id:
                    errors.append(f"Node {label!r} governance.prerequisites cannot reference itself.")
                elif target not in nodes_by_id:
                    errors.append(
                        f"Node {label!r} governance.prerequisites references unknown node {target!r}."
                    )
                elif target in seen_targets:
                    errors.append(
                        f"Node {label!r} governance.prerequisites contains duplicate target {target!r}."
                    )
                else:
                    seen_targets.add(target)
                    prereq_targets.append(target)
                if kind not in VALID_PREREQ_KINDS:
                    errors.append(
                        f"Node {label!r} governance.prerequisites[{idx}].kind must be one of "
                        f"{', '.join(VALID_PREREQ_KINDS)} (got {kind!r})."
                    )

    crefs = gov.get("curriculum_refs")
    if crefs is not None:
        if not isinstance(crefs, list) or any(
            not isinstance(ref, str) or not ref.strip() for ref in crefs
        ):
            errors.append(
                f"Node {label!r} governance.curriculum_refs must be a list of non-empty strings."
            )
        elif len(set(crefs)) != len(crefs):
            errors.append(f"Node {label!r} governance.curriculum_refs contains duplicate entries.")

    return errors, prereq_targets


def _detect_prerequisite_cycles(prereq_edges: Mapping[str, Sequence[str]]) -> list[str]:
    """Detect any cycle across `governance.prerequisites` directed edges."""
    errors: list[str] = []
    reported: set[tuple[str, ...]] = set()
    state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done
    stack: list[str] = []

    def dfs(nid: str) -> None:
        state[nid] = 1
        stack.append(nid)
        for dep in prereq_edges.get(nid, ()):
            dep_state = state.get(dep, 0)
            if dep_state == 1:
                cycle = stack[stack.index(dep):] + [dep]
                sig = tuple(sorted(set(cycle)))
                if sig not in reported:
                    reported.add(sig)
                    errors.append(
                        f"Prerequisite cycle detected involving nodes: {' -> '.join(cycle)}."
                    )
            elif dep_state == 0 and dep in prereq_edges:
                dfs(dep)
        stack.pop()
        state[nid] = 2

    for nid in sorted(prereq_edges):
        if state.get(nid, 0) == 0:
            dfs(nid)
    return errors


def tag_dependency_graph(tree: SoulTree) -> dict[str, list[str]]:
    """Return sorted adjacency lists of ``tag_dependencies`` cross-links for ``tree``."""
    return {
        node.id: sorted(node.tag_dependencies)
        for node in tree.sorted_nodes()
        if node.tag_dependencies
    }


def add_node(
    tree: SoulTree,
    *,
    name: str,
    category: str,
    parent: Optional[str] = None,
    description: str,
    outcome: str,
    examples: Iterable[str] = (),
    includes: Iterable[str] = (),
    excludes: Iterable[str] = (),
    tag_dependencies: Iterable[str] = (),
    governance: Optional[dict[str, Any]] = None,
    facets: Optional[Mapping[str, Iterable[str]]] = None,
) -> SoulNode:
    """Add a new node to `tree` (mutating `tree.nodes`) after enforcing all invariants."""
    clean_name = name.strip() if isinstance(name, str) else ""
    if not clean_name:
        raise ValueError("Node name must be non-empty.")
    if len(clean_name) > MAX_TAG_NAME_LEN:
        raise ValueError(f"Node name exceeds {MAX_TAG_NAME_LEN} characters.")
    if category not in tree.roots:
        raise ValueError(f"Invalid category {category!r}; must be one of {tree.roots!r}.")
    clean_desc = description.strip() if isinstance(description, str) else ""
    clean_outcome = outcome.strip() if isinstance(outcome, str) else ""
    if not clean_desc:
        raise ValueError("Node description must be non-empty.")
    if not clean_outcome:
        raise ValueError("Node outcome must be non-empty.")

    nodes = tree.node_map()
    clean_parent = None if parent in (None, "", "root", "none") else parent
    if clean_parent is not None:
        parent_node = nodes.get(clean_parent)
        if parent_node is None:
            raise ValueError(f"Parent node {clean_parent!r} does not exist.")
        if parent_node.category != category:
            raise ValueError(
                f"Parent node {clean_parent!r} belongs to category {parent_node.category!r}, not {category!r}."
            )

    slug = slugify(clean_name)
    node_id = f"{clean_parent}/{slug}" if clean_parent else f"{category}/{slug}"
    if node_id in nodes:
        raise ValueError(f"Node id {node_id!r} already exists.")

    for existing in tree.nodes:
        if (
            existing.category == category
            and existing.parent == clean_parent
            and existing.name.strip().casefold() == clean_name.casefold()
        ):
            raise ValueError(
                f"A sibling named {existing.name!r} already exists under {clean_parent or category!r}."
            )

    clean_examples = [str(ex).strip() for ex in examples if str(ex).strip()]
    clean_includes = [str(item).strip() for item in includes if str(item).strip()]
    clean_excludes = [str(item).strip() for item in excludes if str(item).strip()]
    clean_deps = [str(dep).strip() for dep in tag_dependencies if str(dep).strip()]
    clean_facets: dict[str, list[str]] = {}
    if facets:
        for fk, fv in facets.items():
            key = str(fk).strip().lower()
            vals = [str(item).strip() for item in fv if str(item).strip()]
            if vals:
                clean_facets[key] = vals
    node = SoulNode(
        id=node_id,
        name=clean_name,
        category=category,
        parent=clean_parent,
        description=clean_desc,
        outcome=clean_outcome,
        includes=clean_includes,
        excludes=clean_excludes,
        examples=clean_examples,
        tag_dependencies=clean_deps,
        governance=governance,
        facets=clean_facets,
    )
    tree.nodes.append(node)
    tree.nodes = tree.sorted_nodes()
    return node


def _descendant_ids(tree: SoulTree, root_id: str) -> set[str]:
    by_parent: dict[Optional[str], list[str]] = {}
    for node in tree.nodes:
        by_parent.setdefault(node.parent, []).append(node.id)
    descendants: set[str] = set()
    stack = list(by_parent.get(root_id, ()))
    while stack:
        current = stack.pop()
        if current in descendants:
            continue
        descendants.add(current)
        stack.extend(by_parent.get(current, ()))
    return descendants


def _rewrite_governance_prereqs(tree: SoulTree, id_map: Mapping[str, str]) -> None:
    """Rewrite `governance.prerequisites[*].node` references after move/rename."""
    if not id_map:
        return
    for node in tree.nodes:
        if not isinstance(node.governance, dict):
            continue
        prereqs = node.governance.get("prerequisites")
        if not isinstance(prereqs, list):
            continue
        for item in prereqs:
            if isinstance(item, dict) and item.get("node") in id_map:
                item["node"] = id_map[item["node"]]


def _rewrite_tag_dependencies(tree: SoulTree, id_map: Mapping[str, str]) -> None:
    """Rewrite node `tag_dependencies` references after move/rename."""
    if not id_map:
        return
    for node in tree.nodes:
        if node.tag_dependencies:
            node.tag_dependencies = [id_map.get(dep, dep) for dep in node.tag_dependencies]
        if node.also_in:
            node.also_in = [id_map.get(other, other) for other in node.also_in]


def _prune_tag_dependencies(tree: SoulTree, drop_ids: set[str]) -> None:
    """Prune node `tag_dependencies` references to removed node IDs."""
    if not drop_ids:
        return
    for node in tree.nodes:
        if node.tag_dependencies:
            node.tag_dependencies = [dep for dep in node.tag_dependencies if dep not in drop_ids]
        if node.also_in:
            node.also_in = [other for other in node.also_in if other not in drop_ids]


def _prune_governance_prereqs(tree: SoulTree, drop_ids: set[str]) -> None:
    """Prune `governance.prerequisites` references to removed node IDs."""
    if not drop_ids:
        return
    for node in tree.nodes:
        if not isinstance(node.governance, dict):
            continue
        prereqs = node.governance.get("prerequisites")
        if not isinstance(prereqs, list):
            continue
        kept = [
            item for item in prereqs
            if not (isinstance(item, dict) and item.get("node") in drop_ids)
        ]
        if len(kept) != len(prereqs):
            if kept:
                node.governance["prerequisites"] = kept
            else:
                node.governance.pop("prerequisites", None)


def move_node(tree: SoulTree, node_id: str, new_parent_id: Optional[str]) -> SoulTree:
    """Return a new SoulTree with `node_id` reparented under `new_parent_id` and descendant IDs rewritten."""
    nodes = tree.node_map()
    target = nodes.get(node_id)
    if target is None:
        raise ValueError(f"Unknown node id: {node_id!r}")

    clean_parent = None if new_parent_id in (None, "", "root", "none") else new_parent_id
    descendants = _descendant_ids(tree, node_id)

    if clean_parent is not None:
        if clean_parent == node_id:
            raise ValueError(f"Cannot move node {node_id!r} under itself.")
        if clean_parent in descendants:
            raise ValueError(f"Cannot move node {node_id!r} under its own descendant {clean_parent!r}.")
        parent_node = nodes.get(clean_parent)
        if parent_node is None:
            raise ValueError(f"Target parent {clean_parent!r} does not exist.")
        if parent_node.category != target.category:
            raise ValueError(
                f"Cannot move node {node_id!r} (category {target.category!r}) under "
                f"{clean_parent!r} (category {parent_node.category!r})."
            )

    if target.parent == clean_parent:
        return tree.copy()

    # Reject case-insensitive sibling collision at destination
    for existing in tree.nodes:
        if (
            existing.id != node_id
            and existing.category == target.category
            and existing.parent == clean_parent
            and existing.name.strip().casefold() == target.name.strip().casefold()
        ):
            raise ValueError(
                f"Destination {clean_parent or target.category!r} already has a sibling named {existing.name!r}."
            )

    slug = target.id.rsplit("/", 1)[-1]
    new_id = f"{clean_parent}/{slug}" if clean_parent else f"{target.category}/{slug}"
    subtree_ids = {node_id} | descendants
    if new_id in nodes and new_id not in subtree_ids:
        raise ValueError(f"Target node id {new_id!r} already exists.")

    old_prefix = f"{node_id}/"
    new_prefix = f"{new_id}/"
    updated_tree = tree.copy()
    id_map: dict[str, str] = {node_id: new_id}
    for node in updated_tree.nodes:
        if node.id == node_id:
            node.id = new_id
            node.parent = clean_parent
        elif node.id in descendants:
            rewritten = new_prefix + node.id[len(old_prefix):]
            id_map[node.id] = rewritten
            node.id = rewritten
            if node.parent == node_id:
                node.parent = new_id
            elif node.parent and node.parent.startswith(old_prefix):
                node.parent = new_prefix + node.parent[len(old_prefix):]

    _rewrite_governance_prereqs(updated_tree, id_map)
    _rewrite_tag_dependencies(updated_tree, id_map)
    updated_tree.nodes = updated_tree.sorted_nodes()
    errors = validate_tree(updated_tree)
    if errors:
        raise ValueError("Move produced an invalid Soul Tree: " + "; ".join(errors))
    return updated_tree


def rename_node(tree: SoulTree, node_id: str, new_name: str) -> SoulTree:
    """Return a new SoulTree with `node_id` renamed and its slug + descendant IDs updated."""
    nodes = tree.node_map()
    target = nodes.get(node_id)
    if target is None:
        raise ValueError(f"Unknown node id: {node_id!r}")

    clean_name = new_name.strip() if isinstance(new_name, str) else ""
    if not clean_name:
        raise ValueError("New node name must be non-empty.")
    if len(clean_name) > MAX_TAG_NAME_LEN:
        raise ValueError(f"New node name exceeds {MAX_TAG_NAME_LEN} characters.")

    for existing in tree.nodes:
        if (
            existing.id != node_id
            and existing.category == target.category
            and existing.parent == target.parent
            and existing.name.strip().casefold() == clean_name.casefold()
        ):
            raise ValueError(
                f"Sibling {existing.name!r} already exists under {target.parent or target.category!r}."
            )

    new_slug = slugify(clean_name)
    new_id = f"{target.parent}/{new_slug}" if target.parent else f"{target.category}/{new_slug}"
    descendants = _descendant_ids(tree, node_id)
    subtree_ids = {node_id} | descendants
    if new_id in nodes and new_id not in subtree_ids:
        raise ValueError(f"Renamed node id {new_id!r} conflicts with an existing node.")

    old_prefix = f"{node_id}/"
    new_prefix = f"{new_id}/"
    updated_tree = tree.copy()
    id_map: dict[str, str] = {}
    if new_id != node_id:
        id_map[node_id] = new_id
    for node in updated_tree.nodes:
        if node.id == node_id:
            node.name = clean_name
            node.id = new_id
        elif node.id in descendants:
            if new_id != node_id:
                rewritten = new_prefix + node.id[len(old_prefix):]
                id_map[node.id] = rewritten
                node.id = rewritten
                if node.parent == node_id:
                    node.parent = new_id
                elif node.parent and node.parent.startswith(old_prefix):
                    node.parent = new_prefix + node.parent[len(old_prefix):]

    _rewrite_governance_prereqs(updated_tree, id_map)
    _rewrite_tag_dependencies(updated_tree, id_map)
    updated_tree.nodes = updated_tree.sorted_nodes()
    errors = validate_tree(updated_tree)
    if errors:
        raise ValueError("Rename produced an invalid Soul Tree: " + "; ".join(errors))
    return updated_tree


def remove_node(tree: SoulTree, node_id: str, *, recursive: bool = False) -> SoulTree:
    """Return a new SoulTree with `node_id` removed. Refuses nodes with children unless recursive=True."""
    nodes = tree.node_map()
    if node_id not in nodes:
        raise ValueError(f"Unknown node id: {node_id!r}")

    descendants = _descendant_ids(tree, node_id)
    if descendants and not recursive:
        raise ValueError(
            f"Node {node_id!r} has {len(descendants)} descendant(s); pass recursive=True to remove the subtree."
        )

    drop_ids = {node_id} | descendants
    updated_tree = tree.copy()
    updated_tree.nodes = [n for n in updated_tree.nodes if n.id not in drop_ids]
    _prune_governance_prereqs(updated_tree, drop_ids)
    _prune_tag_dependencies(updated_tree, drop_ids)
    return updated_tree


def _node_field_diffs(old_node: SoulNode, new_node: SoulNode) -> dict[str, dict[str, Any]]:
    changes: dict[str, dict[str, Any]] = {}
    for attr in (
        "name", "category", "description", "outcome", "includes", "excludes",
        "examples", "tag_dependencies", "governance", "facets",
    ):
        old_val = getattr(old_node, attr)
        new_val = getattr(new_node, attr)
        if old_val != new_val:
            changes[attr] = {"old": old_val, "new": new_val}
    return changes


def diff_trees(old_tree: SoulTree, new_tree: SoulTree) -> dict[str, Any]:
    """Compare two SoulTrees and return added, removed, moved, and modified nodes."""
    old_map = old_tree.node_map()
    new_map = new_tree.node_map()

    added: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    moved: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []

    shared_ids = sorted(set(old_map) & set(new_map))
    for nid in shared_ids:
        old_n = old_map[nid]
        new_n = new_map[nid]
        if old_n.parent != new_n.parent:
            moved.append(
                {
                    "old_id": old_n.id,
                    "new_id": new_n.id,
                    "name": new_n.name,
                    "category": new_n.category,
                    "old_parent": old_n.parent,
                    "new_parent": new_n.parent,
                }
            )
        changes = _node_field_diffs(old_n, new_n)
        if changes:
            modified.append({"id": nid, "changes": changes})

    only_old = [old_map[nid] for nid in sorted(set(old_map) - set(new_map))]
    only_new = [new_map[nid] for nid in sorted(set(new_map) - set(old_map))]

    # Match reparented nodes whose IDs changed with their parent path (same category + case-insensitive name).
    old_by_key: dict[tuple[str, str], list[SoulNode]] = {}
    new_by_key: dict[tuple[str, str], list[SoulNode]] = {}
    for n in only_old:
        old_by_key.setdefault((n.category, n.name.strip().casefold()), []).append(n)
    for n in only_new:
        new_by_key.setdefault((n.category, n.name.strip().casefold()), []).append(n)

    matched_old_ids: set[str] = set()
    matched_new_ids: set[str] = set()
    for key in sorted(set(old_by_key) & set(new_by_key)):
        if len(old_by_key[key]) == 1 and len(new_by_key[key]) == 1:
            old_n = old_by_key[key][0]
            new_n = new_by_key[key][0]
            matched_old_ids.add(old_n.id)
            matched_new_ids.add(new_n.id)
            moved.append(
                {
                    "old_id": old_n.id,
                    "new_id": new_n.id,
                    "name": new_n.name,
                    "category": new_n.category,
                    "old_parent": old_n.parent,
                    "new_parent": new_n.parent,
                }
            )
            changes = _node_field_diffs(old_n, new_n)
            if changes:
                modified.append({"id": new_n.id, "old_id": old_n.id, "changes": changes})

    for n in only_old:
        if n.id not in matched_old_ids:
            removed.append({"id": n.id, "name": n.name, "category": n.category, "parent": n.parent})

    for n in only_new:
        if n.id not in matched_new_ids:
            added.append({"id": n.id, "name": n.name, "category": n.category, "parent": n.parent})

    return {
        "old_tree": old_tree.name,
        "new_tree": new_tree.name,
        "added": added,
        "removed": removed,
        "moved": moved,
        "modified": modified,
        "summary": {
            "added": len(added),
            "removed": len(removed),
            "moved": len(moved),
            "modified": len(modified),
        },
    }


def render_text(tree: SoulTree, category: Optional[str] = None, *, show_governance: bool = False) -> str:
    """Render a clean ASCII hierarchy view of the Soul Tree."""
    if category is not None:
        if category not in tree.roots:
            raise ValueError(f"Unknown category {category!r}; valid roots: {', '.join(tree.roots)}.")
        roots_to_show = [category]
    else:
        roots_to_show = list(tree.roots)

    lines: list[str] = [f"{tree.name} (v{tree.version}, {len(tree.nodes)} nodes)"]

    def walk(cat: str, parent_id: Optional[str], prefix: str) -> None:
        children = tree.children_of(parent_id, category=cat)
        for idx, child in enumerate(children):
            is_last = idx == len(children) - 1
            branch = "└── " if is_last else "├── "
            gov_suffix = ""
            if show_governance and isinstance(child.governance, dict):
                parts: list[str] = []
                pmode = child.governance.get("progress_mode")
                if pmode:
                    parts.append(f"mode={pmode}")
                mods = child.governance.get("modalities")
                if isinstance(mods, list) and mods:
                    parts.append(f"modalities={','.join(mods)}")
                prereqs = child.governance.get("prerequisites")
                if isinstance(prereqs, list) and prereqs:
                    prereq_labels = [
                        f"{p['node'].split('/')[-1]}({p['kind']})"
                        for p in prereqs
                        if isinstance(p, dict) and p.get("node")
                    ]
                    if prereq_labels:
                        parts.append(f"prereqs={','.join(prereq_labels)}")
                if parts:
                    gov_suffix = f"  ({'; '.join(parts)})"
            lines.append(f"{prefix}{branch}{child.name} [{child.id}]{gov_suffix}")
            child_prefix = prefix + ("    " if is_last else "│   ")
            walk(cat, child.id, child_prefix)

    for root in roots_to_show:
        lines.append(f"\n{root}")
        walk(root, None, "")

    return "\n".join(lines)


def _tags_columns(cur) -> set[str]:
    cur.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'tags'"
    )
    return {str(row["column_name"]) for row in cur.fetchall()}


def sync_to_db(
    tree: SoulTree,
    db_url: str,
    *,
    dry_run: bool = False,
    tree_id: Optional[str] = None,
    rename_map: Optional[Mapping[str, str]] = None,
    retire_missing: bool = False,
) -> dict[str, Any]:
    """Idempotently sync Soul Tree nodes into `public.tags` without touching user tasks or completions.

    When migration 030 columns (``tree_id``, ``node_id``, ``retired_at``) are present, matches by:
      1. ``(tree_id, node_id == node.id)``
      2. ``(tree_id, node_id == old_id)`` from ``rename_map`` (``old_id -> new_id``)
      3. fallback ``(tree_id, category, parent_tag_id, LOWER(name))``
    updating ``name``, ``parent_tag_id``, ``node_id``, ``auto_created=false``, and ``retired_at=NULL``
    in place so renames and reparents preserve ``tags.id`` and task/completion history (OMNI-167).
    Never deletes tags, ``tasks``, ``task_tags``, or ``task_completions``.
    """
    errors = validate_tree(tree)
    if errors:
        raise ValueError("Cannot sync invalid Soul Tree:\n- " + "\n- ".join(errors))
    if not db_url:
        raise ValueError("Database URL is required for sync_to_db.")

    import psycopg2
    import psycopg2.extras

    active_tree_id = (tree_id or tree.name or "omni-soul-tree").strip()
    # Invert rename_map (old_id -> new_id) for lookup by new node.id
    old_id_for_new: dict[str, str] = {}
    for old_id, new_id in (rename_map or {}).items():
        old_id_for_new[str(new_id)] = str(old_id)

    ordered = tree.sorted_nodes()
    created: list[dict[str, Any]] = []
    updated: list[dict[str, Any]] = []
    unchanged: list[dict[str, Any]] = []
    retired: list[dict[str, Any]] = []
    tag_ids: dict[str, Optional[int]] = {}
    synced_node_ids = {node.id for node in ordered}

    con = psycopg2.connect(db_url)
    try:
        with con.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            if not dry_run:
                cur.execute("LOCK TABLE public.tags IN SHARE ROW EXCLUSIVE MODE")

            cols = _tags_columns(cur)
            has_identity = {"tree_id", "node_id", "retired_at"} <= cols

            for node in ordered:
                parent_db_id: Optional[int]
                parent_pending = False
                if node.parent is None:
                    parent_db_id = None
                else:
                    parent_db_id = tag_ids.get(node.parent)
                    if parent_db_id is None:
                        parent_pending = True

                existing = None
                if has_identity:
                    # 1. Exact stable identity match
                    cur.execute(
                        "SELECT id, name, category, parent_tag_id, auto_created, node_id, retired_at "
                        "FROM public.tags WHERE tree_id = %s AND node_id = %s "
                        "ORDER BY retired_at NULLS FIRST, id LIMIT 1",
                        (active_tree_id, node.id),
                    )
                    existing = cur.fetchone()
                    # 2. Explicit rename_map match (old_node_id -> new_node_id)
                    if existing is None and node.id in old_id_for_new:
                        cur.execute(
                            "SELECT id, name, category, parent_tag_id, auto_created, node_id, retired_at "
                            "FROM public.tags WHERE tree_id = %s AND node_id = %s "
                            "ORDER BY retired_at NULLS FIRST, id LIMIT 1",
                            (active_tree_id, old_id_for_new[node.id]),
                        )
                        existing = cur.fetchone()
                    # 3. Legacy name/parent fallback within the same tree_id
                    if existing is None and not parent_pending:
                        cur.execute(
                            "SELECT id, name, category, parent_tag_id, auto_created, node_id, retired_at "
                            "FROM public.tags "
                            "WHERE tree_id = %s AND category = %s AND parent_tag_id IS NOT DISTINCT FROM %s "
                            "AND LOWER(name) = LOWER(%s) "
                            "ORDER BY retired_at NULLS FIRST, id LIMIT 1",
                            (active_tree_id, node.category, parent_db_id, node.name),
                        )
                        existing = cur.fetchone()
                elif not parent_pending:
                    cur.execute(
                        "SELECT id, name, auto_created FROM public.tags "
                        "WHERE category = %s AND parent_tag_id IS NOT DISTINCT FROM %s "
                        "AND LOWER(name) = LOWER(%s) "
                        "ORDER BY id LIMIT 1",
                        (node.category, parent_db_id, node.name),
                    )
                    existing = cur.fetchone()

                if existing is not None:
                    tid = int(existing["id"])
                    tag_ids[node.id] = tid
                    changes: list[str] = []
                    if existing["auto_created"]:
                        changes.append("promoted_from_auto_created")
                    if has_identity:
                        if existing["node_id"] != node.id:
                            changes.append("node_id_updated")
                        if existing["name"] != node.name:
                            changes.append("renamed")
                        if existing["category"] != node.category:
                            changes.append("recategorized")
                        if not parent_pending and existing["parent_tag_id"] != parent_db_id:
                            changes.append("reparented")
                        if existing["retired_at"] is not None:
                            changes.append("restored")
                    if changes:
                        if not dry_run:
                            if has_identity:
                                cur.execute(
                                    "UPDATE public.tags "
                                    "SET name = %s, category = %s, parent_tag_id = %s, "
                                    "    node_id = %s, auto_created = false, retired_at = NULL "
                                    "WHERE id = %s",
                                    (
                                        node.name,
                                        node.category,
                                        existing["parent_tag_id"] if parent_pending else parent_db_id,
                                        node.id,
                                        tid,
                                    ),
                                )
                            else:
                                cur.execute(
                                    "UPDATE public.tags SET auto_created = false WHERE id = %s",
                                    (tid,),
                                )
                        updated.append(
                            {
                                "node_id": node.id,
                                "name": node.name,
                                "category": node.category,
                                "tag_id": tid,
                                "change": ",".join(changes),
                            }
                        )
                    else:
                        unchanged.append(
                            {
                                "node_id": node.id,
                                "name": node.name,
                                "category": node.category,
                                "tag_id": tid,
                            }
                        )
                else:
                    if dry_run:
                        tag_ids[node.id] = None
                        created.append(
                            {
                                "node_id": node.id,
                                "name": node.name,
                                "category": node.category,
                                "parent": node.parent,
                                "tag_id": None,
                            }
                        )
                    else:
                        if has_identity:
                            cur.execute(
                                "INSERT INTO public.tags (name, category, parent_tag_id, auto_created, tree_id, node_id) "
                                "VALUES (%s, %s, %s, false, %s, %s) RETURNING id",
                                (node.name, node.category, parent_db_id, active_tree_id, node.id),
                            )
                        else:
                            cur.execute(
                                "INSERT INTO public.tags (name, category, parent_tag_id, auto_created) "
                                "VALUES (%s, %s, %s, false) RETURNING id",
                                (node.name, node.category, parent_db_id),
                            )
                        tid = int(cur.fetchone()["id"])
                        tag_ids[node.id] = tid
                        created.append(
                            {
                                "node_id": node.id,
                                "name": node.name,
                                "category": node.category,
                                "parent": node.parent,
                                "tag_id": tid,
                            }
                        )

            if retire_missing and has_identity:
                cur.execute(
                    "SELECT id, node_id, name FROM public.tags "
                    "WHERE tree_id = %s AND node_id IS NOT NULL AND retired_at IS NULL",
                    (active_tree_id,),
                )
                for row in cur.fetchall():
                    if row["node_id"] not in synced_node_ids:
                        if not dry_run:
                            cur.execute(
                                "UPDATE public.tags SET retired_at = NOW() WHERE id = %s",
                                (row["id"],),
                            )
                        retired.append(
                            {
                                "tag_id": int(row["id"]),
                                "node_id": row["node_id"],
                                "name": row["name"],
                            }
                        )

        if dry_run:
            con.rollback()
        else:
            con.commit()
    except BaseException:
        con.rollback()
        raise
    finally:
        con.close()

    return {
        "tree": tree.name,
        "tree_id": active_tree_id,
        "version": tree.version,
        "dry_run": dry_run,
        "total_nodes": len(ordered),
        "created_count": len(created),
        "updated_count": len(updated),
        "unchanged_count": len(unchanged),
        "retired_count": len(retired),
        "created": created,
        "updated": updated,
        "unchanged": unchanged,
        "retired": retired,
        "tag_ids": tag_ids,
    }
