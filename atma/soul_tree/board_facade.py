"""Thin CLI facade for the Soul Tree Kanban board (`atma soul-tree board ...`).

Delegates all board reads and writes to ``core/bin/omni-board`` with
``--domain soul-tree`` pre-bound so ``atma/`` stays completely decoupled from
Postgres board credentials and ``~/.config/omni/*.env``.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any, Callable, Mapping, Optional, Sequence, Union

SOUL_TREE_BOARD_DOMAIN = "soul-tree"

KIND_TO_LABELS: dict[str, tuple[str, ...]] = {
    "missing-node": ("triage", "missing-node"),
    "rubric-overlap": ("triage", "rubric-overlap"),
    "classifier-bug": ("triage", "classifier-bug"),
    "calibration": ("triage", "calibration"),
    "expansion": ("expansion",),
}

VALID_BOARD_KINDS: tuple[str, ...] = tuple(KIND_TO_LABELS.keys())

BOARD_STATUSES: tuple[str, ...] = (
    "backlog",
    "ready",
    "in_progress",
    "review",
    "blocked",
    "done",
    "dropped",
)

RunnerFn = Callable[..., subprocess.CompletedProcess]


class SoulTreeBoardError(RuntimeError):
    """Raised when a Soul Tree board facade operation fails."""


def _repo_root_candidates(repo_root: Optional[Union[str, Path]] = None) -> list[Path]:
    candidates: list[Path] = []
    if repo_root is not None:
        candidates.append(Path(repo_root).expanduser().resolve())
    checkout_root = Path(__file__).resolve().parents[2]
    candidates.append(checkout_root)
    proc = subprocess.run(
        ["git", "-C", str(checkout_root), "rev-parse", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        raw = Path(proc.stdout.strip())
        common_dir = raw if raw.is_absolute() else (checkout_root / raw).resolve()
        candidates.append(common_dir.parent)
    seen: list[Path] = []
    for cand in candidates:
        if cand not in seen:
            seen.append(cand)
    return seen


def resolve_omni_board_bin(repo_root: Optional[Union[str, Path]] = None) -> Path:
    """Locate ``core/bin/omni-board`` without reading any secret env files."""
    override = (os.environ.get("OMNI_BOARD_BIN") or "").strip()
    if override:
        cand = Path(override).expanduser()
        if cand.is_file():
            return cand.resolve()
        raise SoulTreeBoardError(f"OMNI_BOARD_BIN points to a missing file: {cand}")

    for root in _repo_root_candidates(repo_root):
        cand = root / "core" / "bin" / "omni-board"
        if cand.is_file():
            return cand.resolve()

    raise SoulTreeBoardError(
        "Could not locate core/bin/omni-board. Run from an Omni OS checkout or set OMNI_BOARD_BIN."
    )


def _detect_unmigrated_domain_error(stderr: str, stdout: str = "") -> Optional[str]:
    combined = f"{stderr}\n{stdout}".lower()
    if not combined.strip():
        return None
    if "unrecognized arguments" in combined and any(
        flag in combined for flag in ("--domain", "--label", "--meta-json")
    ):
        return (
            "The installed core/bin/omni-board does not yet support --domain/--label/--meta-json "
            "(OMNI-51). Merge OMNI-51 and have the board owner run `omni board migrate`."
        )
    if any(
        phrase in combined
        for phrase in (
            "004_domains_and_labels",
            "missing domain",
            "undefined column",
            "column \"domain\"",
            "column \"labels\"",
            "column \"metadata\"",
            "column c.domain",
            "run `omni board migrate`",
            "run omni board migrate",
        )
    ):
        return (
            "The live Omni board database is missing migration 004_domains_and_labels.sql "
            "(domain/labels/metadata). Ask the board owner to run `omni board migrate`."
        )
    return None


def _clean_error_message(stderr: str, stdout: str, returncode: int) -> str:
    unmigrated = _detect_unmigrated_domain_error(stderr, stdout)
    if unmigrated:
        return unmigrated
    text = (stderr or stdout or "").strip()
    if not text:
        return f"core/bin/omni-board failed with exit code {returncode}."
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    # Never surface multi-line Python tracebacks; surface the concise error line.
    if lines and lines[0].startswith("Traceback (most recent call last):"):
        return f"Soul Tree board command failed: {lines[-1]}"
    return lines[0]


def run_omni_board(
    argv: Sequence[str],
    *,
    expect_json: bool = True,
    board_bin: Optional[Union[str, Path]] = None,
    repo_root: Optional[Union[str, Path]] = None,
    env: Optional[Mapping[str, str]] = None,
    runner: Optional[RunnerFn] = None,
) -> Any:
    """Execute ``core/bin/omni-board`` with ``argv`` and return parsed JSON or text."""
    exe = Path(board_bin).expanduser() if board_bin is not None else resolve_omni_board_bin(repo_root)
    cmd = [str(exe), *[str(a) for a in argv]]
    if expect_json and "--json" not in cmd:
        cmd.append("--json")

    call_env = os.environ.copy()
    if env:
        call_env.update({str(k): str(v) for k, v in env.items()})

    run_fn = runner or subprocess.run
    try:
        proc = run_fn(
            cmd,
            capture_output=True,
            text=True,
            env=call_env,
            check=False,
        )
    except OSError as exc:
        raise SoulTreeBoardError(f"Failed to invoke {exe}: {exc}") from exc

    if proc.returncode != 0:
        raise SoulTreeBoardError(
            _clean_error_message(proc.stderr or "", proc.stdout or "", proc.returncode)
        )

    out = (proc.stdout or "").strip()
    if not expect_json:
        return out
    if not out:
        return {}
    try:
        return json.loads(out)
    except json.JSONDecodeError as exc:
        raise SoulTreeBoardError(
            f"core/bin/omni-board returned invalid JSON ({exc})."
        ) from exc


def _normalize_labels(kind: Optional[str] = None, labels: Sequence[str] = ()) -> list[str]:
    merged: list[str] = []
    if kind:
        key = kind.strip().lower()
        if key not in KIND_TO_LABELS:
            raise ValueError(
                f"Unknown Soul Tree board kind {kind!r}; expected one of: {', '.join(VALID_BOARD_KINDS)}."
            )
        for lbl in KIND_TO_LABELS[key]:
            if lbl not in merged:
                merged.append(lbl)
    for raw in labels:
        lbl = str(raw).strip().lower()
        if lbl and lbl not in merged:
            merged.append(lbl)
    return merged


def _normalize_title_key(title: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (title or "").casefold()))


def find_duplicate_open_card(
    cards: Sequence[Mapping[str, Any]],
    *,
    title: str,
    probe_signature: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Find an existing open Soul Tree card matching ``probe_signature`` or normalized title."""
    target_title_key = _normalize_title_key(title)
    for card in cards:
        if str(card.get("status") or "").lower() in ("done", "dropped"):
            continue
        meta = card.get("metadata")
        if probe_signature and isinstance(meta, Mapping):
            if str(meta.get("probe_signature") or "").strip() == probe_signature:
                return dict(card)
        if target_title_key and _normalize_title_key(str(card.get("title") or "")) == target_title_key:
            return dict(card)
    return None


def board_list(
    *,
    statuses: Optional[Sequence[str]] = None,
    labels: Sequence[str] = (),
    mine: bool = False,
    include_all: bool = False,
    scope: Optional[str] = None,
    domain: str = SOUL_TREE_BOARD_DOMAIN,
    board_bin: Optional[Union[str, Path]] = None,
    repo_root: Optional[Union[str, Path]] = None,
    env: Optional[Mapping[str, str]] = None,
    runner: Optional[RunnerFn] = None,
) -> list[dict[str, Any]]:
    argv: list[str] = ["list", "--domain", domain]
    if statuses:
        argv.extend(["--status", *[str(s) for s in statuses]])
    if scope:
        argv.extend(["--scope", scope])
    for lbl in _normalize_labels(labels=labels):
        argv.extend(["--label", lbl])
    if mine:
        argv.append("--mine")
    if include_all:
        argv.append("--all")
    data = run_omni_board(
        argv,
        expect_json=True,
        board_bin=board_bin,
        repo_root=repo_root,
        env=env,
        runner=runner,
    )
    return list(data) if isinstance(data, list) else []


def board_next(
    *,
    labels: Sequence[str] = (),
    scope: Optional[str] = None,
    domain: str = SOUL_TREE_BOARD_DOMAIN,
    board_bin: Optional[Union[str, Path]] = None,
    repo_root: Optional[Union[str, Path]] = None,
    env: Optional[Mapping[str, str]] = None,
    runner: Optional[RunnerFn] = None,
) -> list[dict[str, Any]]:
    argv: list[str] = ["next", "--domain", domain]
    if scope:
        argv.extend(["--scope", scope])
    for lbl in _normalize_labels(labels=labels):
        argv.extend(["--label", lbl])
    data = run_omni_board(
        argv,
        expect_json=True,
        board_bin=board_bin,
        repo_root=repo_root,
        env=env,
        runner=runner,
    )
    return list(data) if isinstance(data, list) else []


def board_show(
    card: Union[int, str],
    *,
    board_bin: Optional[Union[str, Path]] = None,
    repo_root: Optional[Union[str, Path]] = None,
    env: Optional[Mapping[str, str]] = None,
    runner: Optional[RunnerFn] = None,
) -> dict[str, Any]:
    data = run_omni_board(
        ["show", str(card)],
        expect_json=True,
        board_bin=board_bin,
        repo_root=repo_root,
        env=env,
        runner=runner,
    )
    return dict(data) if isinstance(data, Mapping) else {}


def board_add(
    title: str,
    *,
    body: str = "",
    scope: str = "base",
    priority: int = 2,
    ready: bool = False,
    kind: Optional[str] = None,
    labels: Sequence[str] = (),
    metadata: Optional[Mapping[str, Any]] = None,
    domain: str = SOUL_TREE_BOARD_DOMAIN,
    deduplicate: bool = False,
    board_bin: Optional[Union[str, Path]] = None,
    repo_root: Optional[Union[str, Path]] = None,
    env: Optional[Mapping[str, str]] = None,
    runner: Optional[RunnerFn] = None,
) -> dict[str, Any]:
    clean_title = (title or "").strip()
    if not clean_title:
        raise ValueError("Card title cannot be empty.")
    if not (1 <= int(priority) <= 5):
        raise ValueError("Priority must be between 1 and 5.")

    resolved_labels = _normalize_labels(kind=kind, labels=labels)
    probe_sig = None
    if isinstance(metadata, Mapping) and metadata.get("probe_signature"):
        probe_sig = str(metadata["probe_signature"]).strip()

    if deduplicate:
        existing_cards = board_list(
            domain=domain,
            board_bin=board_bin,
            repo_root=repo_root,
            env=env,
            runner=runner,
        )
        dup = find_duplicate_open_card(
            existing_cards,
            title=clean_title,
            probe_signature=probe_sig,
        )
        if dup is not None:
            return {
                "created": False,
                "deduplicated": True,
                "card": dup,
            }

    argv: list[str] = [
        "add",
        clean_title,
        "--scope",
        scope,
        "--domain",
        domain,
        "--priority",
        str(int(priority)),
    ]
    if body:
        argv.extend(["--body", body])
    if ready:
        argv.append("--ready")
    for lbl in resolved_labels:
        argv.extend(["--label", lbl])
    if metadata is not None:
        argv.extend(["--meta-json", json.dumps(dict(metadata), ensure_ascii=False, sort_keys=True)])

    card = run_omni_board(
        argv,
        expect_json=True,
        board_bin=board_bin,
        repo_root=repo_root,
        env=env,
        runner=runner,
    )
    if deduplicate:
        return {
            "created": True,
            "deduplicated": False,
            "card": card,
        }
    return dict(card) if isinstance(card, Mapping) else {}


def board_claim(
    card: Union[int, str],
    *,
    branch: Optional[str] = None,
    force: bool = False,
    board_bin: Optional[Union[str, Path]] = None,
    repo_root: Optional[Union[str, Path]] = None,
    env: Optional[Mapping[str, str]] = None,
    runner: Optional[RunnerFn] = None,
) -> dict[str, Any]:
    argv: list[str] = ["claim", str(card)]
    if branch:
        argv.extend(["--branch", branch])
    if force:
        argv.append("--force")
    data = run_omni_board(
        argv,
        expect_json=True,
        board_bin=board_bin,
        repo_root=repo_root,
        env=env,
        runner=runner,
    )
    return dict(data) if isinstance(data, Mapping) else {}


def board_comment(
    card: Union[int, str],
    text: str,
    *,
    board_bin: Optional[Union[str, Path]] = None,
    repo_root: Optional[Union[str, Path]] = None,
    env: Optional[Mapping[str, str]] = None,
    runner: Optional[RunnerFn] = None,
) -> dict[str, Any]:
    data = run_omni_board(
        ["comment", str(card), text],
        expect_json=True,
        board_bin=board_bin,
        repo_root=repo_root,
        env=env,
        runner=runner,
    )
    return dict(data) if isinstance(data, Mapping) else {}


def board_move(
    card: Union[int, str],
    status: str,
    *,
    note: str = "",
    force: bool = False,
    board_bin: Optional[Union[str, Path]] = None,
    repo_root: Optional[Union[str, Path]] = None,
    env: Optional[Mapping[str, str]] = None,
    runner: Optional[RunnerFn] = None,
) -> dict[str, Any]:
    if status not in BOARD_STATUSES:
        raise ValueError(f"Unknown status {status!r}; expected one of: {', '.join(BOARD_STATUSES)}.")
    argv: list[str] = ["move", str(card), status]
    if note:
        argv.extend(["--note", note])
    if force:
        argv.append("--force")
    data = run_omni_board(
        argv,
        expect_json=True,
        board_bin=board_bin,
        repo_root=repo_root,
        env=env,
        runner=runner,
    )
    return dict(data) if isinstance(data, Mapping) else {}


def board_release(
    card: Union[int, str],
    *,
    note: str = "",
    force: bool = False,
    board_bin: Optional[Union[str, Path]] = None,
    repo_root: Optional[Union[str, Path]] = None,
    env: Optional[Mapping[str, str]] = None,
    runner: Optional[RunnerFn] = None,
) -> dict[str, Any]:
    argv: list[str] = ["release", str(card)]
    if note:
        argv.extend(["--note", note])
    if force:
        argv.append("--force")
    data = run_omni_board(
        argv,
        expect_json=True,
        board_bin=board_bin,
        repo_root=repo_root,
        env=env,
        runner=runner,
    )
    return dict(data) if isinstance(data, Mapping) else {}


def _format_card_line(card: Mapping[str, Any]) -> str:
    cid = card.get("id")
    key = f"OMNI-{cid}" if cid is not None else "OMNI-?"
    status = str(card.get("status") or "-")
    prio = card.get("priority", 3)
    domain = str(card.get("domain") or SOUL_TREE_BOARD_DOMAIN)
    labels = card.get("labels") or []
    lbl_str = f"  [{','.join(str(x) for x in labels)}]" if labels else ""
    who = f"  @{card['assignee']}" if card.get("assignee") else ""
    branch = f"  ({card['branch']})" if card.get("branch") else ""
    return f"{key:<9} {status:<12} p{prio} {domain:<10} {card.get('title', '')}{lbl_str}{who}{branch}"


def render_board_result(action: str, payload: Any) -> str:
    """Format a Soul Tree board facade result for terminal readability."""
    if isinstance(payload, list):
        if not payload:
            return "(no soul-tree cards)"
        return "\n".join(_format_card_line(c) for c in payload)
    if isinstance(payload, Mapping):
        if "card" in payload and "deduplicated" in payload:
            prefix = "[existing duplicate]" if payload.get("deduplicated") else "[created]"
            return f"{prefix} {_format_card_line(payload['card'])}"
        if "events" in payload:
            lines = [_format_card_line(payload)]
            if payload.get("body"):
                lines.append("")
                lines.append(str(payload["body"]).rstrip())
                lines.append("")
            for ev in payload.get("events") or []:
                at = str(ev.get("at") or "")[:16]
                actor = ev.get("actor") or "-"
                kind = ev.get("kind") or "-"
                lines.append(f"  {at}  {actor}  {kind}")
            return "\n".join(lines)
        if "comment" in payload and "id" in payload:
            return f"Commented on OMNI-{payload['id']}: {payload['comment']}"
        if "title" in payload:
            return _format_card_line(payload)
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str)
