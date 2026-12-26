"""The instance's registry of installed Soul Tree packages: check, install, list, show, use, remove.

A package is a format 2 Soul Tree Pack (``soul-tree-pack.json``, see ``PACKAGES.md``): a tree with
an identity, ``tree_id@version``. omni-os ships the reference package (this folder) built in.
Installing copies only the files a manifest names into the registry, then checks that copy:
identity, validate, catalog and strict audit (CI also runs expand-check on the reference tree,
which needs its benchmark). An installed release is immutable: the same ``tree_id@version`` with
different content is refused.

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
from .catalog import validate_catalog, validate_dokim_groups
from .drift import (
    DEFAULT_DRIFT_POLICY_PATH,
    build_snapshot,
    compute_content_hash,
    compute_structure_hash,
    diff_snapshots,
    evaluate_drift,
    load_drift_policy,
)
from .schema import (
    DEFAULT_PACK_CATALOG_FILE,
    DEFAULT_PACK_DOKIM_FILE,
    DEFAULT_PACK_DRIFT_POLICY_FILE,
    DEFAULT_PACK_SNAPSHOTS_DIR,
    DEFAULT_PACK_TREE_FILE,
    PACK_FORMAT_VERSION,
    PACK_MANIFEST_FILENAME,
    SEMVER_RE,
    SUPPORTED_SCHEMA_VERSIONS,
    SoulTreePack,
    load_tree,
    read_tree_shards,
    resolve_soul_tree_pack,
    validate_tree,
)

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

def _declared(pack: SoulTreePack) -> list[str]:
    """Relative paths of the files the manifest names (including sharded tree files)."""
    raw = pack.manifest
    tree_rel = str(raw.get("tree_file") or DEFAULT_PACK_TREE_FILE)
    rels = [PACK_MANIFEST_FILENAME, tree_rel]
    seen = set(rels)
    root = pack.pack_dir.resolve()
    for extra in pack.tree_files:
        norm = os.path.normpath(extra.strip())
        if norm not in seen:
            seen.add(norm)
            rels.append(extra.strip())
    for shard_rel in read_tree_shards(pack.tree_path):
        shard_abs = (pack.tree_path.parent / shard_rel).resolve()
        if shard_abs == root or root in shard_abs.parents:
            rel_from_root = shard_abs.relative_to(root).as_posix()
        else:
            rel_from_root = shard_rel
        norm = os.path.normpath(rel_from_root)
        if norm not in seen:
            seen.add(norm)
            rels.append(rel_from_root)
    if pack.catalog_path is not None:
        rels.append(str(raw.get("catalog_file") or DEFAULT_PACK_CATALOG_FILE))
    if pack.dokim_path is not None:
        rels.append(str(raw.get("dokim_file") or DEFAULT_PACK_DOKIM_FILE))
    if pack.drift_policy_path is not None:
        rels.append(str(raw.get("drift_policy") or DEFAULT_PACK_DRIFT_POLICY_FILE))
    return rels


def _member(root: Path, rel: str) -> tuple[str, Path]:
    """(normalized relative path, file) for one member; refuses escapes and symlinks.

    A member is copied under the name the manifest gives it, so a symlink (whose target has another
    name, or lives elsewhere) would install a package that no longer matches its own manifest.
    """
    clean = os.path.normpath(rel.strip())
    if os.path.isabs(clean) or clean == ".." or clean.startswith(".." + os.sep):
        raise RegistryError(f"{rel} is outside the package folder {root}.")
    path = root / clean
    for part in [path, *path.parents]:
        if part == root:
            break
        if part.is_symlink():
            raise RegistryError(f"{rel} is or sits under a symlink; a package holds plain files.")
    if not path.is_file():
        raise RegistryError(f"{rel} is not a file in {root}.")
    return Path(clean).as_posix(), path


def package_members(pack: SoulTreePack) -> list[tuple[str, Path]]:
    """(relative path, file) for every file the manifest names: what install copies and hashes."""
    root = pack.pack_dir
    members = dict(_member(root, rel) for rel in _declared(pack))
    if pack.snapshots_dir is not None and pack.snapshots_dir.is_dir():
        snaps = os.path.normpath(str(pack.manifest.get("snapshots_dir") or DEFAULT_PACK_SNAPSHOTS_DIR))
        for snap in sorted((root / snaps).glob("*.json")):
            rel, path = _member(root, f"{snaps}/{snap.name}")
            members[rel] = path
    return sorted(members.items())


def package_digest(pack: SoulTreePack) -> str:
    """SHA-256 over every member's path and bytes: one value per exact release."""
    digest = hashlib.sha256()
    for rel, path in package_members(pack):
        digest.update(rel.encode("utf-8") + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def check_pack(pack_or_dir: Union[SoulTreePack, str, Path], *, strict: bool = True) -> dict[str, Any]:
    """The install gates, without installing: identity, plain files, tree, catalog, audit, drift policy.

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
        package_members(pack)
    except RegistryError as exc:
        errors.append(f"files: {exc}")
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
    if pack.dokim_path is not None:
        dokim = validate_dokim_groups(tree, pack.dokim_path)
        errors += [f"dokim: {err}" for err in dokim["errors"]]
        report["dokim"] = {"revision": dokim["revision"], "groups": dokim["groups"]}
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


_ENTRY_TEXT = ("tree_id", "version", "path", "package_digest")


def _load_state(root: Path) -> dict[str, Any]:
    path = root / STATE_FILENAME
    if not path.is_file():
        return _empty_state()
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RegistryError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(state, dict) or state.get("format") != STATE_FORMAT or not isinstance(state.get("packages"), list):
        raise RegistryError(f"{path} is not a format {STATE_FORMAT} Soul Tree registry.")
    for raw in state["packages"]:
        if not isinstance(raw, dict) or not all(isinstance(raw.get(key), str) for key in _ENTRY_TEXT):
            raise RegistryError(f"{path} lists a package without {', '.join(_ENTRY_TEXT)}.")
    active = state.get("active")
    if active is not None and not (isinstance(active, dict) and isinstance(active.get("tree_id"), str)
                                   and isinstance(active.get("version"), str)):
        raise RegistryError(f"{path}: active must be null or {{tree_id, version}}.")
    return state


def _save_state(root: Path, state: Mapping[str, Any]) -> None:
    fd, tmp = tempfile.mkstemp(dir=root, prefix=".registry-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, root / STATE_FILENAME)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@contextmanager
def _locked(root: Path) -> Iterator[dict[str, Any]]:
    """The registry state, under an exclusive lock; saved when the block finishes without error.

    Creates the registry folder: only callers that write (install, a recorded switch) take it.
    """
    root.mkdir(parents=True, exist_ok=True)
    with open(root / ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = _load_state(root)
        yield state
        _save_state(root, state)


def _semver_key(version: str) -> tuple:
    """Order versions by number; a pre-release sorts before its release."""
    match = SEMVER_RE.match(version or "")
    if not match:
        return (-1, -1, -1, 0, version or "")
    pre = version.partition("-")[2]
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)), 0 if pre else 1, pre)


def _release_dir(tree_id: str, version: str) -> Path:
    return Path(PACKAGES_DIRNAME) / tree_id / version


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
    if raw["path"] != _release_dir(raw["tree_id"], raw["version"]).as_posix():
        raise RegistryError(f"{raw['tree_id']}@{raw['version']} has path {raw['path']!r}; expected "
                            f"{_release_dir(raw['tree_id'], raw['version']).as_posix()}.")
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
    """The reference package first, then installed packages by tree id and version number."""
    root = registry_dir(registry)
    state = _load_state(root)
    installed = sorted(state["packages"], key=lambda raw: (raw["tree_id"], _semver_key(raw["version"])))
    entries = [_builtin_entry(), *(_entry(root, raw) for raw in installed)]
    for entry in entries:
        entry.active = _is_active(state, entry)
    return entries


def find_package(tree_id: str, version: Optional[str] = None, *,
                 registry: Optional[Union[str, Path]] = None) -> PackageEntry:
    """One package by ``tree_id`` and ``version`` (default: its highest installed version)."""
    matches = [e for e in list_packages(registry) if e.tree_id == tree_id and (version is None or e.version == version)]
    if not matches:
        wanted = f"{tree_id}@{version}" if version else tree_id
        raise RegistryError(f"No Soul Tree package {wanted} is installed.")
    return matches[-1]


def active_package(registry: Optional[Union[str, Path]] = None) -> PackageEntry:
    """The package this instance runs: the reference tree unless ``use`` recorded another."""
    entries = list_packages(registry)
    for entry in entries:
        if entry.active:
            return entry
    raise RegistryError(f"The registry's active tree isn't installed; run `package use {entries[0].tree_id}`.")


def runtime_accepts(entry: PackageEntry) -> bool:
    """Whether Atma's runtime can activate this installed Soul Tree package (OMNI-223).

    Accepts the built-in reference package and any installed format-2 package whose schema
    version is supported and whose manifest and tree files resolve cleanly.
    """
    if entry.builtin:
        return True
    if entry.schema_version not in SUPPORTED_SCHEMA_VERSIONS:
        return False
    if not entry.path.is_dir() or not (entry.path / PACK_MANIFEST_FILENAME).is_file():
        return False
    try:
        pack = resolve_soul_tree_pack(entry.path)
        return pack.tree_path.is_file()
    except (OSError, ValueError):
        return False


# ---------------------------------------------------------------- changes

def install(source: Union[str, Path], *, registry: Optional[Union[str, Path]] = None,
            strict: bool = True, now: Optional[datetime] = None) -> dict[str, Any]:
    """Copy a package folder into the registry and check the copy. Returns the entry and what happened.

    The gates run on the staged copy, so what is installed is exactly what passed them. Refuses a
    package that fails a gate, one claiming the reference tree's id, and different content under an
    installed ``tree_id@version``. Installing the same release again changes nothing.
    """
    pack = resolve_soul_tree_pack(source)
    if pack.pack_version < PACK_FORMAT_VERSION:
        raise RegistryError(f"{pack.pack_dir} has no identity: installable packages use pack_version "
                            f"{PACK_FORMAT_VERSION} with tree_id, version, owner and schema_version.")
    if pack.tree_id == reference_pack().tree_id:
        raise RegistryError(f"{pack.tree_id} is the reference tree that ships with omni-os; "
                            "give a fork its own tree_id (governance.forked_from records where it came from).")
    members = package_members(pack)
    root = registry_dir(registry)
    rel = _release_dir(pack.tree_id, pack.version)
    target = root / rel
    with _locked(root) as state:
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(dir=target.parent, prefix=f".{pack.version}-"))
        try:
            for member, path in members:
                dest = staging / member
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, dest)
            staged = resolve_soul_tree_pack(staging)
            report = check_pack(staged, strict=strict)
            if not report["ok"]:
                raise RegistryError(f"{pack.ref} failed the install checks.", report["errors"])
            if (staged.tree_id, staged.version) != (pack.tree_id, pack.version):
                raise RegistryError(f"{pack.pack_dir} changed while it was being installed; try again.")
            digest = package_digest(staged)
            for raw in state["packages"]:
                if (raw["tree_id"], raw["version"]) == (pack.tree_id, pack.version):
                    if raw["package_digest"] != digest:
                        raise RegistryError(f"{pack.ref} is already installed with different content. "
                                            "A release never changes: bump the version.")
                    entry = _entry(root, raw)
                    entry.active = _is_active(state, entry)
                    return {"installed": False, "package": entry.to_dict(), "warnings": report["warnings"]}
            if target.exists() or target.is_symlink():
                raise RegistryError(f"{target} exists but the registry doesn't list it; remove it by hand first.")
            others = [raw for raw in state["packages"] if raw["tree_id"] == pack.tree_id]
            drift = None
            if others:
                below = [raw for raw in others if _semver_key(raw["version"]) < _semver_key(pack.version)]
                previous = max(below or others, key=lambda raw: _semver_key(raw["version"]))
                drift = _drift_from(root, previous, staged)
            os.replace(staging, target)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            if not any(target.parent.iterdir()):
                target.parent.rmdir()  # a refused first version leaves no empty tree folder
        raw = {
            "tree_id": pack.tree_id, "version": pack.version, "name": staged.name, "owner": staged.owner,
            "license": staged.license, "description": staged.description, "schema_version": staged.schema_version,
            "governance": dict(staged.governance), "content_hash": report["content_hash"],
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
    """The retraining tier between an installed version of this tree and the new one.

    Graded with omni-os's own drift policy: a package's policy is its curators' advice, not the
    yardstick for what a switch would cost.
    """
    label = f"{previous['tree_id']}@{previous['version']}"
    old_tree = load_tree(root / str(previous["path"]))
    new_tree = load_tree(pack.pack_dir)
    diff = diff_snapshots(build_snapshot(old_tree, tag=label), build_snapshot(new_tree, tag=pack.ref))
    verdict = evaluate_drift(diff, policy=load_drift_policy(DEFAULT_DRIFT_POLICY_PATH), baseline_ref=label)
    return {"from": label, "tier": verdict.get("tier"), "action": verdict.get("action")}


def use(tree_id: str, version: Optional[str] = None, *,
        registry: Optional[Union[str, Path]] = None) -> PackageEntry:
    """Record the tree this instance runs. Refuses any tree ``runtime_accepts`` doesn't (SwitchBlocked)."""
    entry = find_package(tree_id, version, registry=registry)
    if not runtime_accepts(entry):
        raise SwitchBlocked(
            f"{entry.ref} is installed but cannot be activated: schema_version "
            f"{entry.schema_version} is unsupported or the package files are missing/corrupt.",
        )
    root = registry_dir(registry)
    if entry.builtin and not (root / STATE_FILENAME).is_file():
        entry.active = True  # nothing recorded means the reference tree: no registry to create
        return entry
    with _locked(root) as state:
        state["active"] = None if entry.builtin else {"tree_id": entry.tree_id, "version": entry.version}
    entry.active = True
    return entry


def remove(tree_id: str, version: str, *, registry: Optional[Union[str, Path]] = None) -> PackageEntry:
    """Delete an installed release. The reference tree and the active tree stay."""
    if tree_id == reference_pack().tree_id:
        raise RegistryError(f"{tree_id} is the reference tree; it ships with omni-os and can't be removed.")
    root = registry_dir(registry)
    if not (root / STATE_FILENAME).is_file():
        raise RegistryError(f"No Soul Tree package {tree_id}@{version} is installed.")
    with _locked(root) as state:
        for index, raw in enumerate(state["packages"]):
            if (raw["tree_id"], raw["version"]) != (tree_id, version):
                continue
            entry = _entry(root, raw)  # refuses a stored path other than packages/<tree_id>/<version>
            if _is_active(state, entry):
                raise RegistryError(f"{entry.ref} is active; use another tree first.")
            target = root / _release_dir(tree_id, version)
            if target.is_symlink():
                raise RegistryError(f"{target} is a symlink; not deleting through it.")
            shutil.rmtree(target, ignore_errors=True)
            del state["packages"][index]
            return entry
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
