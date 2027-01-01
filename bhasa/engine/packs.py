"""Declarative YAML language pack loader, validator, and idempotent DB sync."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

import yaml

from . import morphology, strokes

PACKS_DIR = Path(__file__).resolve().parents[1] / "packs"
VALID_KINDS = ("script", "radical", "vocab", "morphology", "cloze", "passage", "audio")
_PACK_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,39}$")


class PackValidationError(ValueError):
    """Raised when a language pack fails declarative validation."""

    def __init__(self, errors: List[str], pack_path: Optional[Path] = None):
        self.errors = list(errors)
        self.pack_path = pack_path
        prefix = f"{pack_path}: " if pack_path else ""
        super().__init__(prefix + "; ".join(self.errors))


def compute_content_hash(data: Mapping[str, Any]) -> str:
    """Compute a stable SHA-256 content hash for a pack mapping (excluding any existing hash)."""
    payload = {k: v for k, v in data.items() if k != "content_hash"}
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _non_empty_str_list(val: Any) -> bool:
    return isinstance(val, list) and bool(val) and all(isinstance(x, str) and x.strip() for x in val)


def validate_pack(data: Mapping[str, Any], *, base_dir: Optional[Path] = None) -> List[str]:
    """Validate a parsed language pack dict and return all error strings."""
    errors: List[str] = []
    if not isinstance(data, Mapping):
        return ["pack root must be a mapping"]

    pack_id = data.get("pack_id")
    if not isinstance(pack_id, str) or not _PACK_ID_RE.match(pack_id):
        errors.append("pack_id must match ^[a-z][a-z0-9_-]{0,39}$")

    for req_str in ("locale", "version", "title"):
        val = data.get(req_str)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"{req_str} must be a non-empty string")

    levels = data.get("levels")
    if not _non_empty_str_list(levels):
        errors.append("levels must be a non-empty list of strings")
        levels = []
    level_set = set(levels)

    scripts = data.get("scripts")
    if not _non_empty_str_list(scripts):
        errors.append("scripts must be a non-empty list of strings")

    language = data.get("language")
    if language is not None:
        if not isinstance(language, Mapping) or not isinstance(language.get("name"), str) or not language["name"].strip():
            errors.append("language must be a mapping with a non-empty name")
        else:
            for opt_key in ("native_name", "tagline"):
                if opt_key in language and language[opt_key] is not None:
                    if not isinstance(language[opt_key], str) or not language[opt_key].strip():
                        errors.append(f"language.{opt_key} must be a non-empty string when present")

    attribution = data.get("attribution")
    if attribution is not None:
        if not isinstance(attribution, Mapping) or not isinstance(attribution.get("license"), str) or not attribution["license"].strip():
            errors.append("attribution must be a mapping with a non-empty license")

    morph_rules = data.get("morphology_rules") or {}
    morph_valid = False
    if morph_rules:
        morph_errors = morphology.validate_paradigms(morph_rules)
        errors.extend(morph_errors)
        morph_valid = not morph_errors
    elif data.get("morphology_rules") is not None and not isinstance(data.get("morphology_rules"), Mapping):
        errors.append("morphology_rules must be a mapping")

    items = data.get("items")
    if not isinstance(items, list) or not items:
        errors.append("items must be a non-empty list")
        return errors

    seen_ids: set[str] = set()
    for idx, item in enumerate(items):
        pfx = f"items[{idx}]"
        if not isinstance(item, Mapping):
            errors.append(f"{pfx}: must be a mapping")
            continue
        item_id = item.get("item_id")
        if not isinstance(item_id, str) or not item_id.strip():
            errors.append(f"{pfx}.item_id: must be a non-empty string")
            item_id = f"<idx:{idx}>"
        elif item_id in seen_ids:
            errors.append(f"{pfx}.item_id: duplicate item_id {item_id!r}")
        else:
            seen_ids.add(item_id)
        pfx = f"items[{item_id}]"

        kind = item.get("kind")
        if kind not in VALID_KINDS:
            errors.append(f"{pfx}.kind: invalid kind {kind!r}")
            continue

        level = item.get("level")
        if not isinstance(level, str) or (level_set and level not in level_set):
            errors.append(f"{pfx}.level: {level!r} not in pack levels {sorted(level_set)}")

        payload = item.get("payload")
        if not isinstance(payload, Mapping):
            errors.append(f"{pfx}.payload: must be a mapping")
            continue

        if kind == "script":
            for k in ("glyph", "reading"):
                if not isinstance(payload.get(k), str) or not payload[k].strip():
                    errors.append(f"{pfx}.payload.{k}: must be a non-empty string")
            if not _non_empty_str_list(payload.get("accepted")):
                errors.append(f"{pfx}.payload.accepted: must be a non-empty list of strings")
            stroke_list = payload.get("strokes")
            if not isinstance(stroke_list, list) or not stroke_list:
                errors.append(f"{pfx}.payload.strokes: must be a non-empty list of stroke paths")
            else:
                for s_idx, s in enumerate(stroke_list):
                    try:
                        strokes.parse_stroke(s)
                    except ValueError as exc:
                        errors.append(f"{pfx}.payload.strokes[{s_idx}]: {exc}")

        elif kind == "radical":
            for k in ("glyph", "meaning"):
                if not isinstance(payload.get(k), str) or not payload[k].strip():
                    errors.append(f"{pfx}.payload.{k}: must be a non-empty string")
            if not _non_empty_str_list(payload.get("accepted")):
                errors.append(f"{pfx}.payload.accepted: must be a non-empty list of strings")
            if "strokes" in payload and payload["strokes"] is not None:
                if not isinstance(payload["strokes"], list):
                    errors.append(f"{pfx}.payload.strokes: must be a list")
                else:
                    for s_idx, s in enumerate(payload["strokes"]):
                        try:
                            strokes.parse_stroke(s)
                        except ValueError as exc:
                            errors.append(f"{pfx}.payload.strokes[{s_idx}]: {exc}")

        elif kind == "vocab":
            for k in ("written", "reading", "meaning"):
                if not isinstance(payload.get(k), str) or not payload[k].strip():
                    errors.append(f"{pfx}.payload.{k}: must be a non-empty string")
            if not _non_empty_str_list(payload.get("accepted")):
                errors.append(f"{pfx}.payload.accepted: must be a non-empty list of strings")

        elif kind == "morphology":
            for k in ("lemma", "reading", "meaning", "paradigm"):
                if not isinstance(payload.get(k), str) or not payload[k].strip():
                    errors.append(f"{pfx}.payload.{k}: must be a non-empty string")
            paradigm_name = payload.get("paradigm")
            if isinstance(paradigm_name, str) and paradigm_name.strip():
                if paradigm_name not in morph_rules:
                    errors.append(f"{pfx}.payload.paradigm: unknown paradigm {paradigm_name!r}")
                elif morph_valid and isinstance(payload.get("lemma"), str) and isinstance(payload.get("reading"), str):
                    p_spec = morph_rules[paradigm_name]
                    req_forms = payload.get("forms") or list((p_spec.get("forms") or {}).keys())
                    if not isinstance(req_forms, list) or not req_forms:
                        errors.append(f"{pfx}.payload.forms: must be a non-empty list")
                    else:
                        for form_id in req_forms:
                            try:
                                morphology.inflect(
                                    payload["lemma"],
                                    payload["reading"],
                                    paradigm_name,
                                    p_spec,
                                    str(form_id),
                                )
                            except ValueError as exc:
                                errors.append(f"{pfx}.payload.forms[{form_id}]: {exc}")

        elif kind == "cloze":
            prompt = payload.get("prompt")
            if not isinstance(prompt, str) or "___" not in prompt:
                errors.append(f"{pfx}.payload.prompt: must be a string containing '___'")
            if not _non_empty_str_list(payload.get("accepted")):
                errors.append(f"{pfx}.payload.accepted: must be a non-empty list of strings")
            if not isinstance(payload.get("translation"), str) or not payload["translation"].strip():
                errors.append(f"{pfx}.payload.translation: must be a non-empty string")

        elif kind == "passage":
            if not isinstance(payload.get("title"), str) or not payload["title"].strip():
                errors.append(f"{pfx}.payload.title: must be a non-empty string")
            if not isinstance(payload.get("translation"), str) or not payload["translation"].strip():
                errors.append(f"{pfx}.payload.translation: must be a non-empty string")
            tokens = payload.get("tokens")
            if not isinstance(tokens, list) or not tokens:
                errors.append(f"{pfx}.payload.tokens: must be a non-empty list")
            else:
                for t_idx, tok in enumerate(tokens):
                    if (
                        not isinstance(tok, Mapping)
                        or not isinstance(tok.get("surface"), str)
                        or not tok["surface"].strip()
                        or not isinstance(tok.get("gloss"), str)
                    ):
                        errors.append(f"{pfx}.payload.tokens[{t_idx}]: requires non-empty surface and string gloss")
            questions = payload.get("questions")
            if not isinstance(questions, list):
                errors.append(f"{pfx}.payload.questions: must be a list")
            else:
                for q_idx, q in enumerate(questions):
                    if (
                        not isinstance(q, Mapping)
                        or not isinstance(q.get("prompt"), str)
                        or not q["prompt"].strip()
                        or not _non_empty_str_list(q.get("accepted"))
                    ):
                        errors.append(f"{pfx}.payload.questions[{q_idx}]: requires prompt and non-empty accepted list")

        elif kind == "audio":
            for k in ("text", "reading", "translation"):
                if not isinstance(payload.get(k), str) or not payload[k].strip():
                    errors.append(f"{pfx}.payload.{k}: must be a non-empty string")
            if not _non_empty_str_list(payload.get("accepted")):
                errors.append(f"{pfx}.payload.accepted: must be a non-empty list of strings")
            if "pitch_contour" in payload and payload["pitch_contour"] is not None:
                pc = payload["pitch_contour"]
                if not isinstance(pc, list) or not all(
                    isinstance(v, (int, float)) and not isinstance(v, bool) and 0.0 <= float(v) <= 1.0
                    for v in pc
                ):
                    errors.append(f"{pfx}.payload.pitch_contour: must be numbers in [0.0, 1.0]")
            if "audio_file" in payload and payload["audio_file"] is not None:
                audio_file = payload["audio_file"]
                if not isinstance(audio_file, str) or not audio_file.strip() or Path(audio_file).is_absolute() or ".." in Path(audio_file).parts:
                    errors.append(f"{pfx}.payload.audio_file: must be a safe relative path")
                elif base_dir is not None:
                    resolved_base = base_dir.resolve()
                    resolved_audio = (resolved_base / audio_file).resolve()
                    if not resolved_audio.is_relative_to(resolved_base) or not resolved_audio.is_file():
                        errors.append(f"{pfx}.payload.audio_file: missing asset {audio_file!r}")
                for attr_key in ("license", "attribution"):
                    if not isinstance(payload.get(attr_key), str) or not payload[attr_key].strip():
                        errors.append(f"{pfx}.payload.{attr_key}: required when audio_file is set")
                if "duration_ms" in payload and payload["duration_ms"] is not None:
                    dur = payload["duration_ms"]
                    if not isinstance(dur, int) or isinstance(dur, bool) or dur <= 0:
                        errors.append(f"{pfx}.payload.duration_ms: must be a positive integer")

    # Cross-reference validation across items and lessons.
    for item in items:
        if not isinstance(item, Mapping):
            continue
        item_id = item.get("item_id")
        payload = item.get("payload")
        if not isinstance(item_id, str) or not isinstance(payload, Mapping):
            continue
        pfx = f"items[{item_id}]"
        for cid in payload.get("confusables") or []:
            if cid not in seen_ids:
                errors.append(f"{pfx}.payload.confusables: unknown item_id {cid!r}")
        for d_idx, dist in enumerate(payload.get("distractors") or []):
            if isinstance(dist, Mapping) and dist.get("confused_with"):
                cid = dist["confused_with"]
                if cid not in seen_ids:
                    errors.append(f"{pfx}.payload.distractors[{d_idx}].confused_with: unknown item_id {cid!r}")
        if item.get("kind") == "passage":
            for t_idx, tok in enumerate(payload.get("tokens") or []):
                if isinstance(tok, Mapping) and tok.get("item_id"):
                    tid = tok["item_id"]
                    if tid not in seen_ids:
                        errors.append(f"{pfx}.payload.tokens[{t_idx}].item_id: unknown item_id {tid!r}")

    lessons = data.get("lessons")
    if lessons is not None:
        if not isinstance(lessons, list) or not lessons:
            errors.append("lessons must be a non-empty list when present")
        else:
            seen_lessons: set[str] = set()
            for l_idx, lesson in enumerate(lessons):
                lpfx = f"lessons[{l_idx}]"
                if not isinstance(lesson, Mapping):
                    errors.append(f"{lpfx}: must be a mapping")
                    continue
                lid = lesson.get("lesson_id")
                if not isinstance(lid, str) or not lid.strip():
                    errors.append(f"{lpfx}.lesson_id: must be a non-empty string")
                elif lid in seen_lessons:
                    errors.append(f"{lpfx}.lesson_id: duplicate lesson_id {lid!r}")
                else:
                    seen_lessons.add(lid)
                if not isinstance(lesson.get("title"), str) or not lesson["title"].strip():
                    errors.append(f"{lpfx}.title: must be a non-empty string")
                if lesson.get("kind") not in ("lesson", "review"):
                    errors.append(f"{lpfx}.kind: must be 'lesson' or 'review'")
                if level_set and lesson.get("level") not in level_set:
                    errors.append(f"{lpfx}.level: {lesson.get('level')!r} not in pack levels {sorted(level_set)}")
                l_items = lesson.get("item_ids")
                if not _non_empty_str_list(l_items):
                    errors.append(f"{lpfx}.item_ids: must be a non-empty list of item_ids")
                else:
                    for iid in l_items:
                        if iid not in seen_ids:
                            errors.append(f"{lpfx}.item_ids: unknown item_id {iid!r}")

    roadmap = data.get("roadmap")
    if roadmap is not None:
        if not isinstance(roadmap, list) or not roadmap:
            errors.append("roadmap must be a non-empty list of stages when present")
        else:
            seen_stages: set[str] = set()
            seen_units: set[str] = set()
            for s_idx, stage in enumerate(roadmap):
                spfx = f"roadmap[{s_idx}]"
                if not isinstance(stage, Mapping):
                    errors.append(f"{spfx}: must be a mapping")
                    continue
                sid = stage.get("stage_id")
                if not isinstance(sid, str) or not sid.strip():
                    errors.append(f"{spfx}.stage_id: must be a non-empty string")
                elif sid in seen_stages:
                    errors.append(f"{spfx}.stage_id: duplicate stage_id {sid!r}")
                else:
                    seen_stages.add(sid)
                if not isinstance(stage.get("title"), str) or not stage["title"].strip():
                    errors.append(f"{spfx}.title: must be a non-empty string")
                if level_set and stage.get("level") not in level_set:
                    errors.append(f"{spfx}.level: {stage.get('level')!r} not in pack levels {sorted(level_set)}")
                units = stage.get("units")
                if not isinstance(units, list) or not units:
                    errors.append(f"{spfx}.units: must be a non-empty list")
                    continue
                for u_idx, unit in enumerate(units):
                    upfx = f"{spfx}.units[{u_idx}]"
                    if not isinstance(unit, Mapping):
                        errors.append(f"{upfx}: must be a mapping")
                        continue
                    uid = unit.get("unit_id")
                    if not isinstance(uid, str) or not uid.strip():
                        errors.append(f"{upfx}.unit_id: must be a non-empty string")
                    elif uid in seen_units:
                        errors.append(f"{upfx}.unit_id: duplicate unit_id {uid!r}")
                    else:
                        seen_units.add(uid)
                    if not isinstance(unit.get("title"), str) or not unit["title"].strip():
                        errors.append(f"{upfx}.title: must be a non-empty string")
                    u_items = unit.get("item_ids")
                    if not _non_empty_str_list(u_items):
                        errors.append(f"{upfx}.item_ids: must be a non-empty list of item_ids")
                    else:
                        for iid in u_items:
                            if iid not in seen_ids:
                                errors.append(f"{upfx}.item_ids: unknown item_id {iid!r}")

    return errors


def load_pack(path: Path) -> Dict[str, Any]:
    """Load and validate a YAML pack file, attaching its deterministic ``content_hash``."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    errors = validate_pack(raw, base_dir=path.parent)
    if errors:
        raise PackValidationError(errors, pack_path=path)
    pack = dict(raw)
    pack["content_hash"] = compute_content_hash(pack)
    return pack


def discover_packs(packs_dir: Path = PACKS_DIR) -> List[Path]:
    """Return sorted ``*/pack.yaml`` paths under ``packs_dir``."""
    if not packs_dir.exists():
        return []
    return sorted(packs_dir.glob("*/pack.yaml"))


def load_all_packs(packs_dir: Path = PACKS_DIR) -> List[Dict[str, Any]]:
    """Discover, load, and validate every pack under ``packs_dir``."""
    return [load_pack(p) for p in discover_packs(packs_dir)]


def write_offline_forms(packs_dir: Path = PACKS_DIR, *, pack_id: Optional[str] = None) -> List[Path]:
    """Write ``forms.json`` beside each pack with grammar items; the app bundles it for offline use."""
    written: List[Path] = []
    for path in discover_packs(packs_dir):
        pack = load_pack(path)
        if pack_id is not None and pack["pack_id"] != pack_id:
            continue
        forms = morphology.offline_forms(pack)
        if forms:
            target = path.with_name("forms.json")
            target.write_text(json.dumps(forms, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            written.append(target)
    return written


def sync_pack_to_db(conn, pack: Mapping[str, Any]) -> Dict[str, Any]:
    """Idempotently upsert a validated pack and its items into ``bhasa.packs`` / ``bhasa.items``."""
    errors = validate_pack(pack)
    if errors:
        raise PackValidationError(errors)

    content_hash = str(pack.get("content_hash") or compute_content_hash(pack))
    manifest = {
        "levels": list(pack["levels"]),
        "scripts": list(pack["scripts"]),
        "description": str(pack.get("description", "")),
        "language": dict(pack.get("language") or {}),
        "roadmap": list(pack.get("roadmap") or []),
        "attribution": dict(pack.get("attribution") or {}),
        "lessons": list(pack.get("lessons") or []),
        "morphology_rules": dict(pack.get("morphology_rules") or {}),
    }

    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into bhasa.packs (pack_id, locale, version, content_hash, title, manifest, updated_at)
                values (%s, %s, %s, %s, %s, %s::jsonb, now())
                on conflict (pack_id) do update set
                    locale = excluded.locale,
                    version = excluded.version,
                    content_hash = excluded.content_hash,
                    title = excluded.title,
                    manifest = excluded.manifest,
                    updated_at = now()
                """,
                (
                    pack["pack_id"],
                    pack["locale"],
                    pack["version"],
                    content_hash,
                    pack["title"],
                    json.dumps(manifest, ensure_ascii=False),
                ),
            )
            for item in pack["items"]:
                cur.execute(
                    """
                    insert into bhasa.items (pack_id, item_id, kind, level, soul_tree_node, payload, updated_at)
                    values (%s, %s, %s, %s, %s, %s::jsonb, now())
                    on conflict (pack_id, item_id) do update set
                        kind = excluded.kind,
                        level = excluded.level,
                        soul_tree_node = excluded.soul_tree_node,
                        payload = excluded.payload,
                        updated_at = now()
                    """,
                    (
                        pack["pack_id"],
                        item["item_id"],
                        item["kind"],
                        item["level"],
                        item.get("soul_tree_node"),
                        json.dumps(item["payload"], ensure_ascii=False),
                    ),
                )

    return {
        "pack_id": pack["pack_id"],
        "locale": pack["locale"],
        "version": pack["version"],
        "content_hash": content_hash,
        "item_count": len(pack["items"]),
    }


def sync_packs_dir(
    conn,
    packs_dir: Path = PACKS_DIR,
    *,
    pack_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Load, validate, and sync all packs (or one ``pack_id``) from ``packs_dir`` into Postgres."""
    loaded = load_all_packs(packs_dir)
    if pack_id is not None:
        loaded = [p for p in loaded if p["pack_id"] == pack_id]
        if not loaded:
            raise PackValidationError([f"pack {pack_id!r} not found under {packs_dir}"])
    return [sync_pack_to_db(conn, p) for p in loaded]
