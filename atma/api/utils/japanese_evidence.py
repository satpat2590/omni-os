"""Japanese Dokim evidence adapters (OMNI-204).

Maps Spotify/Raga immersion and study-app signals onto mental/languages/japanese/*.
Participation never awards mastery when the node requires an assessment. Book-credit-once
is keyed by owner/provider/external_id.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional

from psycopg2.extras import Json

from . import curriculum as curricula
from . import soul_governance as governance
from . import mastery
from .trusted_grade import apply_trusted_metrics, derive_from_graded, grade_response

LISTENING_NODE = "mental/languages/japanese/listening"
KANJI_NODE = "mental/languages/japanese/kanji"
VOCAB_NODE = "mental/languages/japanese/vocabulary"
GRAMMAR_NODE = "mental/languages/japanese/grammar"

PROVIDERS = {
    "spotify": {"signal": "listening_event", "node": LISTENING_NODE, "mastery": False},
    "raga": {"signal": "listening_event", "node": LISTENING_NODE, "mastery": False},
    "wanikani": {"signal": "study_session", "node": KANJI_NODE, "mastery": True, "objective": "ja.kanji.first-100"},
    "anki": {"signal": "study_session", "node": VOCAB_NODE, "mastery": True, "objective": "ja.vocabulary.beginner-1"},
    "ankiconnect": {"signal": "study_session", "node": VOCAB_NODE, "mastery": True,
                    "objective": "ja.vocabulary.beginner-1"},
    "bunpro": {"signal": "study_session", "node": GRAMMAR_NODE, "mastery": True, "objective": "ja.grammar.basic-1"},
    "atma_quiz": {"signal": "study_session", "node": None, "mastery": True},
    "bhasa": {"signal": "study_session", "node": None, "mastery": False},
}

LANGUAGE_TAGS = ("lang:ja", "lang:jp", "ja", "jp", "japanese")


class EvidenceConflict(ValueError):
    """Same external id arrived with a different payload."""


def _curriculum_version() -> str:
    return str(curricula.load("ja")["version"])


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(payload: Mapping[str, Any]) -> str:
    return "sha256:" + hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def _register(cur, owner_id: int, provider_id: str, signal: str) -> None:
    compat = {"compatible": True, "local": True, "signal_types": [signal], "dokim_sources": [provider_id]}
    cur.execute(
        """INSERT INTO public.plugin_configs
               (owner_id, plugin_id, enabled, managed_by, dokim_registered, atma_compat, streams)
           VALUES (%s, %s, TRUE, 'atma', TRUE, %s, ARRAY['evidence'])
           ON CONFLICT (owner_id, plugin_id) DO NOTHING""",
        (int(owner_id), provider_id, Json(compat)),
    )


def _upsert_record(cur, owner_id: int, provider_id: str, external_id: str, signal: str,
                   observed_at: datetime, metrics: Mapping[str, Any]) -> Dict[str, Any]:
    digest = _hash(metrics)
    # Insert first: a concurrent write of the same record makes this wait, then do nothing.
    cur.execute(
        """INSERT INTO public.plugin_records
               (owner_id, plugin_id, stream, external_id, record_type, observed_at, ended_at, normalized,
                content_hash)
           VALUES (%s,%s,'evidence',%s,%s,%s,%s,%s,%s)
           ON CONFLICT (owner_id, plugin_id, external_id) DO NOTHING
           RETURNING id""",
        (int(owner_id), provider_id, external_id, signal, observed_at, observed_at, Json(dict(metrics)), digest),
    )
    if cur.fetchone() is not None:
        return {"duplicate": False, "external_id": external_id, "provider_id": provider_id}
    cur.execute(
        """SELECT content_hash FROM public.plugin_records
            WHERE owner_id = %s AND plugin_id = %s AND external_id = %s""",
        (int(owner_id), provider_id, external_id),
    )
    if cur.fetchone()["content_hash"] != digest:
        raise EvidenceConflict(
            f"{provider_id}:{external_id} already stored with a different payload; correct it explicitly"
        )
    return {"duplicate": True, "external_id": external_id, "provider_id": provider_id}


def _is_japanese_immersion(payload: Mapping[str, Any]) -> bool:
    tag = str(payload.get("tag") or payload.get("language") or payload.get("lang") or "").strip().lower()
    if tag in LANGUAGE_TAGS or tag.endswith(":ja"):
        return True
    name = str(payload.get("name") or payload.get("track_name") or "").lower()
    return "japanese" in name or "日本語" in name


def ingest_spotify(cur, owner_id: int, payload: Mapping[str, Any], *,
                   observed_at: Optional[datetime] = None) -> Dict[str, Any]:
    """Raga/Spotify listening. Participation on listening; never kana or comprehension mastery."""
    observed_at = observed_at or _now()
    if not _is_japanese_immersion(payload):
        return {"accepted": False, "reason": "not Japanese immersion", "mastery": False}
    external_id = str(payload.get("external_id") or payload.get("item_id") or "")
    if not external_id:
        raise ValueError("listening evidence needs an external_id")
    listened_ms = int(payload.get("listened_ms") or payload.get("duration_ms") or 0)
    metrics = {
        "language": "ja", "node_id": LISTENING_NODE, "listened_ms": listened_ms,
        "plays": int(payload.get("plays") or 1), "participation": True, "mastery": False,
        "grading": "participation",
        "summary": f"Japanese immersion {listened_ms} ms",
    }
    _register(cur, owner_id, "spotify", "listening_event")
    stored = _upsert_record(cur, owner_id, "spotify", external_id, "listening_event", observed_at, metrics)
    # Dual listening node: count practice, do not write mastery stages.
    mastery.record_attempt(cur, owner_id, {
        "curriculum_id": "ja", "curriculum_version": _curriculum_version(),
        "objective_id": "ja.listening.beginner-1", "node_id": LISTENING_NODE,
        "item_id": f"immersion.{external_id}", "modality": "listening_comprehension",
        "session_id": external_id, "provider_id": "spotify", "external_id": external_id,
        "attempt_id": f"spotify:{external_id}", "prompt": payload.get("name"),
        "response": None, "accepted": [], "correct": None, "hinted": False,
        "marking_tier": "participation", "event_at": observed_at,
    })
    mastery.replay_objective(cur, owner_id, "ja.listening.beginner-1")
    proj = mastery.projection(cur, owner_id, LISTENING_NODE)
    return {
        "accepted": True, "mastery": False, "participation": True, "node_id": LISTENING_NODE,
        "requires_assessment": governance.mastery_requires_assessment(LISTENING_NODE),
        "projection": proj, **stored,
    }


def ingest_study_app(cur, owner_id: int, provider_id: str, payload: Mapping[str, Any], *,
                     observed_at: Optional[datetime] = None) -> Dict[str, Any]:
    """WaniKani, AnkiConnect, Bunpro. Mastery only from graded item responses."""
    provider_id = provider_id.strip().lower()
    spec = PROVIDERS.get(provider_id)
    if spec is None or provider_id in ("spotify", "raga", "atma_quiz"):
        raise ValueError(f"Unknown study-app provider {provider_id!r}")
    observed_at = observed_at or _now()
    external_id = str(payload.get("external_id") or payload.get("session_id") or "")
    if not external_id:
        raise ValueError("study-app evidence needs an external_id")
    responses = list(payload.get("responses") or payload.get("graded_responses") or [])
    graded = []
    for idx, row in enumerate(responses):
        accepted = row.get("accepted") or row.get("answers") or []
        if isinstance(accepted, str):
            accepted = [accepted]
        graded.append({
            "item_id": str(row.get("item_id") or f"{external_id}:{idx}"),
            "response": row.get("response"),
            "accepted": accepted,
            "correct": grade_response(accepted, row.get("response")) if accepted else None,
            "skill": spec.get("objective"),
        })
    derived = derive_from_graded(graded) if graded else {
        "attempted": int(payload.get("reviews") or payload.get("attempted") or 0),
        "correct": 0, "score": 0, "passed": False, "grading": "participation",
    }
    metrics = apply_trusted_metrics(provider_id, spec["signal"], {
        "language": "ja", "node_id": spec["node"], "objective_id": spec.get("objective"),
        "graded_responses": graded, **derived, "reviews": derived["attempted"],
        "summary": f"{provider_id} {derived['attempted']} reviews",
    })
    # Study apps without item-level grading stay participation.
    can_master = bool(graded) and all(r.get("accepted") for r in graded)
    if not can_master:
        metrics["mastery"] = False
        metrics["passed"] = False
        metrics["grading"] = "participation"
    _register(cur, owner_id, provider_id, spec["signal"])
    stored = _upsert_record(cur, owner_id, provider_id, external_id, spec["signal"], observed_at, metrics)
    objective_id = spec.get("objective")
    if objective_id:
        modality = "visual_reading" if "kanji" in objective_id else (
            "recognition" if "vocabulary" in objective_id or "grammar" in objective_id else "recognition")
        if can_master:
            for idx, row in enumerate(graded):
                mastery.record_attempt(cur, owner_id, {
                    "curriculum_id": "ja", "curriculum_version": _curriculum_version(),
                    "objective_id": objective_id, "node_id": spec["node"],
                    "item_id": row["item_id"] if str(row["item_id"]).startswith(("kanji.", "vocab.", "gram."))
                    else row["item_id"],
                    "modality": modality, "session_id": external_id, "provider_id": provider_id,
                    "external_id": external_id, "attempt_id": f"{provider_id}:{external_id}:{idx}",
                    "response": row.get("response"), "accepted": row.get("accepted") or [],
                    "correct": row.get("correct"), "hinted": False, "marking_tier": "study_app",
                    "event_at": observed_at,
                })
        else:
            mastery.record_attempt(cur, owner_id, {
                "curriculum_id": "ja", "curriculum_version": _curriculum_version(),
                "objective_id": objective_id, "node_id": spec["node"],
                "item_id": f"participation.{external_id}", "modality": modality,
                "session_id": external_id, "provider_id": provider_id, "external_id": external_id,
                "attempt_id": f"{provider_id}:{external_id}:participation",
                "marking_tier": "participation", "event_at": observed_at, "accepted": [],
            })
        mastery.replay_objective(cur, owner_id, objective_id)
    return {"accepted": True, "mastery": can_master, "participation": True, "node_id": spec["node"],
            "metrics": metrics, **stored}


def ingest_bhasa(cur, owner_id: int, payload: Mapping[str, Any], *,
                 observed_at: Optional[datetime] = None) -> Dict[str, Any]:
    """Bhasa practice sessions. Participation-only: Atma Level Exams own verified stage mastery."""
    observed_at = observed_at or _now()
    external_id = str(payload.get("external_id") or payload.get("session_id") or "")
    if not external_id:
        raise ValueError("bhasa evidence needs an external_id or session_id")
    pack_id = str(payload.get("pack_id") or payload.get("language") or "ja").strip().lower()
    modality = str(payload.get("modality") or "practice").strip().lower()
    item_count = int(payload.get("item_count") or payload.get("attempted") or 0)
    correct_count = int(payload.get("correct_count") or payload.get("correct") or 0)
    dharma_task_id = payload.get("dharma_task_id")
    soul_tree_node = payload.get("soul_tree_node")
    metrics = {
        "language": pack_id,
        "modality": modality,
        "node_id": soul_tree_node,
        "dharma_task_id": dharma_task_id,
        "attempted": item_count,
        "correct": correct_count,
        "participation": True,
        "mastery": False,
        "passed": False,
        "grading": "participation",
        "summary": f"bhasa {pack_id}/{modality} {correct_count}/{item_count}",
    }
    _register(cur, owner_id, "bhasa", "study_session")
    stored = _upsert_record(cur, owner_id, "bhasa", external_id, "study_session", observed_at, metrics)
    return {
        "accepted": True,
        "mastery": False,
        "participation": True,
        "node_id": soul_tree_node,
        "metrics": metrics,
        **stored,
    }


def ingest(cur, owner_id: int, provider_id: str, payload: Mapping[str, Any], **kwargs) -> Dict[str, Any]:
    provider_id = provider_id.strip().lower()
    if provider_id in ("spotify", "raga"):
        return ingest_spotify(cur, owner_id, payload, **kwargs)
    if provider_id == "bhasa":
        return ingest_bhasa(cur, owner_id, payload, **kwargs)
    return ingest_study_app(cur, owner_id, provider_id, payload, **kwargs)
