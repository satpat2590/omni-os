#!/usr/bin/env python3
"""Read and summarize Gardener structured telemetry JSONL and Pi session JSONL traces."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

FENCE_RE = re.compile(r"Omni scope fence|Use gardener_sync_odin", re.IGNORECASE)
SECRET_PATTERNS = (
    (re.compile(r"\b(?:sk-or-v1-[A-Za-z0-9_-]{8,}|sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{12,}|AIza[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,})\b"), "[REDACTED]"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(://[^:\s/@]+:)[^@\s/]+(@)"), r"\1[REDACTED]\2"),
    (re.compile(r"(\b[A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD|DATABASE_URL|POSTGRES_URL|AUTH)[A-Z0-9_]*\s*[=:]\s*)([^\s'\",;]+)", re.IGNORECASE), r"\1[REDACTED]"),
)


def redact_secrets(text: str) -> str:
    out = text
    for pattern, repl in SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def safe_truncate(text: str, max_chars: int = 240) -> str:
    cleaned = re.sub(r"\s+", " ", redact_secrets(text)).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max(0, max_chars - 3)] + "..."


def _summarize_args(args: Any) -> str:
    if args is None:
        return ""
    if isinstance(args, str):
        return safe_truncate(args)
    if isinstance(args, dict):
        if isinstance(args.get("command"), str):
            return safe_truncate(args["command"])
        if isinstance(args.get("path"), str):
            return safe_truncate(args["path"])
        try:
            return safe_truncate(json.dumps(args, sort_keys=True))
        except TypeError:
            return ""
    return safe_truncate(str(args))


def _extract_content_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    if isinstance(content, dict) and isinstance(content.get("text"), str):
        return content["text"]
    return str(content)


def _detect_format(records: list[dict[str, Any]]) -> str:
    for rec in records:
        if "event" in rec and rec.get("event") in {
            "session_start",
            "tool_call",
            "tool_result",
            "fence_block",
            "turn_end",
        }:
            return "telemetry"
        if rec.get("type") in {"session", "message", "model_change"}:
            return "pi_session"
    return "telemetry"


def parse_trace_file(path: Path) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                records.append(parsed)

    fmt = _detect_format(records)
    if fmt == "telemetry":
        return _parse_telemetry_records(path, records)
    return _parse_pi_session_records(path, records)


def _parse_telemetry_records(path: Path, records: list[dict[str, Any]]) -> dict[str, Any]:
    session_id = path.name.removesuffix(".telemetry.jsonl").removesuffix(".jsonl")
    started_at: str | None = None
    updated_at: str | None = None
    model: str | None = None
    provider: str | None = None
    cwd: str | None = None
    branch: str | None = None

    turns = 0
    tool_calls = 0
    tool_errors = 0
    fence_blocks = 0
    retries = 0
    tool_counts: Counter[str] = Counter()
    fence_reasons: list[dict[str, str]] = []
    tokens = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "reasoning": 0, "total": 0}
    cost_usd = 0.0

    seen_sigs: set[str] = set()
    last_failed_tool: str | None = None
    fence_call_ids: set[str] = set()

    for rec in records:
        ts = rec.get("ts")
        if isinstance(ts, str):
            if started_at is None:
                started_at = ts
            updated_at = ts
        if isinstance(rec.get("session_id"), str) and rec["session_id"]:
            session_id = rec["session_id"]

        ev = rec.get("event")
        if ev == "session_start":
            if rec.get("model"):
                model = str(rec["model"])
            if rec.get("provider"):
                provider = str(rec["provider"])
            if rec.get("cwd"):
                cwd = str(rec["cwd"])
            if rec.get("branch"):
                branch = str(rec["branch"])
        elif ev == "tool_call":
            tname = str(rec.get("toolName") or "unknown")
            inp = str(rec.get("inputSummary") or "")
            tool_calls += 1
            tool_counts[tname] += 1
            sig = f"{tname}::{inp}"
            if (last_failed_tool is not None and last_failed_tool == tname) or (inp and sig in seen_sigs):
                retries += 1
            seen_sigs.add(sig)
        elif ev == "tool_result":
            tname = str(rec.get("toolName") or "unknown")
            is_err = bool(rec.get("isError"))
            if is_err:
                tool_errors += 1
                last_failed_tool = tname
            else:
                last_failed_tool = None
        elif ev == "fence_block":
            cid = str(rec.get("toolCallId") or "")
            if not cid or cid not in fence_call_ids:
                if cid:
                    fence_call_ids.add(cid)
                fence_blocks += 1
                fence_reasons.append(
                    {
                        "toolName": str(rec.get("toolName") or "unknown"),
                        "reason": safe_truncate(str(rec.get("reason") or "")),
                    }
                )
        elif ev == "turn_end":
            turns += 1
            if rec.get("model"):
                model = str(rec["model"])
            if rec.get("provider"):
                provider = str(rec["provider"])
            tok = rec.get("tokens")
            if isinstance(tok, dict):
                for key in tokens:
                    tokens[key] += int(tok.get(key) or 0)
            cost_usd += float(rec.get("cost_usd") or 0.0)

    return {
        "schema_version": 1,
        "format": "telemetry",
        "path": str(path),
        "session_id": session_id,
        "started_at": started_at,
        "updated_at": updated_at,
        "cwd": cwd,
        "branch": branch,
        "model": model,
        "provider": provider,
        "turns": turns,
        "tool_calls": tool_calls,
        "tool_errors": tool_errors,
        "fence_blocks": fence_blocks,
        "retries": retries,
        "tool_counts": dict(tool_counts),
        "fence_reasons": fence_reasons[:20],
        "tokens": tokens,
        "cost_usd": round(cost_usd, 8),
    }


def _parse_pi_session_records(path: Path, records: list[dict[str, Any]]) -> dict[str, Any]:
    session_id = path.stem
    started_at: str | None = None
    updated_at: str | None = None
    model: str | None = None
    provider: str | None = None
    cwd: str | None = None

    turns = 0
    tool_calls = 0
    tool_errors = 0
    fence_blocks = 0
    retries = 0
    tool_counts: Counter[str] = Counter()
    fence_reasons: list[dict[str, str]] = []
    tokens = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "reasoning": 0, "total": 0}
    cost_usd = 0.0

    seen_sigs: set[str] = set()
    last_failed_tool: str | None = None

    for rec in records:
        ts = rec.get("timestamp")
        if isinstance(ts, str):
            if started_at is None:
                started_at = ts
            updated_at = ts

        rtype = rec.get("type")
        if rtype == "session":
            if rec.get("id"):
                session_id = str(rec["id"])
            if rec.get("cwd"):
                cwd = str(rec["cwd"])
        elif rtype == "model_change":
            if rec.get("modelId"):
                model = str(rec["modelId"])
            if rec.get("provider"):
                provider = str(rec["provider"])
        elif rtype == "message":
            msg = rec.get("message")
            if not isinstance(msg, dict):
                continue
            role = msg.get("role")
            if role == "assistant":
                turns += 1
                if msg.get("model"):
                    model = str(msg["model"])
                if msg.get("provider"):
                    provider = str(msg["provider"])
                usage = msg.get("usage")
                if isinstance(usage, dict):
                    t_in = int(usage.get("input") or 0)
                    t_out = int(usage.get("output") or 0)
                    t_cr = int(usage.get("cacheRead") or 0)
                    t_cw = int(usage.get("cacheWrite") or 0)
                    t_rs = int(usage.get("reasoning") or 0)
                    t_tot = int(usage.get("totalTokens") or (t_in + t_out + t_cr + t_cw))
                    tokens["input"] += t_in
                    tokens["output"] += t_out
                    tokens["cacheRead"] += t_cr
                    tokens["cacheWrite"] += t_cw
                    tokens["reasoning"] += t_rs
                    tokens["total"] += t_tot
                    cost = usage.get("cost")
                    if isinstance(cost, dict):
                        cost_usd += float(cost.get("total") or 0.0)
                    elif isinstance(cost, (int, float)):
                        cost_usd += float(cost)
                content = msg.get("content")
                if isinstance(content, list):
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "toolCall":
                            tname = str(block.get("name") or "unknown")
                            inp = _summarize_args(block.get("arguments"))
                            tool_calls += 1
                            tool_counts[tname] += 1
                            sig = f"{tname}::{inp}"
                            if (last_failed_tool is not None and last_failed_tool == tname) or (inp and sig in seen_sigs):
                                retries += 1
                            seen_sigs.add(sig)
            elif role == "toolResult":
                tname = str(msg.get("toolName") or "unknown")
                is_err = bool(msg.get("isError"))
                text = _extract_content_text(msg.get("content"))
                if is_err:
                    tool_errors += 1
                    last_failed_tool = tname
                    if FENCE_RE.search(text):
                        fence_blocks += 1
                        fence_reasons.append(
                            {
                                "toolName": tname,
                                "reason": safe_truncate(text),
                            }
                        )
                else:
                    last_failed_tool = None

    return {
        "schema_version": 1,
        "format": "pi_session",
        "path": str(path),
        "session_id": session_id,
        "started_at": started_at,
        "updated_at": updated_at,
        "cwd": cwd,
        "branch": None,
        "model": model,
        "provider": provider,
        "turns": turns,
        "tool_calls": tool_calls,
        "tool_errors": tool_errors,
        "fence_blocks": fence_blocks,
        "retries": retries,
        "tool_counts": dict(tool_counts),
        "fence_reasons": fence_reasons[:20],
        "tokens": tokens,
        "cost_usd": round(cost_usd, 8),
    }


def discover_trace_files(telemetry_dir: Path, sessions_dir: Path | None) -> tuple[list[Path], list[Path]]:
    telemetry_files: list[Path] = []
    if telemetry_dir.is_dir():
        telemetry_files = sorted(
            (p for p in telemetry_dir.glob("*.telemetry.jsonl") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    session_files: list[Path] = []
    if sessions_dir and sessions_dir.is_dir():
        session_files = sorted(
            (p for p in sessions_dir.glob("*.jsonl") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    return telemetry_files, session_files


def load_all_summaries(telemetry_dir: Path, sessions_dir: Path | None) -> list[dict[str, Any]]:
    telemetry_files, session_files = discover_trace_files(telemetry_dir, sessions_dir)
    summaries: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for p in telemetry_files:
        s = parse_trace_file(p)
        seen_ids.add(s["session_id"])
        summaries.append(s)
    for p in session_files:
        s = parse_trace_file(p)
        if s["session_id"] in seen_ids:
            continue
        seen_ids.add(s["session_id"])
        summaries.append(s)
    summaries.sort(key=lambda s: (s.get("updated_at") or s.get("started_at") or ""), reverse=True)
    return summaries


def format_single_human(summary: dict[str, Any]) -> str:
    tok = summary.get("tokens") or {}
    lines = [
        f"Gardener Trace: {summary['session_id']} ({summary['format']})",
        f"  File:        {summary['path']}",
        f"  Model:       {summary.get('model') or 'unknown'} ({summary.get('provider') or 'unknown'})",
        f"  Window:      {summary.get('started_at') or '-'} -> {summary.get('updated_at') or '-'}",
        f"  Turns:       {summary['turns']}",
        f"  Tool calls:  {summary['tool_calls']} (errors={summary['tool_errors']}, fence_blocks={summary['fence_blocks']}, retries={summary['retries']})",
        f"  Tokens:      total={tok.get('total', 0)} (in={tok.get('input', 0)}, out={tok.get('output', 0)}, cache_read={tok.get('cacheRead', 0)})",
        f"  Cost (USD):  ${summary['cost_usd']:.6f}",
    ]
    tool_counts = summary.get("tool_counts") or {}
    if tool_counts:
        top = ", ".join(f"{k}={v}" for k, v in sorted(tool_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10])
        lines.append(f"  Tools:       {top}")
    reasons = summary.get("fence_reasons") or []
    if reasons:
        lines.append("  Fence blocks:")
        for item in reasons[:5]:
            lines.append(f"    - [{item.get('toolName', 'unknown')}] {item.get('reason', '')}")
    return "\n".join(lines)


def format_list_human(summaries: list[dict[str, Any]]) -> str:
    if not summaries:
        return "No Gardener traces found."
    lines = ["SESSION_ID                               FORMAT      TURNS  TOOLS  ERR  FENCE  RETRY  COST_USD    UPDATED"]
    for s in summaries:
        sid = str(s["session_id"])[:38]
        fmt = str(s["format"])[:10]
        upd = str(s.get("updated_at") or s.get("started_at") or "-")[:19]
        lines.append(
            f"{sid:<40} {fmt:<10} {s['turns']:>6} {s['tool_calls']:>6} {s['tool_errors']:>4} {s['fence_blocks']:>6} {s['retries']:>6}  ${s['cost_usd']:<9.5f} {upd}"
        )
    return "\n".join(lines)


def compute_stats(summaries: list[dict[str, Any]]) -> dict[str, Any]:
    tool_totals: Counter[str] = Counter()
    tokens = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "reasoning": 0, "total": 0}
    total_turns = 0
    total_tools = 0
    total_errors = 0
    total_fence = 0
    total_retries = 0
    total_cost = 0.0
    recent_fences: list[dict[str, str]] = []

    for s in summaries:
        total_turns += int(s["turns"])
        total_tools += int(s["tool_calls"])
        total_errors += int(s["tool_errors"])
        total_fence += int(s["fence_blocks"])
        total_retries += int(s["retries"])
        total_cost += float(s["cost_usd"])
        for name, count in (s.get("tool_counts") or {}).items():
            tool_totals[name] += int(count)
        tok = s.get("tokens") or {}
        for k in tokens:
            tokens[k] += int(tok.get(k) or 0)
        for item in s.get("fence_reasons") or []:
            if len(recent_fences) < 10:
                recent_fences.append(item)

    return {
        "sessions": len(summaries),
        "turns": total_turns,
        "tool_calls": total_tools,
        "tool_errors": total_errors,
        "fence_blocks": total_fence,
        "retries": total_retries,
        "tokens": tokens,
        "cost_usd": round(total_cost, 8),
        "top_tools": dict(tool_totals.most_common(12)),
        "recent_fence_blocks": recent_fences,
    }


def format_stats_human(stats: dict[str, Any]) -> str:
    tok = stats["tokens"]
    lines = [
        f"Gardener Trace Stats ({stats['sessions']} sessions)",
        f"  Turns:        {stats['turns']}",
        f"  Tool calls:   {stats['tool_calls']} (errors={stats['tool_errors']}, fence_blocks={stats['fence_blocks']}, retries={stats['retries']})",
        f"  Tokens:       total={tok['total']} (in={tok['input']}, out={tok['output']}, cache_read={tok['cacheRead']})",
        f"  Total cost:   ${stats['cost_usd']:.6f}",
    ]
    if stats["top_tools"]:
        top = ", ".join(f"{k}={v}" for k, v in stats["top_tools"].items())
        lines.append(f"  Top tools:    {top}")
    if stats["recent_fence_blocks"]:
        lines.append("  Recent fence blocks:")
        for item in stats["recent_fence_blocks"][:5]:
            lines.append(f"    - [{item.get('toolName', 'unknown')}] {item.get('reason', '')}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gardener trace", description="Inspect Gardener telemetry and Pi session traces.")
    parser.add_argument("target", nargs="?", default="latest", help="'latest', 'list', 'stats', or path to a JSONL trace file")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")
    parser.add_argument("--telemetry-dir", default=os.environ.get("OMNI_GARDENER_TELEMETRY_DIR") or str(Path.home() / ".local/share/omni/gardener/traces"))
    parser.add_argument("--sessions-dir", default=os.environ.get("OMNI_GARDENER_SESSIONS_DIR") or "")
    args = parser.parse_args(argv)

    telemetry_dir = Path(args.telemetry_dir).expanduser()
    sessions_dir = Path(args.sessions_dir).expanduser() if args.sessions_dir else None
    target = args.target

    if target == "list":
        summaries = load_all_summaries(telemetry_dir, sessions_dir)
        print(json.dumps(summaries, indent=2) if args.as_json else format_list_human(summaries))
        return 0

    if target == "stats":
        summaries = load_all_summaries(telemetry_dir, sessions_dir)
        stats = compute_stats(summaries)
        print(json.dumps(stats, indent=2) if args.as_json else format_stats_human(stats))
        return 0

    if target == "latest":
        telemetry_files, session_files = discover_trace_files(telemetry_dir, sessions_dir)
        chosen = telemetry_files[0] if telemetry_files else (session_files[0] if session_files else None)
        if chosen is None:
            if args.as_json:
                print(json.dumps({"error": "no_traces_found", "telemetry_dir": str(telemetry_dir), "sessions_dir": str(sessions_dir) if sessions_dir else None}))
            else:
                print(f"gardener trace: no traces found in {telemetry_dir}" + (f" or {sessions_dir}" if sessions_dir else ""), file=sys.stderr)
            return 1
        summary = parse_trace_file(chosen)
        print(json.dumps(summary, indent=2) if args.as_json else format_single_human(summary))
        return 0

    file_path = Path(target).expanduser()
    if not file_path.is_file():
        if args.as_json:
            print(json.dumps({"error": "file_not_found", "path": str(file_path)}))
        else:
            print(f"gardener trace: file not found: {file_path}", file=sys.stderr)
        return 2

    summary = parse_trace_file(file_path)
    print(json.dumps(summary, indent=2) if args.as_json else format_single_human(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
