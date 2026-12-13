"""The instance's registry of installed Soul Tree packages: check, install, list, show, use, remove.

A package is a format 2 Soul Tree Pack (``soul-tree-pack.json``, see ``PACKAGES.md``): a tree with
an identity, ``tree_id@version``. omni-os ships the reference package (this folder) built in.
Installing copies only the files a manifest names into the registry, after the same gates CI runs
on the reference tree (validate, catalog, strict audit). An installed release is immutable: the
same ``tree_id@version`` with different content is refused.

``use`` records which tree an instance runs. Until Dharma maps tasks by tree (OMNI-214) and Odin
trains per tree (OMNI-216), it accepts only the reference tree: a switch would mis-tag new tasks
and strand the points of old ones. Nothing in Atma's runtime reads the registry yet; the
``ATMA_SOUL_TREE_PACK`` and ``ATMA_SOUL_TREE_PATH`` overrides work as before.

The registry lives in ``ATMA_SOUL_TREE_REGISTRY`` (default ``<checkout>/.omni-local/soul-trees``).
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any, Iterator, Mapping, Optional, Union

from .audit import audit_tree
from .catalog import validate_catalog
from .drift import (
    build_snapshot,
    compute_content_hash,
    compute_structure_hash,
    diff_snapshots,
    evaluate_drift,
    load_drift_policy,
)
from .schema import PACK_FORMAT_VERSION, PACK_MANIFEST_FILENAME, SoulTreePack, load_tree, resolve_soul_tree_pack, validate_tree

REGISTRY_ENV = "ATMA_SOUL_TREE_REGISTRY"
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_REGISTRY_DIR = REPO_ROOT / ".omni-local" / "soul-trees"
REFERENCE_PACK_DIR = Path(__file__).resolve().parent
STATE_FILENAME = "registry.json"
STATE_FORMAT = 1
PACKAGES_DIRNAME = "packages"


class RegistryError(ValueError):
    """A package or registry request that was refused, with the reasons in ``details``."""

    def __init__(self, message: str, details: Optional[list[str]] = None):
        super().__init__(message)
        self.details = list(details or [])


class SwitchBlocked(RegistryError):
    """``use`` was asked for a tree the runtime can't run yet."""


@dataclass
class PackageEntry:
    tree_id: str
    version: str
    name: str
    owner: str
    schema_version: int
    content_hash: str
    structure_hash: str
    package_digest: str
    node_count: int
    roots: list[str]
    path: Path
    builtin: bool = False
    license: Optional[str] = None
    description: str = ""
    governance: dict[str, Any] = field(default_factory=dict)
    installed_at: Optional[str] = None
    source: Optional[str] = None
    drift: Optional[dict[str, Any]] = None
    active: bool = False

    @property
    def ref(self) -> str:
        return f"{self.tree_id}@{self.version}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "ref": self.ref,
            "tree_id": self.tree_id,
            "version": self.version,
            "name": self.name,
            "owner": self.owner,
            "license": self.license,
            "description": self.description,
            "schema_version": self.schema_version,
            "governance": dict(self.governance),
            "content_hash": self.content_hash,
            "structure_hash": self.structure_hash,
            "package_digest": self.package_digest,
            "node_count": self.node_count,
            "roots": list(self.roots),
            "path": str(self.path),
            "builtin": self.builtin,
            "installed_at": self.installed_at,
            "source": self.source,
            "drift": self.drift,
            "active": self.active,
        }


def registry_dir(path: Optional[Union[str, Path]] = None, *, env: Optional[Mapping[str, str]] = None) -> Path:
    """The registry folder: ``path``, else ``ATMA_SOUL_TREE_REGISTRY``, else the checkout's ``.omni-local``."""
    if path is not None:
        return Path(path).expanduser()
    raw = ((os.environ if env is None else env).get(REGISTRY_ENV) or "").strip()
    return Path(raw).expanduser() if raw else DEFAULT_REGISTRY_DIR


def reference_pack() -> SoulTreePack:
    """The reference package omni-os ships: the canonical tree in this folder."""
    return resolve_soul_tree_pack(REFERENCE_PACK_DIR)


# ---------------------------------------------------------------- package contents

def package_members(pack: SoulTreePack) -> list[tuple[str, Path]]:
    """(relative path, file) for every file the manifest names: what install copies and hashes."""
    files = [pack.manifest_path, pack.tree_path]
    files += [p for p in (pack.catalog_path, pack.drift_policy_path) if p is not None]
    root = pack.pack_dir.resolve()
    if pack.snapshots_dir is not None and pack.snapshots_dir.is_dir():
        for snap in sorted(pack.snapshots_dir.glob("*.json")):
            resolved = snap.resolve()
            if snap.is_file() and (root in resolved.parents):
                files.append(snap)
    members: dict[str, Path] = {}
    for path in files:
        resolved = Path(path).resolve()
        if root not in resolved.parents:
            raise RegistryError(f"{path} is outside the package folder {root}.")
        members[resolved.relative_to(root).as_posix()] = resolved
    return sorted(members.items())


def package_digest(pack: SoulTreePack) -> str:
    """SHA-256 over every member's path and bytes: one value per exact release."""
    digest = hashlib.sha256()
    for rel, path in package_members(pack):
        digest.update(rel.encode("utf-8") + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def check_pack(pack_or_dir: Union[SoulTreePack, str, Path], *, strict: bool = True) -> dict[str, Any]:
    """The install gates, without installing: identity, tree, catalog, audit, drift policy.

    Returns ``{"ok", "ref", "errors", "warnings", ...}``. ``strict`` (the default) fails on audit
    warnings as well as errors, the same bar CI holds the reference tree to.
    """
    errors: list[str] = []
    warnings: list[str] = []
    try:
        pack = pack_or_dir if isinstance(pack_or_dir, SoulTreePack) else resolve_soul_tree_pack(pack_or_dir)
    except (OSError, ValueError) as exc:
        return {"ok": False, "ref": None, "errors": [str(exc)], "warnings": []}
    report: dict[str, Any] = {"ref": pack.ref, "pack_dir": str(pack.pack_dir), "strict": strict}
    if pack.pack_version < PACK_FORMAT_VERSION:
        errors.append(
            f"{pack.manifest_path}: pack_version {pack.pack_version} has no identity; installable packages "
            f"use pack_version {PACK_FORMAT_VERSION} with tree_id, version, owner and schema_version."
        )
    try:
        tree = load_tree(pack.pack_dir)
    except (OSError, ValueError) as exc:
        report.update(ok=False, errors=[*errors, f"tree: {exc}"], warnings=warnings)
        return report
    errors += [f"tree: {err}" for err in validate_tree(tree)]
    if pack.schema_version is not None and tree.version != pack.schema_version:
        errors.append(f"tree: the tree file is schema {tree.version}, the manifest says {pack.schema_version}.")
    if pack.catalog_path is not None:
        catalog = validate_catalog(tree, pack.catalog_path)
        errors += [f"catalog: {err}" for err in catalog["errors"]]
        report["catalog"] = {"revision": catalog.get("revision"), "entries": catalog.get("entries")}
    if not errors:
        audit = audit_tree(tree)
        errors += [f"audit: {finding['message']}" for finding in audit["errors"]]
        (errors if strict else warnings).extend(f"audit: {finding['message']}" for finding in audit["warnings"])
        report["audit"] = {"passed": audit.get("passed"), "strict_passed": audit.get("strict_passed"),
                           "errors": audit.get("error_count"), "warnings": audit.get("warning_count")}
    if pack.drift_policy_path is not None:
        try:
            load_drift_policy(pack.drift_policy_path)
        except (OSError, ValueError) as exc:
            errors.append(f"drift policy: {exc}")
    report.update(
        ok=not errors, errors=errors, warnings=warnings, node_count=len(tree.nodes), roots=list(tree.roots),
        content_hash=compute_content_hash(tree), structure_hash=compute_structure_hash(tree),
    )
    return report


# ---------------------------------------------------------------- registry state

def _empty_state() -> dict[str, Any]:
    return {"format": STATE_FORMAT, "active": None, "packages": []}


def _load_state(root: Path) -> dict[str, Any]:
    path = root / STATE_FILENAME
    if not path.is_file():
        return _empty_state()
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RegistryError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(state, dict) or state.get("format") != STATE_FORMAT or not isinstance(state.get("packages"), list):
        raise RegistryError(f"{path} is not a format {STATE_FORMAT} Soul Tree registry.")
    return state


def _save_state(root: Path, state: Mapping[str, Any]) -> None:
    fd, tmp = tempfile.mkstemp(dir=root, prefix=".registry-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, root / STATE_FILENAME)


@contextmanager
def _locked(root: Path) -> Iterator[dict[str, Any]]:
    """The registry state, under an exclusive lock; saved when the block finishes without error."""
    root.mkdir(parents=True, exist_ok=True)
    with open(root / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = _load_state(root)
        yield state
        _save_state(root, state)


def _builtin_entry() -> PackageEntry:
    pack = reference_pack()
    tree = load_tree(pack.pack_dir)
    return PackageEntry(
        tree_id=pack.tree_id or "", version=pack.version or "", name=pack.name, owner=pack.owner or "",
        schema_version=int(pack.schema_version or tree.version), content_hash=compute_content_hash(tree),
        structure_hash=compute_structure_hash(tree), package_digest=package_digest(pack),
        node_count=len(tree.nodes), roots=list(tree.roots), path=pack.pack_dir, builtin=True,
        license=pack.license, description=pack.description, governance=dict(pack.governance),
    )


def _entry(root: Path, raw: Mapping[str, Any]) -> PackageEntry:
    values = {key: raw.get(key) for key in PackageEntry.__dataclass_fields__ if key not in ("path", "builtin", "active")}
    values["governance"] = dict(values.get("governance") or {})
    values["roots"] = list(values.get("roots") or [])
    values["description"] = values.get("description") or ""
    return PackageEntry(**values, path=root / str(raw["path"]))


def _is_active(state: Mapping[str, Any], entry: PackageEntry) -> bool:
    active = state.get("active")
    if not active:
        return entry.builtin
    return (active.get("tree_id"), active.get("version")) == (entry.tree_id, entry.version)


def list_packages(registry: Optional[Union[str, Path]] = None) -> list[PackageEntry]:
    """The reference package first, then installed packages by tree id and install order."""
    root = registry_dir(registry)
    state = _load_state(root)
    entries = [_builtin_entry(), *(_entry(root, raw) for raw in state["packages"])]
    for entry in entries:
        entry.active = _is_active(state, entry)
    return entries


def find_package(tree_id: str, version: Optional[str] = None, *,
                 registry: Optional[Union[str, Path]] = None) -> PackageEntry:
    """One package by ``tree_id`` and ``version`` (default: the latest installed version)."""
    matches = [e for e in list_packages(registry) if e.tree_id == tree_id and (version is None or e.version == version)]
    if not matches:
        wanted = f"{tree_id}@{version}" if version else tree_id
        raise RegistryError(f"No Soul Tree package {wanted} is installed.")
    return matches[-1]


def active_package(registry: Optional[Union[str, Path]] = None) -> PackageEntry:
    """The package this instance runs: the reference tree unless ``use`` recorded another."""
    return next(e for e in list_packages(registry) if e.active)


def runtime_accepts(entry: PackageEntry) -> bool:
    """Whether Atma's runtime can run this tree. Only the reference tree, until OMNI-214 and OMNI-216."""
    return entry.builtin


# ---------------------------------------------------------------- changes

def install(source: Union[str, Path], *, registry: Optional[Union[str, Path]] = None,
            strict: bool = True, now: Optional[datetime] = None) -> dict[str, Any]:
    """Check a package folder and copy its files into the registry. Returns the entry and what happened.

    Refuses a package that fails a gate, one claiming the reference tree's id, and different content
    under an installed ``tree_id@version``. Installing the same release again changes nothing.
    """
    pack = resolve_soul_tree_pack(source)
    report = check_pack(pack, strict=strict)
    if not report["ok"]:
        raise RegistryError(f"{pack.ref or pack.pack_dir} failed the install checks.", report["errors"])
    reference = reference_pack()
    if pack.tree_id == reference.tree_id:
        raise RegistryError(f"{pack.tree_id} is the reference tree that ships with omni-os; "
                            "give a fork its own tree_id (governance.forked_from records where it came from).")
    digest = package_digest(pack)
    root = registry_dir(registry)
    with _locked(root) as state:
        for raw in state["packages"]:
            if (raw["tree_id"], raw["version"]) == (pack.tree_id, pack.version):
                if raw["package_digest"] != digest:
                    raise RegistryError(f"{pack.ref} is already installed with different content. "
                                        "A release never changes: bump the version.")
                entry = _entry(root, raw)
                entry.active = _is_active(state, entry)
                return {"installed": False, "package": entry.to_dict(), "warnings": report["warnings"]}
        previous = [raw for raw in state["packages"] if raw["tree_id"] == pack.tree_id]
        drift = _drift_from(root, previous[-1], pack) if previous else None
        rel = Path(PACKAGES_DIRNAME) / pack.tree_id / pack.version
        target = root / rel
        if target.exists():
            raise RegistryError(f"{target} exists but the registry doesn't list it; remove it by hand first.")
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(dir=target.parent, prefix=f".{pack.version}-"))
        try:
            for member, path in package_members(pack):
                dest = staging / member
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, dest)
            os.replace(staging, target)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        raw = {
            "tree_id": pack.tree_id, "version": pack.version, "name": pack.name, "owner": pack.owner,
            "license": pack.license, "description": pack.description, "schema_version": pack.schema_version,
            "governance": dict(pack.governance), "content_hash": report["content_hash"],
            "structure_hash": report["structure_hash"], "package_digest": digest,
            "node_count": report["node_count"], "roots": report["roots"], "path": rel.as_posix(),
            "installed_at": (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat(),
            "source": str(pack.pack_dir), "drift": drift,
        }
        state["packages"].append(raw)
        entry = _entry(root, raw)
        entry.active = _is_active(state, entry)
        return {"installed": True, "package": entry.to_dict(), "warnings": report["warnings"]}


def _drift_from(root: Path, previous: Mapping[str, Any], pack: SoulTreePack) -> dict[str, Any]:
    """The retraining tier from the newest installed version of this tree to the new one."""
    old_tree = load_tree(root / str(previous["path"]))
    new_tree = load_tree(pack.pack_dir)
    diff = diff_snapshots(build_snapshot(old_tree, tag=f"{previous['tree_id']}@{previous['version']}"),
                          build_snapshot(new_tree, tag=pack.ref))
    policy = load_drift_policy(pack.drift_policy_path) if pack.drift_policy_path else None
    verdict = evaluate_drift(diff, policy=policy, baseline_ref=f"{previous['tree_id']}@{previous['version']}")
    return {"from": f"{previous['tree_id']}@{previous['version']}", "tier": verdict.get("tier"),
            "action": verdict.get("action")}


def use(tree_id: str, version: Optional[str] = None, *,
        registry: Optional[Union[str, Path]] = None) -> PackageEntry:
    """Record the tree this instance runs. Refuses any tree ``runtime_accepts`` doesn't (SwitchBlocked)."""
    entry = find_package(tree_id, version, registry=registry)
    if not runtime_accepts(entry):
        raise SwitchBlocked(
            f"{entry.ref} is installed but can't be activated yet. Atma's task links point at the "
            "reference tree's tags (OMNI-214) and Odin is trained on the reference tree (OMNI-216); "
            "switching now would mis-tag new tasks and strand the points of old ones.",
        )
    root = registry_dir(registry)
    with _locked(root) as state:
        state["active"] = None if entry.builtin else {"tree_id": entry.tree_id, "version": entry.version}
    entry.active = True
    return entry


def remove(tree_id: str, version: str, *, registry: Optional[Union[str, Path]] = None) -> PackageEntry:
    """Delete an installed release. The reference tree and the active tree stay."""
    root = registry_dir(registry)
    with _locked(root) as state:
        for index, raw in enumerate(state["packages"]):
            if (raw["tree_id"], raw["version"]) != (tree_id, version):
                continue
            entry = _entry(root, raw)
            if _is_active(state, entry):
                raise RegistryError(f"{entry.ref} is active; use another tree first.")
            target = entry.path.resolve()
            if root.resolve() not in target.parents:
                raise RegistryError(f"{target} is outside the registry; not deleting it.")
            shutil.rmtree(target, ignore_errors=True)
            del state["packages"][index]
            return entry
    if tree_id == reference_pack().tree_id:
        raise RegistryError(f"{tree_id} is the reference tree; it ships with omni-os and can't be removed.")
    raise RegistryError(f"No Soul Tree package {tree_id}@{version} is installed.")


__all__ = [
    "DEFAULT_REGISTRY_DIR",
    "PACK_MANIFEST_FILENAME",
    "REFERENCE_PACK_DIR",
    "REGISTRY_ENV",
    "PackageEntry",
    "RegistryError",
    "SwitchBlocked",
    "active_package",
    "check_pack",
    "find_package",
    "install",
    "list_packages",
    "package_digest",
    "package_members",
    "reference_pack",
    "registry_dir",
    "remove",
    "runtime_accepts",
    "use",
]
