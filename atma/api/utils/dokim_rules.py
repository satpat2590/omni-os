"""Declarative zero-agentic Dokim verification rule schema, resolution, and evaluation (OMNI-126).

Supports three compatible rule forms in ``tasks.verification`` and ``public.dokim_subtree_rules``:
1. Static trust policy keys (``accept``, ``agent``, ``confirm_above_quality``) — handled at check-in
   time by ``dokim.judge()``.
2. Declarative automated rules (``automated`` / ``rules`` block, or top-level ``clauses``):
   - ``match``: ``"any"`` (OR across clauses) or ``"all"`` (AND across clauses)
   - ``window_hours`` (default 24) & ``grace_hours`` (default 12)
   - ``auto_complete``: bool (proactively create verified completions if none exists in the window)
   - ``clauses``: ``[{provider?, signal, predicates: [{field, op, value}], quality_from?, label?}]``
3. Legacy verifiers (``{"verifier": "whoop_workout"}``) — preserved for full backward compatibility.

Rule resolution order:
1. ``tasks.verification`` if it defines automated rules or a legacy verifier.
2. Most-specific enabled ``public.dokim_subtree_rules`` along the task's Soul Tree tag ancestry
   (e.g. ``physical/movement/strength`` -> ``physical/movement`` -> ``physical``).
3. The Dokim group that ships with the Soul Tree for the task's node (``dokim_groups``), unless the
   task says ``{"verifier": "manual"}``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .dokim_signals import SignalRecord, _as_float, compute_zone3_plus_minutes

VALID_OPERATORS = frozenset({">=", "<=", ">", "<", "==", "!=", "in", "exists"})
VALID_MATCH_MODES = frozenset({"any", "all"})
VALID_ACTORS = frozenset({"owner", "verifier", "agent"})
ALLOWED_TASK_VERIFICATION_KEYS = frozenset({
    "accept",
    "agent",
    "confirm_above_quality",
    "verifier",
    "automated",
    "rules",
    "match",
    "window_hours",
    "grace_hours",
    "auto_complete",
    "clauses",
    "credit_mode",
    "description",
    "provider_precedence",
    "precedence",
    "fallback",
    "fallback_rule",
    "fallback_provider",
})

DEFAULT_WINDOW_HOURS = 24
DEFAULT_GRACE_HOURS = 12


def _slugify(segment: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(segment).strip().lower()).strip("-")


def normalize_subtree_slug(slug: str) -> str:
    """Normalize a Soul Tree subtree slug (e.g. 'Physical/Movement' -> 'physical/movement')."""
    if not isinstance(slug, str) or not slug.strip():
        raise ValueError("subtree_slug must be a non-empty string")
    parts = [_slugify(p) for p in slug.strip().strip("/").split("/") if p.strip()]
    parts = [p for p in parts if p]
    if not parts:
        raise ValueError(f"Invalid subtree_slug {slug!r}")
    return "/".join(parts)


def gym_verification_rule(
    *,
    providers: Optional[Sequence[str]] = ("whoop",),
    min_workout_minutes: float = 20,
    min_hr_delta_bpm: float = 35,
    min_strain: float = 8,
    min_zone3_plus_minutes: Optional[float] = None,
    require_zone3_plus: bool = False,
    window_hours: int = 24,
    grace_hours: int = 12,
    auto_complete: bool = True,
) -> Dict[str, Any]:
    """Built-in declarative gym verification preset.

    Matches when EITHER:
    - a ``workout`` signal has ``duration_min >= 20`` (plus ``zone3_plus_minutes >= X`` when
      ``require_zone3_plus=True``), OR
    - a ``workout`` signal has ``zone3_plus_minutes >= X`` (when ``min_zone3_plus_minutes`` is
      provided and ``require_zone3_plus=False``), OR
    - a ``daily_hr`` signal has ``hr_delta_bpm >= 35`` AND ``strain >= 8``.
    """
    provider_spec: Any
    if providers is None:
        provider_spec = "*"
    elif len(providers) == 1:
        provider_spec = providers[0]
    else:
        provider_spec = list(providers)

    workout_predicates: List[Dict[str, Any]] = [
        {"field": "duration_min", "op": ">=", "value": min_workout_minutes},
    ]
    workout_label = "logged workout"
    if min_zone3_plus_minutes is not None and require_zone3_plus:
        workout_predicates.append(
            {"field": "zone3_plus_minutes", "op": ">=", "value": min_zone3_plus_minutes}
        )
        workout_label = "sustained Zone 3+ workout"

    clauses: List[Dict[str, Any]] = [
        {
            "label": workout_label,
            "provider": provider_spec,
            "signal": "workout",
            "predicates": workout_predicates,
            "quality_from": {
                "field": "strain",
                "bands": [[10, 5], [6, 4]],
                "default": 3,
            },
        },
    ]

    if min_zone3_plus_minutes is not None and not require_zone3_plus:
        clauses.append(
            {
                "label": "sustained Zone 3+ heart-rate",
                "provider": provider_spec,
                "signal": "workout",
                "predicates": [
                    {"field": "zone3_plus_minutes", "op": ">=", "value": min_zone3_plus_minutes},
                ],
                "quality_from": {
                    "field": "zone3_plus_minutes",
                    "bands": [[30, 5], [20, 4]],
                    "default": 3,
                },
            }
        )

    clauses.append(
        {
            "label": "daily heart-rate elevation",
            "provider": provider_spec,
            "signal": "daily_hr",
            "predicates": [
                {"field": "hr_delta_bpm", "op": ">=", "value": min_hr_delta_bpm},
                {"field": "strain", "op": ">=", "value": min_strain},
            ],
            "quality_from": {
                "field": "strain",
                "bands": [[12, 5], [10, 4]],
                "default": 3,
            },
        }
    )

    return {
        "match": "any",
        "window_hours": window_hours,
        "grace_hours": grace_hours,
        "auto_complete": auto_complete,
        "clauses": clauses,
    }


GYM_VERIFICATION_RULE: Dict[str, Any] = gym_verification_rule()


def go_to_the_gym_verification_rule(
    *,
    providers: Optional[Sequence[str]] = ("whoop",),
    min_zone3_plus_minutes: float = 15,
    min_workout_minutes: float = 20,
    min_hr_delta_bpm: float = 35,
    min_strain: float = 8,
    require_zone3_plus: bool = False,
    window_hours: int = 24,
    grace_hours: int = 12,
    auto_complete: bool = True,
) -> Dict[str, Any]:
    """Specialized verification rule for 'Go to the gym' with Zone 3+ sustained HR duration."""
    return gym_verification_rule(
        providers=providers,
        min_workout_minutes=min_workout_minutes,
        min_hr_delta_bpm=min_hr_delta_bpm,
        min_strain=min_strain,
        min_zone3_plus_minutes=min_zone3_plus_minutes,
        require_zone3_plus=require_zone3_plus,
        window_hours=window_hours,
        grace_hours=grace_hours,
        auto_complete=auto_complete,
    )


GO_TO_THE_GYM_RULE: Dict[str, Any] = go_to_the_gym_verification_rule()


def preset_rule_for_task(
    title: str,
    *,
    providers: Optional[Sequence[str]] = ("whoop",),
) -> Optional[Dict[str, Any]]:
    """Return a built-in verification rule preset for well-known task titles, or None."""
    normalized = " ".join(str(title or "").strip().lower().split())
    if normalized in ("go to the gym", "going to the gym"):
        return go_to_the_gym_verification_rule(providers=providers)
    return None


def _validate_quality_from(spec: Any, *, where: str) -> Any:
    if spec is None:
        return None
    if isinstance(spec, int) and not isinstance(spec, bool):
        if not (1 <= spec <= 5):
            raise ValueError(f"{where}: integer quality_from must be between 1 and 5")
        return spec
    if not isinstance(spec, Mapping):
        raise ValueError(f"{where}: quality_from must be an integer 1..5 or an object")
    field_name = spec.get("field")
    if not isinstance(field_name, str) or not field_name.strip():
        raise ValueError(f"{where}.field must be a non-empty string")
    default_q = spec.get("default", 3)
    if not isinstance(default_q, int) or isinstance(default_q, bool) or not (1 <= default_q <= 5):
        raise ValueError(f"{where}.default must be an integer between 1 and 5")
    bands_raw = spec.get("bands", [])
    if not isinstance(bands_raw, list):
        raise ValueError(f"{where}.bands must be a list of [threshold, quality] pairs")
    bands: List[List[Any]] = []
    for idx, pair in enumerate(bands_raw):
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError(f"{where}.bands[{idx}] must be [threshold, quality]")
        thresh, q = pair
        if _as_float(thresh) is None:
            raise ValueError(f"{where}.bands[{idx}][0] must be numeric")
        if not isinstance(q, int) or isinstance(q, bool) or not (1 <= q <= 5):
            raise ValueError(f"{where}.bands[{idx}][1] must be an integer between 1 and 5")
        bands.append([float(thresh), int(q)])
    return {"field": field_name.strip(), "bands": bands, "default": int(default_q)}


def _validate_predicate(pred: Any, *, where: str) -> Dict[str, Any]:
    if not isinstance(pred, Mapping):
        raise ValueError(f"{where} must be an object")
    field_name = pred.get("field")
    if not isinstance(field_name, str) or not field_name.strip():
        raise ValueError(f"{where}.field must be a non-empty string")
    op = pred.get("op")
    if not isinstance(op, str) or op not in VALID_OPERATORS:
        raise ValueError(f"{where}.op must be one of {sorted(VALID_OPERATORS)}, got {op!r}")
    if op == "exists":
        val = pred.get("value", True)
        if not isinstance(val, bool):
            raise ValueError(f"{where}.value for 'exists' must be boolean")
        return {"field": field_name.strip(), "op": op, "value": val}
    if "value" not in pred:
        raise ValueError(f"{where}.value is required for operator {op!r}")
    val = pred["value"]
    if op in (">=", "<=", ">", "<") and _as_float(val) is None:
        raise ValueError(f"{where}.value for {op!r} must be numeric")
    if op == "in" and not isinstance(val, list):
        raise ValueError(f"{where}.value for 'in' must be a list")
    return {"field": field_name.strip(), "op": op, "value": val}


def _validate_clause(clause: Any, *, where: str) -> Dict[str, Any]:
    if not isinstance(clause, Mapping):
        raise ValueError(f"{where} must be an object")
    signal = clause.get("signal")
    if not isinstance(signal, str) or not signal.strip():
        raise ValueError(f"{where}.signal must be a non-empty string")

    provider = clause.get("provider")
    cleaned_provider: Any = None
    if provider is not None:
        if isinstance(provider, str):
            if not provider.strip():
                raise ValueError(f"{where}.provider must be non-empty")
            cleaned_provider = provider.strip()
        elif isinstance(provider, list) and provider and all(isinstance(p, str) and p.strip() for p in provider):
            cleaned_provider = [p.strip() for p in provider]
        else:
            raise ValueError(f"{where}.provider must be a non-empty string or list of strings")

    preds_raw = clause.get("predicates")
    if preds_raw is None:
        preds_raw = []
    if not isinstance(preds_raw, list):
        raise ValueError(f"{where}.predicates must be a list")
    predicates = [_validate_predicate(p, where=f"{where}.predicates[{i}]") for i, p in enumerate(preds_raw)]

    out: Dict[str, Any] = {
        "signal": signal.strip(),
        "predicates": predicates,
    }
    if cleaned_provider is not None:
        out["provider"] = cleaned_provider
    if clause.get("label") is not None:
        out["label"] = str(clause["label"]).strip()
    if "quality_from" in clause and clause["quality_from"] is not None:
        out["quality_from"] = _validate_quality_from(clause["quality_from"], where=f"{where}.quality_from")
    return out


def validate_verification_rule(rule: Any) -> Dict[str, Any]:
    """Validate and normalize a declarative automated verification rule dict."""
    if not isinstance(rule, Mapping):
        raise ValueError("Verification rule must be a JSON object")

    match = rule.get("match", "any")
    if not isinstance(match, str) or match not in VALID_MATCH_MODES:
        raise ValueError(f"rule.match must be 'any' or 'all', got {match!r}")

    window_hours = rule.get("window_hours", DEFAULT_WINDOW_HOURS)
    if _as_float(window_hours) is None or float(window_hours) <= 0 or float(window_hours) > 24 * 31:
        raise ValueError("rule.window_hours must be a number between 0 and 744")

    grace_hours = rule.get("grace_hours", DEFAULT_GRACE_HOURS)
    if _as_float(grace_hours) is None or float(grace_hours) < 0 or float(grace_hours) > 24 * 14:
        raise ValueError("rule.grace_hours must be a number between 0 and 336")

    auto_complete = rule.get("auto_complete", False)
    if not isinstance(auto_complete, bool):
        raise ValueError("rule.auto_complete must be a boolean")

    clauses_raw = rule.get("clauses")
    if not isinstance(clauses_raw, list) or not clauses_raw:
        raise ValueError("rule.clauses must be a non-empty list of verification clauses")
    clauses = [_validate_clause(c, where=f"rule.clauses[{i}]") for i, c in enumerate(clauses_raw)]

    out: Dict[str, Any] = {
        "match": match,
        "window_hours": int(window_hours) if float(window_hours).is_integer() else float(window_hours),
        "grace_hours": int(grace_hours) if float(grace_hours).is_integer() else float(grace_hours),
        "auto_complete": auto_complete,
        "clauses": clauses,
    }
    if rule.get("description") is not None:
        out["description"] = str(rule["description"])
    if rule.get("fallback_provider") is not None:
        fp = rule["fallback_provider"]
        if isinstance(fp, str) and fp.strip():
            out["fallback_provider"] = fp.strip()
        elif isinstance(fp, list) and fp and all(isinstance(p, str) and p.strip() for p in fp):
            out["fallback_provider"] = [p.strip() for p in fp]
        else:
            raise ValueError("rule.fallback_provider must be a non-empty string or list of strings")
    fb_raw = rule.get("fallback") or rule.get("fallback_rule")
    if fb_raw is not None:
        out["fallback"] = validate_verification_rule(fb_raw)
    return out


def rule_with_fallback_providers(
    rule: Mapping[str, Any],
    fallback_providers: Sequence[str],
) -> Dict[str, Any]:
    """Return a copy of ``rule`` whose clauses target ``fallback_providers``."""
    clean = [p.strip() for p in fallback_providers if p and p.strip()]
    if not clean:
        raise ValueError("fallback_providers must be non-empty")
    prov_spec: Any = clean[0] if len(clean) == 1 else clean
    cloned = dict(rule)
    cloned.pop("fallback", None)
    cloned.pop("fallback_rule", None)
    cloned["clauses"] = [
        {**dict(c), "provider": prov_spec}
        for c in (rule.get("clauses") or [])
    ]
    return cloned


def validate_task_verification(spec: Any) -> Optional[Dict[str, Any]]:
    """Validate and normalize a ``tasks.verification`` JSON object (or ``None``)."""
    if spec is None:
        return None
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except ValueError as exc:
            raise ValueError(f"verification must be valid JSON: {exc}") from exc
    if not isinstance(spec, Mapping):
        raise ValueError("verification must be a JSON object or null")

    unknown = sorted(set(spec.keys()) - ALLOWED_TASK_VERIFICATION_KEYS)
    if unknown:
        raise ValueError(f"Unknown verification key(s): {', '.join(unknown)}")

    out: Dict[str, Any] = {}

    # 1. Static trust policy keys
    if "accept" in spec and spec["accept"] is not None:
        accept = spec["accept"]
        if not isinstance(accept, list) or not all(isinstance(a, str) and a in VALID_ACTORS for a in accept):
            raise ValueError(f"verification.accept must be a list of {sorted(VALID_ACTORS)}")
        out["accept"] = list(accept)

    if "agent" in spec and spec["agent"] is not None:
        agent = spec["agent"]
        if not isinstance(agent, Mapping):
            raise ValueError("verification.agent must be an object")
        agent_out: Dict[str, Any] = {}
        if "sources" in agent and agent["sources"] is not None:
            sources = agent["sources"]
            if not isinstance(sources, list) or not all(isinstance(s, str) and s.strip() for s in sources):
                raise ValueError("verification.agent.sources must be a list of non-empty strings")
            agent_out["sources"] = [s.strip() for s in sources]
        if "min_duration" in agent and agent["min_duration"] is not None:
            if _as_float(agent["min_duration"]) is None or float(agent["min_duration"]) < 0:
                raise ValueError("verification.agent.min_duration must be a non-negative number")
            agent_out["min_duration"] = float(agent["min_duration"])
        out["agent"] = agent_out

    if "confirm_above_quality" in spec and spec["confirm_above_quality"] is not None:
        q = spec["confirm_above_quality"]
        if not isinstance(q, int) or isinstance(q, bool) or not (1 <= q <= 5):
            raise ValueError("verification.confirm_above_quality must be an integer between 1 and 5")
        out["confirm_above_quality"] = q

    if "credit_mode" in spec and spec["credit_mode"] is not None:
        cm = spec["credit_mode"]
        if cm not in ("standard", "verified_only"):
            raise ValueError("verification.credit_mode must be 'standard' or 'verified_only'")
        out["credit_mode"] = cm

    if "description" in spec and spec["description"] is not None:
        out["description"] = str(spec["description"])

    # 2. Legacy verifier key
    if "verifier" in spec and spec["verifier"] is not None:
        v = spec["verifier"]
        if not isinstance(v, str) or not v.strip():
            raise ValueError("verification.verifier must be a non-empty string")
        out["verifier"] = v.strip()

    # 3. Declarative automated rules (under 'automated', 'rules', or top-level 'clauses')
    if "automated" in spec and spec["automated"] is not None and "rules" in spec and spec["rules"] is not None:
        raise ValueError("Specify either verification.automated or verification.rules, not both")

    if "automated" in spec and spec["automated"] is not None:
        out["automated"] = validate_verification_rule(spec["automated"])
    elif "rules" in spec and spec["rules"] is not None:
        out["automated"] = validate_verification_rule(spec["rules"])
    elif "clauses" in spec and spec["clauses"] is not None:
        top_rule = {
            k: spec[k]
            for k in ("match", "window_hours", "grace_hours", "auto_complete", "clauses", "description")
            if k in spec
        }
        out.update(validate_verification_rule(top_rule))
    else:
        for opt_key in ("window_hours", "grace_hours", "auto_complete"):
            if opt_key in spec and spec[opt_key] is not None:
                if opt_key == "auto_complete":
                    if not isinstance(spec[opt_key], bool):
                        raise ValueError("verification.auto_complete must be a boolean")
                    out[opt_key] = spec[opt_key]
                else:
                    if _as_float(spec[opt_key]) is None or float(spec[opt_key]) < 0:
                        raise ValueError(f"verification.{opt_key} must be a non-negative number")
                    out[opt_key] = spec[opt_key]

    return out


def parse_task_verification(task: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    raw = task.get("verification")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return dict(raw) if isinstance(raw, Mapping) else None


def extract_automated_rule(spec: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """Return the normalized declarative rule dict inside a task verification spec, if present."""
    if not isinstance(spec, Mapping):
        return None
    if isinstance(spec.get("automated"), Mapping):
        return validate_verification_rule(spec["automated"])
    if isinstance(spec.get("rules"), Mapping):
        return validate_verification_rule(spec["rules"])
    if isinstance(spec.get("clauses"), list) and spec["clauses"]:
        return validate_verification_rule(spec)
    return None


def rule_providers(rule: Mapping[str, Any], *, legacy_verifier: Optional[str] = None) -> Optional[set[str]]:
    """Return the set of explicit provider IDs a rule references, or None if wildcard ('*')."""
    if legacy_verifier:
        if legacy_verifier in ("whoop_workout", "whoop_deficit"):
            return {"whoop", legacy_verifier}
        return {legacy_verifier}
    providers: set[str] = set()
    for clause in rule.get("clauses") or ():
        prov = clause.get("provider")
        if prov is None or prov == "*":
            return None
        if isinstance(prov, str):
            providers.add(prov)
        elif isinstance(prov, list):
            if "*" in prov:
                return None
            providers.update(prov)
    return providers if providers else None


def rule_matches_provider(
    rule: Mapping[str, Any],
    provider_id: Optional[str],
    *,
    legacy_verifier: Optional[str] = None,
) -> bool:
    if not provider_id:
        return True
    allowed = rule_providers(rule, legacy_verifier=legacy_verifier)
    return allowed is None or provider_id in allowed


def task_subtree_ancestry(cur, task: Mapping[str, Any]) -> List[str]:
    """Return Soul Tree subtree slugs for ``task`` ordered from MOST specific to LEAST specific.

    Example: a task tagged under ``Physical -> Movement -> Strength`` produces:
    ``["physical/movement/strength", "physical/movement", "physical"]``.
    """
    task_id = task.get("id")
    slugs_by_depth: List[Tuple[int, str]] = []

    if task_id is not None:
        cur.execute(
            """WITH RECURSIVE paths AS (
                SELECT t.id AS leaf, t.category, t.parent_tag_id, ARRAY[t.name::text] AS names
                  FROM public.tags t
                  JOIN public.task_tags l ON t.id = l.tag_id
                 WHERE l.task_id = %s
                UNION ALL
                SELECT p.leaf, p.category, t.parent_tag_id, t.name::text || p.names
                  FROM paths p
                  JOIN public.tags t ON t.id = p.parent_tag_id
            )
            SELECT leaf, category, names
              FROM paths
             WHERE parent_tag_id IS NULL
             ORDER BY leaf""",
            (int(task_id),),
        )
        for row in cur.fetchall():
            cat = _slugify(row["category"] or "")
            if not cat or cat in ("unclassified", "errand"):
                continue
            parts = [cat] + [_slugify(n) for n in (row["names"] or []) if _slugify(n)]
            for depth in range(len(parts), 0, -1):
                slugs_by_depth.append((depth, "/".join(parts[:depth])))

    # Fallback to task's top-level category (if any) as broadest ancestor.
    cat_slug = _slugify(task.get("category") or "")
    if cat_slug and cat_slug not in ("unclassified", "errand"):
        slugs_by_depth.append((1, cat_slug))

    # Most specific (deepest) first; preserve tag ordering on ties.
    slugs_by_depth.sort(key=lambda pair: -pair[0])
    seen: set[str] = set()
    ordered: List[str] = []
    for _, slug in slugs_by_depth:
        if slug not in seen:
            seen.add(slug)
            ordered.append(slug)
    return ordered


@dataclass
class ResolvedRule:
    """Resolved automated verification rule for a specific task."""

    source: str  # "task" | "task_legacy" | "subtree" | "group"
    rule: Dict[str, Any]
    rule_name: str
    legacy_verifier: Optional[str] = None
    subtree_slug: Optional[str] = None
    subtree_rule_id: Optional[int] = None
    rule_version: Optional[Dict[str, Any]] = None
    group: Optional[Dict[str, Any]] = None  # {"id", "revision"} of the Dokim group, for source "group"

    @property
    def window_hours(self) -> float:
        return float(self.rule.get("window_hours", DEFAULT_WINDOW_HOURS))

    @property
    def grace_hours(self) -> float:
        return float(self.rule.get("grace_hours", DEFAULT_GRACE_HOURS))

    @property
    def auto_complete(self) -> bool:
        if self.legacy_verifier:
            return bool(self.rule.get("auto_complete", True))
        return bool(self.rule.get("auto_complete", False))

    def snapshot(self) -> Dict[str, Any]:
        snap = {
            "source": self.source,
            "rule_name": self.rule_name,
            "legacy_verifier": self.legacy_verifier,
            "subtree_slug": self.subtree_slug,
            "subtree_rule_id": self.subtree_rule_id,
            "rule": self.rule,
        }
        if self.rule_version:
            snap["rule_version"] = self.rule_version
        if self.group:
            snap["group"] = self.group
        return snap

    @classmethod
    def from_snapshot(cls, snap: Mapping[str, Any]) -> Optional["ResolvedRule"]:
        if not isinstance(snap, Mapping) or not snap.get("source"):
            return None
        return cls(
            source=str(snap["source"]),
            rule=dict(snap.get("rule") or {}),
            rule_name=str(snap.get("rule_name") or snap["source"]),
            legacy_verifier=snap.get("legacy_verifier"),
            subtree_slug=snap.get("subtree_slug"),
            subtree_rule_id=snap.get("subtree_rule_id"),
            rule_version=dict(snap["rule_version"]) if isinstance(snap.get("rule_version"), Mapping) else None,
            group=dict(snap["group"]) if isinstance(snap.get("group"), Mapping) else None,
        )


def resolve_task_rule(cur, task: Mapping[str, Any], owner_id: int) -> Optional[ResolvedRule]:
    """Resolve the effective automated Dokim rule for ``task``.

    Precedence:
    1. ``tasks.verification`` declarative rule (``automated``/``rules``/``clauses``).
    2. ``tasks.verification`` legacy ``verifier`` (unless ``"manual"``).
    3. Most-specific enabled ``public.dokim_subtree_rules`` along the task's Soul Tree ancestry.
    4. The Dokim group that ships with the tree, unless the task's ``verifier`` is ``"manual"``.
    """
    spec = parse_task_verification(task)
    if spec is not None:
        auto_rule = extract_automated_rule(spec)
        if auto_rule is not None:
            return ResolvedRule(
                source="task",
                rule=auto_rule,
                rule_name="task_rule",
            )
        verifier_name = spec.get("verifier")
        if isinstance(verifier_name, str) and verifier_name.strip() and verifier_name.strip() != "manual":
            vname = verifier_name.strip()
            return ResolvedRule(
                source="task_legacy",
                rule={
                    "verifier": vname,
                    "window_hours": spec.get("window_hours", DEFAULT_WINDOW_HOURS),
                    "grace_hours": spec.get("grace_hours", DEFAULT_GRACE_HOURS),
                    "auto_complete": spec.get("auto_complete", True),
                },
                rule_name=vname,
                legacy_verifier=vname,
            )

    ancestry = task_subtree_ancestry(cur, task)
    if not ancestry:
        return None

    cur.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'dokim_subtree_rules' AND column_name = 'tree_id'"
    )
    has_tree_col = cur.fetchone() is not None
    if has_tree_col:
        from . import taxonomy

        active_tree_id = taxonomy.active_tree_identity()[0]
        cur.execute(
            "SELECT id, subtree_slug, name, priority, rule "
            "FROM public.dokim_subtree_rules "
            "WHERE owner_id = %s AND enabled = TRUE AND tree_id = %s AND subtree_slug = ANY(%s) "
            "ORDER BY priority ASC, id ASC",
            (int(owner_id), active_tree_id, ancestry),
        )
    else:
        cur.execute(
            "SELECT id, subtree_slug, name, priority, rule "
            "FROM public.dokim_subtree_rules "
            "WHERE owner_id = %s AND enabled = TRUE AND subtree_slug = ANY(%s) "
            "ORDER BY priority ASC, id ASC",
            (int(owner_id), ancestry),
        )
    rows = cur.fetchall()
    if not rows:
        if spec is not None and spec.get("verifier") == "manual":
            return None
        from . import dokim_groups  # imports this module

        return dokim_groups.resolve(cur, ancestry, owner_id)

    specificity = {slug: idx for idx, slug in enumerate(ancestry)}
    best = min(rows, key=lambda r: (specificity.get(r["subtree_slug"], 999), int(r["priority"]), int(r["id"])))
    normalized = validate_verification_rule(best["rule"])
    return ResolvedRule(
        source="subtree",
        rule=normalized,
        rule_name=str(best["name"]),
        subtree_slug=str(best["subtree_slug"]),
        subtree_rule_id=int(best["id"]),
    )


def _lookup_field(metrics: Mapping[str, Any], dotted_field: str) -> Tuple[bool, Any]:
    """Lookup a plain or dotted field path inside a signal's normalized metrics.

    ``sport_key`` is derived: ``sport`` in snake_case, because providers spell one sport several ways.
    """
    if dotted_field == "sport_key":
        sport = metrics.get("sport")
        if not isinstance(sport, str) or not sport.strip():
            return False, None
        return True, _slugify(sport).replace("-", "_")
    current: Any = metrics
    for part in dotted_field.split("."):
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        else:
            if dotted_field == "zone3_plus_minutes":
                z3p = compute_zone3_plus_minutes(metrics)
                if z3p is not None:
                    return True, z3p
            return False, None
    if dotted_field == "zone3_plus_minutes" and current is None:
        z3p = compute_zone3_plus_minutes(metrics)
        if z3p is not None:
            return True, z3p
    return True, current


def evaluate_predicate(metrics: Mapping[str, Any], predicate: Mapping[str, Any]) -> Tuple[bool, str]:
    """Evaluate one deterministic predicate against a signal's metrics."""
    field_name = predicate["field"]
    op = predicate["op"]
    expected = predicate.get("value")
    present, actual = _lookup_field(metrics, field_name)

    if op == "exists":
        want = bool(expected) if expected is not None else True
        ok = (present and actual is not None) == want
        return ok, f"{field_name} {'exists' if ok == want else 'missing'}"

    if not present or actual is None:
        return False, f"{field_name}=None ({op} {expected})"

    if op in (">=", "<=", ">", "<"):
        a_num = _as_float(actual)
        e_num = _as_float(expected)
        if a_num is None or e_num is None:
            return False, f"{field_name}={actual!r} not numeric"
        if op == ">=":
            ok = a_num >= e_num
        elif op == "<=":
            ok = a_num <= e_num
        elif op == ">":
            ok = a_num > e_num
        else:
            ok = a_num < e_num
        return ok, f"{field_name}={a_num:g} {op} {e_num:g}"

    if op == "==":
        a_num, e_num = _as_float(actual), _as_float(expected)
        ok = (a_num == e_num) if (a_num is not None and e_num is not None) else (actual == expected)
        return ok, f"{field_name}={actual!r} == {expected!r}"

    if op == "!=":
        a_num, e_num = _as_float(actual), _as_float(expected)
        ok = (a_num != e_num) if (a_num is not None and e_num is not None) else (actual != expected)
        return ok, f"{field_name}={actual!r} != {expected!r}"

    if op == "in":
        ok = isinstance(expected, (list, tuple, set)) and actual in expected
        return ok, f"{field_name}={actual!r} in {expected!r}"

    raise ValueError(f"Unsupported predicate operator: {op!r}")


def _compute_quality(clause: Mapping[str, Any], metrics: Mapping[str, Any]) -> int:
    qspec = clause.get("quality_from")
    if qspec is None:
        return 3
    if isinstance(qspec, int):
        return max(1, min(5, qspec))
    field_name = qspec["field"]
    default_q = int(qspec.get("default", 3))
    present, raw_val = _lookup_field(metrics, field_name)
    val = _as_float(raw_val) if present else None
    if val is None:
        return max(1, min(5, default_q))
    bands = sorted(qspec.get("bands") or [], key=lambda pair: float(pair[0]), reverse=True)
    for threshold, quality in bands:
        if val >= float(threshold):
            return max(1, min(5, int(quality)))
    return max(1, min(5, default_q))


def _clause_accepts_provider(clause: Mapping[str, Any], provider_id: str) -> bool:
    prov = clause.get("provider")
    if prov is None or prov == "*":
        return True
    if isinstance(prov, str):
        return provider_id == prov
    if isinstance(prov, list):
        return "*" in prov or provider_id in prov
    return False


@dataclass
class EvaluationResult:
    """Outcome of evaluating a declarative Dokim rule against candidate signals."""

    matched: bool
    quality: int
    rationale: str
    matched_signals: List[SignalRecord] = field(default_factory=list)
    evidence: Optional[Dict[str, Any]] = None
    matched_clauses: List[int] = field(default_factory=list)
    provider_id: Optional[str] = None
    health_state: str = "healthy"
    degraded_providers: List[Dict[str, Any]] = field(default_factory=list)
    used_fallback: bool = False
    fallback_provider: Optional[str] = None


def evaluate_rule(
    rule: Mapping[str, Any],
    signals: Sequence[SignalRecord],
    *,
    precedence: Any = None,
) -> EvaluationResult:
    """Deterministically evaluate a validated automated rule over candidate ``SignalRecord``s."""
    from .dokim_signals import apply_provider_precedence

    normalized = validate_verification_rule(rule)
    match_mode = normalized["match"]
    clauses = normalized["clauses"]

    effective_signals: Sequence[SignalRecord] = signals
    if precedence is not None:
        effective_signals, _ = apply_provider_precedence(signals, precedence)

    clause_hits: List[Tuple[int, int, SignalRecord, str]] = []  # (clause_idx, quality, signal, detail)
    misses: List[str] = []

    for idx, clause in enumerate(clauses):
        sig_type = clause["signal"]
        preds = clause.get("predicates") or []
        best_for_clause: Optional[Tuple[int, int, float, SignalRecord, str]] = None

        prec_for_type = None
        if precedence is not None:
            if isinstance(precedence, Mapping):
                prec_for_type = precedence.get(sig_type) or precedence.get("*")
            else:
                prec_for_type = precedence

        candidates = [
            s for s in effective_signals
            if s.signal_type == sig_type and _clause_accepts_provider(clause, s.provider_id)
        ]
        for sig in candidates:
            pred_details: List[str] = []
            all_ok = True
            primary_score = 0.0
            for pred in preds:
                ok, desc = evaluate_predicate(sig.metrics, pred)
                if not ok:
                    all_ok = False
                    break
                pred_details.append(desc)
                present, raw_val = _lookup_field(sig.metrics, pred["field"])
                num = _as_float(raw_val) if present else None
                if num is not None:
                    primary_score += num
            if not all_ok:
                continue
            q = _compute_quality(clause, sig.metrics)
            label = f"{sig.provider_id} {sig.signal_type}"
            detail = f"{label} matched ({', '.join(pred_details)})" if pred_details else f"{label} matched"
            prov_rank = prec_for_type.rank_of(sig.provider_id) if prec_for_type is not None else 0
            sort_key = (-prov_rank, q, primary_score, sig.observed_at.timestamp())
            if best_for_clause is None or sort_key > (
                best_for_clause[0],
                best_for_clause[1],
                best_for_clause[2],
                best_for_clause[3].observed_at.timestamp(),
            ):
                best_for_clause = (-prov_rank, q, primary_score, sig, detail)

        if best_for_clause is not None:
            clause_hits.append((idx, best_for_clause[1], best_for_clause[3], best_for_clause[4]))
        else:
            prov_label = clause.get("provider") or "*"
            misses.append(f"no qualifying {prov_label}/{sig_type} signal")

    if match_mode == "any":
        if not clause_hits:
            return EvaluationResult(
                matched=False,
                quality=3,
                rationale="; ".join(misses) or "no matching signal in window",
            )
        # Prefer higher quality, breaking ties by earlier clause order (e.g. explicit workout over daily_hr).
        best_hit = max(clause_hits, key=lambda item: (item[1], -item[0]))
        idx, quality, sig, detail = best_hit
        return EvaluationResult(
            matched=True,
            quality=quality,
            rationale=detail,
            matched_signals=[sig],
            evidence=sig.to_evidence_dict(),
            matched_clauses=[idx],
            provider_id=sig.provider_id,
        )

    # match_mode == "all": every clause must match
    if len(clause_hits) < len(clauses):
        return EvaluationResult(
            matched=False,
            quality=3,
            rationale="; ".join(misses) or "not all clauses matched",
        )

    matched_signals = [item[2] for item in clause_hits]
    matched_clauses = [item[0] for item in clause_hits]
    quality = max(item[1] for item in clause_hits)
    rationale = "; ".join(item[3] for item in clause_hits)
    primary = matched_signals[0]
    return EvaluationResult(
        matched=True,
        quality=quality,
        rationale=rationale,
        matched_signals=matched_signals,
        evidence=primary.to_evidence_dict(),
        matched_clauses=matched_clauses,
        provider_id=primary.provider_id,
    )
