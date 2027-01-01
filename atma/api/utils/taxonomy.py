"""Atma's activity catalog: everyday activities pre-tagged onto the Soul Tree.

Capture and preview check the catalog before any classifier, so common activities ("leg day",
"run 5k", "read 20 pages", "meditate 10 min") are tagged with confidence 1.0 and no model at all.
A miss falls through to the configured Soul Tree backend, or stays untagged when routing is off
(``ATMA_CLASSIFIER=catalog``).

The catalog is data, shipped beside the Soul Tree it points into (``atma/soul_tree/
activity_catalog.yaml``, or a Soul Tree Pack's ``catalog_file``). Each entry names an activity, its
aliases, the Soul Tree node id(s) it tags, its Dharma kind (task, routine or errand) and an
optional cadence hint. ``atma soul-tree validate`` fails when an entry points at a node the tree
does not have; at runtime such an entry is skipped, so a stale catalog never blocks capture.

Matching is deliberately conservative, in this order:

1. the normalized title equals an entry's phrase or one of its aliases;
2. the title's content words equal an entry's content words as a set, after dropping filler words
   ("a", "the", "today", ...), a trailing clock time and quantities ("5k" -> km, "20 pages" -> page, "10 min" -> min).

A question, a negation ("no run today", "don't ...") or a description never matches: those can
change what the person means, so they go to the classifier or wait for the owner.

Environment (neutral defaults):
    ATMA_ACTIVITY_CATALOG   catalog file to use; ``""`` turns the catalog off. Unset: the active
                            Soul Tree Pack's catalog, else ``activity_catalog.yaml`` beside the
                            Soul Tree YAML (``ATMA_SOUL_TREE_PATH`` or the bundled tree).
"""
from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

KINDS = ("task", "routine", "errand")
ERRAND = "errand"
CATALOG_FILENAME = "activity_catalog.yaml"
PACK_MANIFEST_FILENAME = "soul-tree-pack.json"
MAX_NODES_PER_ENTRY = 2
SUPPORTED_VERSIONS = (1,)

_SOUL_TREE_DIR = Path(__file__).resolve().parents[2] / "soul_tree"
DEFAULT_CATALOG_PATH = _SOUL_TREE_DIR / CATALOG_FILENAME
DEFAULT_TREE_PATH = _SOUL_TREE_DIR / "omni_soul_tree.yaml"

# Words that never change what activity a title names.
FILLER = frozenset({
    "a", "an", "the", "my", "some", "go", "for", "to", "of", "and", "quick", "quickly", "today",
    "tonight", "tomorrow", "now", "this", "morning", "afternoon", "evening", "am", "pm",
})
# Words that can flip or suspend intent: a title containing one never matches.
NEGATIONS = frozenset({
    "no", "not", "don", "dont", "never", "skip", "skipping", "skipped", "cancel", "cancelled",
    "canceled", "without", "didn", "didnt", "won", "wont", "can", "cant",
})
NUMBER_WORDS = frozenset({
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
    "twelve", "fifteen", "twenty", "thirty", "forty", "fifty", "sixty", "ninety", "hundred",
    "half", "couple", "few",
})
UNITS = {
    "min": "min", "mins": "min", "minute": "min", "minutes": "min",
    "hour": "hour", "hours": "hour", "hr": "hour", "hrs": "hour", "h": "hour",
    "page": "page", "pages": "page", "pg": "page", "pgs": "page",
    "k": "km", "km": "km", "kms": "km", "kilometer": "km", "kilometers": "km",
    "kilometre": "km", "kilometres": "km",
    "mi": "mile", "mile": "mile", "miles": "mile",
    "rep": "rep", "reps": "rep",
    "set": "set", "sets": "set",
    "lap": "lap", "laps": "lap",
    "chapter": "chapter", "chapters": "chapter", "ch": "chapter",
}
# A token key made of one of these alone is too broad to tag on ("read", "practice").
GENERIC = frozenset({
    "do", "doing", "practice", "practicing", "study", "studying", "learn", "learning", "read",
    "reading", "review", "write", "writing", "work", "working", "plan", "make", "take", "start",
    "finish", "watch", "listen", "check", "session", "lesson", "class",
})
_QUANTITY = re.compile(r"^(\d+(?:[.,]\d+)?)([^\W\d_]*)$")
_SETS = re.compile(r"^\d+x\d+$")
# Require a real clock time, not a quantity ("by 5") or another activity ("before dinner").
_CLOCK_SUFFIX = re.compile(
    r"\s+(?:at|by|before|after)\s+(?:(?:0?[1-9]|1[0-2])(?::[0-5]\d)?\s*[ap]m|(?:[01]?\d|2[0-3]):[0-5]\d)[.!]?$",
    re.IGNORECASE,
)
_DECLINED_ACTIVITY = re.compile(
    r"no\s+(.+?)\s+(?:today|tonight|tomorrow|this\s+(?:morning|afternoon|evening))[.!]?",
    re.IGNORECASE,
)
_TRAILING_SAMPLE_TAG = re.compile(
    r"\s*[\(\[]\s*(?:sample|test|uat|demo|example|smoke)(?:\s*[#\-_:]?\s*\w+)?\s*[\)\]]\s*$",
    re.IGNORECASE,
)
_UAT_NOISE_DESC = re.compile(
    r"^\s*(?:uat(?:\s+test)?\s+sample|test\s+sample|sample\s+(?:task|item|entry)|smoke\s+test)\b",
    re.IGNORECASE,
)


def strip_sample_noise(title: str, description: str | None = "") -> tuple[str, str]:
    """Strip trailing UAT/sample markers like ``(sample)`` and ignore boilerplate test descriptions."""
    clean_title = _TRAILING_SAMPLE_TAG.sub("", (title or "").strip()).strip()
    if not clean_title:
        clean_title = (title or "").strip()
    raw_desc = (description or "").strip()
    clean_desc = "" if (raw_desc and _UAT_NOISE_DESC.match(raw_desc)) else raw_desc
    return clean_title, clean_desc


def words(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", (value or "").casefold()))


def activity_key(value: str) -> str:
    """The Soul Tree classifiers' exact-example key (case and spacing folded, final period dropped)."""
    return " ".join(value.casefold().split()).removesuffix(".")


def phrase_key(value: str) -> str:
    """The catalog's exact-match key: lower case, words only, punctuation dropped."""
    return words(value)


def token_key(value: str) -> frozenset[str]:
    """Content words of a title as a set: filler dropped, quantities reduced to their unit."""
    out: set[str] = set()
    for token in words(value).split():
        if token in FILLER or token in NUMBER_WORDS or _SETS.match(token):
            continue
        quantity = _QUANTITY.match(token)
        if quantity:
            unit = quantity.group(2)
            if unit:
                out.add(UNITS.get(unit, unit))
            continue
        out.add(UNITS.get(token, token))
    return frozenset(out)


def _broad(key: frozenset[str]) -> bool:
    return not key or (len(key) == 1 and next(iter(key)) in GENERIC)


@dataclass(frozen=True)
class Activity:
    phrase: str
    aliases: tuple[str, ...] = ()
    nodes: tuple[str, ...] = ()
    kind: str = "task"
    cadence: str | None = None

    @property
    def is_errand(self) -> bool:
        return self.kind == ERRAND

    def phrases(self) -> tuple[str, ...]:
        return (self.phrase, *self.aliases)


@dataclass(frozen=True)
class CatalogPath:
    category: str
    path: tuple[str, ...]
    node_id: str
    source: str | None = None  # "also_in" for a node's second home


@dataclass(frozen=True)
class Match:
    """A catalog hit: the activity, its resolved Soul Tree paths (none for an errand), how it matched."""
    activity: Activity
    paths: tuple[CatalogPath, ...]
    how: str  # "phrase", "alias" or "tokens"
    revision: int

    @property
    def is_errand(self) -> bool:
        return self.activity.is_errand

    def snapshot(self) -> dict[str, Any]:
        """What a classification decision records about the hit."""
        out: dict[str, Any] = {"phrase": self.activity.phrase, "match": self.how,
                               "kind": self.activity.kind, "revision": self.revision}
        if self.activity.cadence:
            out["cadence"] = self.activity.cadence
        return out

    def items(self) -> list[dict[str, Any]]:
        return [dict(category=p.category, path=list(p.path), node_id=p.node_id, confidence=1.0,
                     **({"source": p.source} if p.source else {}))
                for p in self.paths]


@dataclass
class Catalog:
    revision: int = 0
    name: str = ""
    entries: tuple[Activity, ...] = ()
    source: str | None = None
    resolved: dict[str, tuple[CatalogPath, ...]] = field(default_factory=dict)
    # The second home of each entry that names one node, when that node has one (Yoga: mental too).
    homes: dict[str, CatalogPath] = field(default_factory=dict)
    skipped: tuple[str, ...] = ()
    _exact: dict[str, tuple[Activity, str]] = field(default_factory=dict)
    _tokens: dict[frozenset[str], Activity] = field(default_factory=dict)

    def __post_init__(self) -> None:
        ambiguous: set[frozenset[str]] = set()
        for entry in self.entries:
            for index, text in enumerate(entry.phrases()):
                key = phrase_key(text)
                if key and key not in self._exact:
                    self._exact[key] = (entry, "phrase" if index == 0 else "alias")
                tokens = token_key(text)
                if _broad(tokens):
                    continue
                other = self._tokens.get(tokens)
                if other is not None and other is not entry and _target(other) != _target(entry):
                    ambiguous.add(tokens)
                self._tokens.setdefault(tokens, entry)
        for tokens in ambiguous:  # two entries disagree: neither may tag on loose words
            self._tokens.pop(tokens, None)

    def match(self, title: str, description: str | None = "", hint: str | None = None, *,
              errands: bool = True) -> Match | None:
        """The catalog activity a bare title names, or None (see the module docstring)."""
        text, clean_desc = strip_sample_noise(title, description)
        if not text or clean_desc or text.endswith("?"):
            return None
        if set(words(text).split()) & NEGATIONS:
            return None
        found = self._exact.get(phrase_key(text))
        if found is None:
            tokens = token_key(_CLOCK_SUFFIX.sub("", text))
            entry = None if _broad(tokens) else self._tokens.get(tokens)
            found = (entry, "tokens") if entry is not None else None
        if found is None:
            return None
        entry, how = found
        if entry.is_errand:
            # A root hint says "this is growth"; the owner can also turn errands off.
            if hint or not errands:
                return None
            return Match(entry, (), how, self.revision)
        paths = self.resolved.get(entry.phrase, ())
        if not paths or (hint and paths[0].category != hint):
            return None
        home = self.homes.get(entry.phrase)
        if home is not None and second_homes_enabled():
            paths = (*paths, home)
        return Match(entry, paths, how, self.revision)

    def paths(self, hint: str | None = None) -> dict[str, dict[tuple[str, ...], tuple[str, ...]]]:
        """{root: {path: phrases}} for every tagged path and its ancestors, primary phrases first."""
        out: dict[str, dict[tuple[str, ...], list[str]]] = {}
        for entry in self.entries:
            for item in self.resolved.get(entry.phrase, ()):
                if hint and item.category != hint:
                    continue
                branches = out.setdefault(item.category, {})
                for depth in range(1, len(item.path)):
                    branches.setdefault(item.path[:depth], [])
                branches.setdefault(item.path, []).extend(entry.phrases())
        return {root: {path: tuple(phrases) for path, phrases in sorted(branches.items())}
                for root, branches in out.items()}


def _target(entry: Activity) -> tuple:
    return (entry.kind == ERRAND, entry.nodes)


# ---------------------------------------------------------------------------
# Parsing and validation (shared with ``atma soul-tree validate``)
# ---------------------------------------------------------------------------

def _strings(raw: Any, where: str, errors: list[str]) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(v, str) and v.strip() for v in raw):
        errors.append(f"{where} must be a list of non-empty strings.")
        return ()
    return tuple(v.strip() for v in raw)


def parse(doc: Any) -> tuple[Catalog, list[str]]:
    """A Catalog from a loaded catalog document, and every schema error found."""
    errors: list[str] = []
    if not isinstance(doc, Mapping):
        return Catalog(), ["Activity catalog must be a mapping at top level."]
    version = doc.get("version")
    if version not in SUPPORTED_VERSIONS or isinstance(version, bool):
        errors.append(f"Activity catalog version must be one of {list(SUPPORTED_VERSIONS)}, got {version!r}.")
    revision = doc.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        errors.append(f"Activity catalog revision must be a positive integer, got {revision!r}.")
        revision = 0
    raw_entries = doc.get("entries")
    if not isinstance(raw_entries, list):
        return Catalog(revision=revision), [*errors, "Activity catalog 'entries' must be a list."]
    entries: list[Activity] = []
    for index, raw in enumerate(raw_entries):
        where = f"entries[{index}]"
        if not isinstance(raw, Mapping):
            errors.append(f"{where} must be a mapping.")
            continue
        unknown = set(raw) - {"phrase", "aliases", "nodes", "kind", "cadence"}
        if unknown:
            errors.append(f"{where} has unknown field(s): {', '.join(sorted(unknown))}.")
        phrase = raw.get("phrase")
        if not isinstance(phrase, str) or not phrase.strip():
            errors.append(f"{where}.phrase must be a non-empty string.")
            continue
        where = f"entry {phrase.strip()!r}"
        kind = raw.get("kind", "task")
        if kind not in KINDS:
            errors.append(f"{where}: kind must be one of {', '.join(KINDS)}, got {kind!r}.")
        nodes = _strings(raw.get("nodes"), f"{where}: nodes", errors)
        if kind == ERRAND and nodes:
            errors.append(f"{where}: an errand is never linked to the Soul Tree, so it lists no nodes.")
        if kind != ERRAND and not 1 <= len(nodes) <= MAX_NODES_PER_ENTRY:
            errors.append(f"{where}: a {kind} names 1 to {MAX_NODES_PER_ENTRY} Soul Tree node ids.")
        if len(set(nodes)) != len(nodes):
            errors.append(f"{where}: nodes repeat.")
        cadence = raw.get("cadence")
        if cadence is not None and (not isinstance(cadence, str) or not cadence.strip()):
            errors.append(f"{where}: cadence must be a non-empty string when present.")
            cadence = None
        aliases = _strings(raw.get("aliases"), f"{where}: aliases", errors)
        entries.append(Activity(phrase.strip(), aliases, nodes, kind if kind in KINDS else "task",
                                cadence.strip() if cadence else None))

    seen: dict[str, str] = {}
    tokens_seen: dict[frozenset[str], Activity] = {}
    for entry in entries:
        for text in entry.phrases():
            key = phrase_key(text)
            if not key:
                errors.append(f"entry {entry.phrase!r}: {text!r} has no words to match on.")
                continue
            if key in seen and seen[key] != entry.phrase:
                errors.append(f"entry {entry.phrase!r}: {text!r} is already listed under {seen[key]!r}.")
            seen.setdefault(key, entry.phrase)
            tokens = token_key(text)
            other = tokens_seen.get(tokens)
            if not _broad(tokens) and other is not None and other is not entry and _target(other) != _target(entry):
                errors.append(f"entry {entry.phrase!r}: {text!r} has the same content words as "
                              f"{other.phrase!r}, which tags elsewhere.")
            tokens_seen.setdefault(tokens, entry)
    return Catalog(revision=revision, name=str(doc.get("name") or ""), entries=tuple(entries)), errors


def check_cadence(entries: Iterable[Activity]) -> list[str]:
    """Errors for cadence hints the schedule reader cannot turn into a routine."""
    from . import cadence as cadence_reader

    return [f"entry {e.phrase!r}: cadence {e.cadence!r} is not a schedule Atma can read."
            for e in entries if e.cadence and cadence_reader.infer(e.cadence) is None]


def validate(doc: Any, node_ids: Iterable[str]) -> list[str]:
    """Schema errors plus every entry that points at a node the Soul Tree does not have."""
    catalog, errors = parse(doc)
    known = set(node_ids)
    for entry in catalog.entries:
        for node in entry.nodes:
            if node not in known:
                errors.append(f"entry {entry.phrase!r}: node {node!r} is not in the Soul Tree.")
    errors.extend(check_cadence(catalog.entries))
    return errors


def load_document(path: str | Path) -> Any:
    import yaml

    with Path(path).open("r", encoding="utf-8") as fh:
        return yaml.load(fh, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))


# ---------------------------------------------------------------------------
# Locating and loading the active catalog
# ---------------------------------------------------------------------------

def _pack_member(pack_dir: str | Path, filename: str, key: str) -> Path | None:
    root = Path(pack_dir).expanduser().resolve()
    manifest = root / PACK_MANIFEST_FILENAME
    rel = filename
    if manifest.is_file():
        try:
            raw = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        if isinstance(raw, dict) and raw.get(key):
            rel = str(raw[key]).strip()
    candidate = (root / rel).resolve()
    if candidate != root and root not in candidate.parents:
        return None
    return candidate if candidate.is_file() else None


def _active_registry_pack_dir() -> Path | None:
    """Active Soul Tree pack dir from registry.json (explicit env or default), if set."""
    repo_root = Path(__file__).resolve().parents[3]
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
                return cand
    return None


def active_tree_identity() -> tuple[str, str]:
    """Return ``(tree_id, tree_version)`` for the active Soul Tree package."""
    pack_env = os.environ.get("ATMA_SOUL_TREE_PACK", "").strip()
    pack_dir: Path | None = Path(pack_env).expanduser() if pack_env else None
    if pack_dir is None and not os.environ.get("ATMA_SOUL_TREE_PATH", "").strip():
        pack_dir = _active_registry_pack_dir()
    if pack_dir is None and not os.environ.get("ATMA_SOUL_TREE_PATH", "").strip():
        pack_dir = _SOUL_TREE_DIR
    if pack_dir is not None and (pack_dir / PACK_MANIFEST_FILENAME).is_file():
        try:
            raw = json.loads((pack_dir / PACK_MANIFEST_FILENAME).read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                tid = str(raw.get("tree_id") or raw.get("name") or "omni-soul-tree").strip()
                tver = str(raw.get("version") or "").strip()
                return tid or "omni-soul-tree", tver
        except (OSError, ValueError):
            pass
    return "omni-soul-tree", ""


def companion_path(filename: str, key: str, env: str, tree_path: str | Path | None = None) -> Path | None:
    """A file that ships with a Soul Tree (YAML file or pack dir), or with the active one; None when off.

    ``key`` names it in a pack's manifest. ``env`` overrides the active one; empty turns it off.
    """
    if tree_path is None:
        raw = os.environ.get(env)
        if raw is not None:
            return Path(raw.strip()).expanduser() if raw.strip() else None
        pack = os.environ.get("ATMA_SOUL_TREE_PACK", "").strip()
        if pack:
            return _pack_member(pack, filename, key)
        env_tree = os.environ.get("ATMA_SOUL_TREE_PATH", "").strip()
        if env_tree:
            tree_path = env_tree
        else:
            reg_pack = _active_registry_pack_dir()
            if reg_pack is not None:
                return _pack_member(reg_pack, filename, key)
            tree_path = DEFAULT_TREE_PATH
    tree_path = Path(tree_path).expanduser()
    if tree_path.is_dir():
        return _pack_member(tree_path, filename, key)
    sibling = tree_path.parent / filename
    return sibling if sibling.is_file() else None


def catalog_path(tree_path: str | Path | None = None) -> Path | None:
    """The catalog file for a Soul Tree (YAML file or pack dir), or the active one; None when off."""
    return companion_path(CATALOG_FILENAME, "catalog_file", "ATMA_ACTIVITY_CATALOG", tree_path)


_lock = threading.Lock()
_cache: dict[tuple, Catalog] = {}


def _tree_view():
    from .classifiers import SoulTreeView

    return SoulTreeView.load_default()  # same resolution as the router: pack, path, bundled tree


def _shards_mtime_key(index_path: Path) -> tuple:
    try:
        raw = index_path.read_text(encoding="utf-8")
    except OSError:
        return ()
    if "shards:" not in raw:
        return ()
    shards: list[str] = []
    in_shards = False
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            in_shards = stripped.startswith("shards:")
            continue
        if in_shards and stripped.startswith("- "):
            item = stripped[2:].strip().strip("'\"")
            if item:
                shards.append(item)
    stamps: list[tuple[str, int | None]] = []
    for rel in shards:
        shard_path = index_path.parent / rel
        try:
            stamps.append((rel, shard_path.stat().st_mtime_ns))
        except OSError:
            stamps.append((rel, None))
    return tuple(stamps)


def _tree_key() -> tuple:
    for name in ("ATMA_SOUL_TREE_PACK", "ATMA_SOUL_TREE_PATH"):
        raw = os.environ.get(name, "").strip()
        if raw:
            target = Path(raw).expanduser()
            try:
                index = _pack_member(target, "tree.yaml", "tree_file") if target.is_dir() else target
                if index is None:
                    return (raw, target.stat().st_mtime_ns, ())
                return (raw, index.stat().st_mtime_ns, _shards_mtime_key(index))
            except OSError:
                return (raw, None, ())
    reg_pack = _active_registry_pack_dir()
    if reg_pack is not None:
        index = _pack_member(reg_pack, "tree.yaml", "tree_file")
        if index is not None:
            try:
                return (str(reg_pack), index.stat().st_mtime_ns, _shards_mtime_key(index))
            except OSError:
                return (str(reg_pack), None, ())
    try:
        return ("", DEFAULT_TREE_PATH.stat().st_mtime_ns, _shards_mtime_key(DEFAULT_TREE_PATH))
    except OSError:
        return ("", None, ())


def load() -> Catalog:
    """The active catalog, resolved against the active Soul Tree; empty when off or unreadable."""
    path = catalog_path()
    if path is None:
        return Catalog()
    try:
        key = (str(path), path.stat().st_mtime, _tree_key())
    except OSError:
        return Catalog()
    with _lock:
        if key in _cache:
            return _cache[key]
    try:
        catalog, errors = parse(load_document(path))
    except Exception as exc:  # a broken catalog must never block capture
        print(f"[WARN] activity catalog unreadable ({path}): {exc}")
        catalog, errors = Catalog(), []
    if errors:
        print(f"[WARN] activity catalog {path}: {len(errors)} problem(s), e.g. {errors[0]}")
    catalog.source = str(path)
    resolved: dict[str, tuple[CatalogPath, ...]] = {}
    homes: dict[str, CatalogPath] = {}
    skipped: list[str] = []
    if any(not e.is_errand for e in catalog.entries):
        try:
            tree = _tree_view()
        except Exception as exc:
            print(f"[WARN] activity catalog: Soul Tree unavailable ({exc}); tagging entries skipped")
            tree = None
        for entry in catalog.entries:
            if entry.is_errand:
                continue
            nodes = [tree.get_node(node) if tree is not None else None for node in entry.nodes]
            if not nodes or any(n is None for n in nodes):
                skipped.append(entry.phrase)
                continue
            resolved[entry.phrase] = tuple(CatalogPath(n.category, tuple(n.path), n.id) for n in nodes)
            home = tree.second_home(nodes[0].id) if len(nodes) == 1 else None
            if home is not None:
                homes[entry.phrase] = CatalogPath(home.category, tuple(home.path), home.id, "also_in")
    if skipped:
        print(f"[WARN] activity catalog {path}: {len(skipped)} entr(ies) point at missing Soul Tree "
              f"nodes and are skipped (run `atma soul-tree validate`).")
    catalog.resolved = resolved
    catalog.homes = homes
    catalog.skipped = tuple(skipped)
    with _lock:
        _cache.clear()
        _cache[key] = catalog
    return catalog


_roots_cache: dict[tuple, tuple[str, ...]] = {}


def roots() -> tuple[str, ...]:
    """The active Soul Tree's roots (cached until the tree file changes)."""
    key = _tree_key()
    with _lock:
        if key in _roots_cache:
            return _roots_cache[key]
    try:
        value = tuple(_tree_view().roots)
    except Exception:
        value = ()
    with _lock:
        _roots_cache.clear()
        _roots_cache[key] = value
    return value


def reset() -> None:
    with _lock:
        _cache.clear()
        _roots_cache.clear()


def revision() -> int:
    """The active catalog's revision, recorded on every decision as ``catalog_revision``."""
    return load().revision


def second_homes_enabled() -> bool:
    """Whether a task may link nodes in two roots (``ATMA_CLASSIFIER_MULTI_ROOT``, on by default)."""
    return os.environ.get("ATMA_CLASSIFIER_MULTI_ROOT", "1").strip() != "0"


def match(title: str, description: str | None = "", hint: str | None = None, *,
          errands: bool = True) -> Match | None:
    return load().match(title, description, hint, errands=errands)


def declines_activity(title: str) -> bool:
    """Only treat "no ... today" as a decline when the middle names a known activity.

    "No phone today" and "no equipment workout today" can be positive goals.
    """
    declined = _DECLINED_ACTIVITY.fullmatch(title.strip())
    return declined is not None and match(declined[1]) is not None


def catalog_paths(hint: str | None = None) -> dict[str, dict[tuple[str, ...], tuple[str, ...]]]:
    return load().paths(hint)


def lookup(title, description="", category=None):
    """(root, path, method) for a growth title: the catalog's first path, else pending."""
    if not (title or "").strip():
        raise ValueError("Enter a task title.")
    hit = match(title, description, category, errands=False)
    if hit is not None and hit.paths:
        first = hit.paths[0]
        return first.category, list(first.path), "catalog"
    return category or "unclassified", [], "pending"
