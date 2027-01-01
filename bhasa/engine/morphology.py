"""Declarative morphology inflection generator and answer grader."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence

_SPACE_RE = re.compile(r"\s+")
_EDGE_PUNCT = ".。?？!！,、"


@dataclass(frozen=True)
class InflectedForm:
    lemma: str
    reading: str
    paradigm: str
    form_id: str
    label: str
    surface: str
    inflected_reading: str
    hint: str = ""


@dataclass(frozen=True)
class MorphologyDrill:
    drill_id: str
    item_id: str
    pack_id: str
    level: str
    soul_tree_node: Optional[str]
    lemma: str
    reading: str
    meaning: str
    paradigm: str
    form_id: str
    label: str
    prompt: str
    expected_surface: str
    expected_reading: str
    accepted: List[str] = field(default_factory=list)
    hint: str = ""


@dataclass(frozen=True)
class GradeResult:
    correct: bool
    normalized_response: str
    matched: Optional[str] = None
    error_tags: List[str] = field(default_factory=list)
    confused_with: Optional[str] = None


def normalize_answer(text: str) -> str:
    """NFKC normalize, collapse whitespace, strip edge punctuation, casefold ASCII letters."""
    norm = unicodedata.normalize("NFKC", text).strip()
    norm = _SPACE_RE.sub(" ", norm)
    norm = norm.strip(_EDGE_PUNCT).strip()
    # Casefold ASCII letters while preserving Japanese/Devanagari/other scripts intact.
    return "".join(ch.lower() if "A" <= ch <= "Z" else ch for ch in norm)


def validate_paradigms(paradigms: Mapping[str, Any]) -> List[str]:
    """Validate declarative ``morphology_rules`` mapping and return error strings."""
    errors: List[str] = []
    if not isinstance(paradigms, Mapping):
        return ["morphology_rules must be a mapping"]

    for paradigm_name, spec in paradigms.items():
        if not isinstance(spec, Mapping):
            errors.append(f"morphology_rules.{paradigm_name}: must be a mapping")
            continue
        if not isinstance(spec.get("description"), str) or not spec["description"].strip():
            errors.append(f"morphology_rules.{paradigm_name}.description: must be a non-empty string")
        forms = spec.get("forms")
        if not isinstance(forms, Mapping) or not forms:
            errors.append(f"morphology_rules.{paradigm_name}.forms: must be a non-empty mapping")
            continue
        for form_id, form_spec in forms.items():
            prefix = f"morphology_rules.{paradigm_name}.forms.{form_id}"
            if not isinstance(form_spec, Mapping):
                errors.append(f"{prefix}: must be a mapping")
                continue
            if not isinstance(form_spec.get("label"), str) or not form_spec["label"].strip():
                errors.append(f"{prefix}.label: must be a non-empty string")
            ops = form_spec.get("operations")
            if not isinstance(ops, list) or not ops:
                errors.append(f"{prefix}.operations: must be a non-empty list")
                continue
            for idx, op in enumerate(ops):
                op_prefix = f"{prefix}.operations[{idx}]"
                if not isinstance(op, Mapping):
                    errors.append(f"{op_prefix}: must be a mapping")
                    continue
                if "irregular" in op:
                    irr = op["irregular"]
                    if not isinstance(irr, Mapping):
                        errors.append(f"{op_prefix}.irregular: must be a mapping")
                    else:
                        for lemma, override in irr.items():
                            if not isinstance(override, Mapping) or "surface" not in override:
                                errors.append(f"{op_prefix}.irregular.{lemma}: must map to {{surface, reading?}}")
                if not isinstance(op.get("strip_suffix"), str):
                    errors.append(f"{op_prefix}.strip_suffix: must be a string")
                if not isinstance(op.get("append"), str):
                    errors.append(f"{op_prefix}.append: must be a string")
                if "match_suffix" in op and not isinstance(op["match_suffix"], str):
                    errors.append(f"{op_prefix}.match_suffix: must be a string")
    return errors


def _apply_suffix(text: str, strip_suffix: str, append: str) -> str:
    if strip_suffix:
        if not text.endswith(strip_suffix):
            raise ValueError(f"cannot strip suffix {strip_suffix!r} from {text!r}")
        base = text[: -len(strip_suffix)]
    else:
        base = text
    return base + append


def inflect(
    lemma: str,
    reading: str,
    paradigm_name: str,
    paradigm_spec: Mapping[str, Any],
    form_id: str,
) -> InflectedForm:
    """Apply a declarative paradigm rule to produce an inflected form."""
    forms = paradigm_spec.get("forms") or {}
    if form_id not in forms:
        raise ValueError(f"unknown form {form_id!r} in paradigm {paradigm_name!r}")
    form_spec = forms[form_id]
    label = str(form_spec.get("label", form_id))
    ops = form_spec.get("operations") or []

    # Check irregular overrides first across all operations.
    for op in ops:
        irregular = op.get("irregular") or {}
        if lemma in irregular:
            override = irregular[lemma]
            surface = str(override["surface"])
            inf_reading = str(override.get("reading", surface))
            hint = str(override.get("hint", op.get("hint", "")))
            return InflectedForm(
                lemma=lemma,
                reading=reading,
                paradigm=paradigm_name,
                form_id=form_id,
                label=label,
                surface=surface,
                inflected_reading=inf_reading,
                hint=hint,
            )

    for op in ops:
        match_suffix = op.get("match_suffix", "")
        if match_suffix and not lemma.endswith(match_suffix):
            continue
        strip_suffix = str(op.get("strip_suffix", ""))
        append = str(op.get("append", ""))
        r_strip = str(op.get("reading_strip_suffix", strip_suffix))
        r_append = str(op.get("reading_append", append))
        surface = _apply_suffix(lemma, strip_suffix, append)
        inf_reading = _apply_suffix(reading, r_strip, r_append)
        return InflectedForm(
            lemma=lemma,
            reading=reading,
            paradigm=paradigm_name,
            form_id=form_id,
            label=label,
            surface=surface,
            inflected_reading=inf_reading,
            hint=str(op.get("hint", "")),
        )

    raise ValueError(f"no operation in {paradigm_name}.{form_id} matched lemma {lemma!r}")


def generate_drills(
    pack: Mapping[str, Any],
    *,
    level: Optional[str] = None,
    limit: Optional[int] = None,
) -> List[MorphologyDrill]:
    """Generate deterministic morphology drills from a loaded language pack."""
    pack_id = str(pack.get("pack_id", ""))
    rules = pack.get("morphology_rules") or {}
    drills: List[MorphologyDrill] = []

    for item in pack.get("items") or []:
        if item.get("kind") != "morphology":
            continue
        item_level = str(item.get("level", "beginner"))
        if level is not None and item_level != level:
            continue
        payload = item.get("payload") or {}
        paradigm_name = str(payload["paradigm"])
        paradigm_spec = rules[paradigm_name]
        lemma = str(payload["lemma"])
        reading = str(payload["reading"])
        meaning = str(payload.get("meaning", ""))
        requested_forms = payload.get("forms") or list((paradigm_spec.get("forms") or {}).keys())

        for form_id in requested_forms:
            inf = inflect(lemma, reading, paradigm_name, paradigm_spec, str(form_id))
            accepted: List[str] = [inf.surface]
            if inf.inflected_reading and inf.inflected_reading not in accepted:
                accepted.append(inf.inflected_reading)
            drills.append(
                MorphologyDrill(
                    drill_id=f"{item['item_id']}:{form_id}",
                    item_id=str(item["item_id"]),
                    pack_id=pack_id,
                    level=item_level,
                    soul_tree_node=item.get("soul_tree_node"),
                    lemma=lemma,
                    reading=reading,
                    meaning=meaning,
                    paradigm=paradigm_name,
                    form_id=str(form_id),
                    label=inf.label,
                    prompt=f"{lemma} ({meaning}) -> {inf.label}",
                    expected_surface=inf.surface,
                    expected_reading=inf.inflected_reading,
                    accepted=accepted,
                    hint=inf.hint,
                )
            )
            if limit is not None and len(drills) >= limit:
                return drills
    return drills


def offline_forms(pack: Mapping[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """Each grammar item's forms with prompt and answers, for the app's offline lessons."""
    out: Dict[str, List[Dict[str, Any]]] = {}
    for drill in generate_drills(pack):
        out.setdefault(drill.item_id, []).append(
            {"form_id": drill.form_id, "prompt": drill.prompt, "accepted": drill.accepted}
        )
    return out


def grade_answer(
    accepted: Sequence[str],
    response: str,
    *,
    distractors: Sequence[Mapping[str, Any]] = (),
    default_error_tag: Optional[str] = None,
) -> GradeResult:
    """Grade a learner response deterministically with distractor confusion diagnostics."""
    norm_resp = normalize_answer(response)
    for candidate in accepted:
        if norm_resp == normalize_answer(candidate):
            return GradeResult(correct=True, normalized_response=norm_resp, matched=candidate)

    for dist in distractors:
        dist_text = str(dist.get("text", ""))
        if dist_text and norm_resp == normalize_answer(dist_text):
            tags: List[str] = []
            if dist.get("error_tag"):
                tags.append(str(dist["error_tag"]))
            elif default_error_tag:
                tags.append(default_error_tag)
            confused = str(dist["confused_with"]) if dist.get("confused_with") else None
            return GradeResult(
                correct=False,
                normalized_response=norm_resp,
                error_tags=tags,
                confused_with=confused,
            )

    tags = [default_error_tag] if default_error_tag else []
    return GradeResult(correct=False, normalized_response=norm_resp, error_tags=tags)
