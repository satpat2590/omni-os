"""Exams a learning guide offers or writes (OMNI-350). The engine that asks and grades is ``exams.py``.

A guide is an agent such as Gyani. It may offer an exam; only the owner accepts one and answers it.
Where Atma ships no exam for a subject, the guide writes one in the same format, held to the same
checks. Nobody has reviewed those questions, so a pass makes one check-in ``self_verified``, never
``verified``, and only for the task named in the offer the owner accepted.
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

from psycopg2.extras import Json

from . import dokim, dokim_groups, dokim_rules, exams, taxonomy

PASS = {"overall": 80, "skill": 60}     # set here, so a guide can't write an exam that anyone passes
MAX_DOCUMENT = 200_000
OFFER_HOURS = 24
DECLINED_HOURS = 12                     # after a no, the same exam can't be offered again for this long
CREDIT_HOURS = 24
_SUBJECT = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


# ---------------------------------------------------------------- exams a guide wrote

def _parse(row: Mapping[str, Any]) -> exams.Pack:
    return replace(exams.parse(row["document"]), revision=row["revision"], author=row["author"])


def load(cur, owner_id: int, exam_id: str, revision: Optional[int] = None) -> Optional[exams.Pack]:
    cur.execute("""SELECT * FROM public.exam_packs WHERE owner_id = %s AND exam = %s
                      AND (%s::int IS NULL OR revision = %s) ORDER BY revision DESC LIMIT 1""",
                (int(owner_id), exam_id, revision, revision))
    row = cur.fetchone()
    return _parse(row) if row else None


def load_all(cur, owner_id: int) -> List[exams.Pack]:
    cur.execute("""SELECT DISTINCT ON (exam) * FROM public.exam_packs WHERE owner_id = %s
                    ORDER BY exam, revision DESC""", (int(owner_id),))
    return [_parse(row) for row in cur.fetchall()]


def _tree_nodes() -> List[str]:
    return [node.id for node in taxonomy._tree_view().nodes]


def write(cur, owner_id: int, author: str, document: Mapping[str, Any]) -> Dict[str, Any]:
    """Save an exam a guide wrote, or its next revision. Every problem comes back at once."""
    subject = str(document.get("id") or "").removeprefix(exams.GUIDE_PREFIX)
    if not _SUBJECT.fullmatch(subject) or len(subject) > 60:
        raise ValueError("id names the subject in lowercase letters, digits and hyphens, such as amharic")
    exam_id = exams.GUIDE_PREFIX + subject
    doc = {"language": "en", "note": "", **document, "id": exam_id, "version": exams.SUPPORTED_VERSION,
           "revision": 1, "pass": PASS}
    if len(json.dumps(doc, ensure_ascii=False)) > MAX_DOCUMENT:
        raise ValueError(f"An exam may hold at most {MAX_DOCUMENT} characters")
    try:
        doc["skills"] = [{"strand": "knowledge", **skill} for skill in doc["skills"]]
        pack = exams.parse(doc)
        found = exams.problems(pack, _tree_nodes())
    except KeyError as exc:
        raise ValueError(f"The exam is missing {exc}") from None
    except (AttributeError, TypeError) as exc:
        raise ValueError(f"The exam doesn't follow the format: {exc}") from None
    if not pack.levels:
        found.append("needs at least one level")
    shipped = next((p for p in exams.packs().values() if p.node == pack.node), None)
    if shipped is not None:
        found.insert(0, f"Atma already has an exam for this subject: offer {shipped.id!r} instead")
    if found:
        raise ValueError("; ".join(found[:20]))

    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"exam_pack:{int(owner_id)}:{exam_id}",))
    cur.execute("SELECT revision, document FROM public.exam_packs WHERE owner_id=%s AND exam=%s "
                "ORDER BY revision DESC LIMIT 1", (int(owner_id), exam_id))
    latest = cur.fetchone()
    revision = latest["revision"] if latest else 0
    if not latest or latest["document"] != json.loads(json.dumps(doc)):
        revision += 1
        cur.execute("INSERT INTO public.exam_packs (owner_id, exam, revision, author, document) "
                    "VALUES (%s,%s,%s,%s,%s)", (int(owner_id), exam_id, revision, author, Json(doc)))
    return {"exam": exam_id, "name": pack.name, "revision": revision,
            "levels": [{"id": level.id, "name": level.name, "skills": list(level.draw)} for level in pack.levels]}


# ---------------------------------------------------------------- offers

def offer(cur, owner_id: int, author: str, exam_id: str, kind: str, *, level: Optional[str] = None,
          skill: Optional[str] = None, reason: str = "", task_id: Optional[int] = None) -> Dict[str, Any]:
    """Ask the owner to sit an exam. A new offer replaces the one still waiting."""
    pack = exams.get_pack(exam_id, cur, owner_id)
    chosen, _ = exams.sitting(pack, kind, level, skill)
    if kind == "level":
        before = pack.levels[:pack.levels.index(chosen)]
        passed = {lv["id"] for lv in exams.standing(cur, owner_id, pack)["levels"] if (lv["latest"] or {}).get("passed")}
        if before and before[-1].id not in passed:
            raise ValueError(f"Pass {before[-1].name} first, or offer a placement test")
    if task_id is not None:
        # A one-off task closes when it is checked in, and that check-in is what the exam is for.
        cur.execute("""SELECT 1 FROM public.tasks t WHERE t.id=%s AND (t.assigned_to=%s OR t.assigned_to IS NULL)
                          AND (t.is_active OR EXISTS (SELECT 1 FROM public.task_completions c WHERE c.task_id=t.id))""",
                    (int(task_id), int(owner_id)))
        if cur.fetchone() is None:
            raise exams.Unknown("Unknown or archived task")
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"exam_offer:{int(owner_id)}",))
    cur.execute("""SELECT 1 FROM public.exam_offers
                    WHERE owner_id=%s AND exam=%s AND kind=%s AND level IS NOT DISTINCT FROM %s
                      AND skill IS NOT DISTINCT FROM %s AND status='declined'
                      AND answered_at > now() - make_interval(hours => %s)""",
                (int(owner_id), exam_id, kind, level, skill, DECLINED_HOURS))
    if cur.fetchone():
        raise ValueError("The owner said no to this exam today. Don't ask again unless they bring it up")
    cur.execute("UPDATE public.exam_offers SET status='replaced', answered_at=now() WHERE owner_id=%s AND status='open'",
                (int(owner_id),))
    offer_id = str(uuid.uuid4())
    cur.execute("""INSERT INTO public.exam_offers (id, owner_id, author, exam, kind, level, skill, reason, task_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (offer_id, int(owner_id), author, exam_id, kind, level, skill, reason.strip(), task_id))
    return offers(cur, owner_id, offer_id)[0]


def offers(cur, owner_id: int, offer_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Recent offers, newest first, with the result of each exam that was sat."""
    cur.execute("""SELECT o.*, t.title AS task, s.status AS session_status, s.result, s.finished_at,
                          o.created_at <= now() - make_interval(hours => %s) AS stale
                     FROM public.exam_offers o
                     LEFT JOIN public.tasks t ON t.id = o.task_id
                     LEFT JOIN public.exam_sessions s ON s.id = o.session_id
                    WHERE o.owner_id = %s AND (%s::uuid IS NULL OR o.id = %s::uuid)
                    ORDER BY o.created_at DESC LIMIT 20""", (OFFER_HOURS, int(owner_id), offer_id, offer_id))
    out = []
    for row in cur.fetchall():
        try:
            pack = exams.get_pack(row["exam"], cur, owner_id)
            chosen, wanted = exams.sitting(pack, row["kind"], row["level"], row["skill"])
        except (LookupError, ValueError):
            continue    # the exam has changed since
        out.append({
            "id": str(row["id"]), "status": "expired" if row["status"] == "open" and row["stale"] else row["status"],
            "from": row["author"], "reason": row["reason"], "exam": pack.id, "exam_name": pack.name,
            "exam_author": pack.author, "kind": row["kind"], "level": row["level"],
            "level_name": chosen.name if row["level"] else None, "skill": row["skill"],
            "skill_name": pack.skill(row["skill"]).name if row["skill"] else None,
            "questions": sum(wanted.values()), "task_id": row["task_id"], "task": row["task"],
            "session_id": str(row["session_id"]) if row["session_id"] else None,
            "session_status": row["session_status"], "result": row["result"],
            "created_at": row["created_at"], "answered_at": row["answered_at"]})
    return out


def reply(cur, owner_id: int, offer_id: str, accept: bool, *, audio: bool = True) -> Dict[str, Any]:
    """The owner's yes or no. A yes starts the exam; saying it again returns the same exam."""
    try:
        offer_id = str(uuid.UUID(str(offer_id)))
    except ValueError:
        raise exams.Unknown("Unknown exam offer") from None
    cur.execute("SELECT * FROM public.exam_offers WHERE id=%s AND owner_id=%s FOR UPDATE", (offer_id, int(owner_id)))
    row = cur.fetchone()
    if row is None:
        raise exams.Unknown("Unknown exam offer")
    if row["status"] == "accepted" and accept and row["session_id"]:
        return {"session": exams.get(cur, owner_id, row["session_id"])}
    if row["status"] != "open":
        raise ValueError("This offer is no longer open")
    session = None
    if accept:
        session = exams.start(cur, owner_id, row["exam"], row["kind"], level=row["level"], skill=row["skill"],
                              audio=audio)
    cur.execute("UPDATE public.exam_offers SET status=%s, session_id=%s, answered_at=now() WHERE id=%s",
                ("accepted" if accept else "declined", session["id"] if session else None, offer_id))
    return {"session": session}


# ---------------------------------------------------------------- credit

def _may_credit(cur, owner_id: int, task: Mapping[str, Any]) -> bool:
    """Whether a quiz nobody reviewed can stand behind this task. Not when Dokim has real proof for it, the
    owner set their own policy, or a quiz can't show it was done (a workout, a money move, speaking)."""
    if task["category"] in ("physical", "errand") or dokim.policy_of(task) is not None:
        return False
    if dokim_rules.resolve_task_rule(cur, task, int(owner_id)) is not None:
        return False
    groups = dokim_groups.load()
    ancestry = dokim_rules.task_subtree_ancestry(cur, task)
    own = [slug for slug in ancestry if not any(other.startswith(slug + "/") for other in ancestry)]
    found = [groups.for_node(slug) for slug in own]
    return not any(slug.startswith("physical") for slug in own) and all(
        g is None or (g.proof == "study" and g.rule is None) for g in found)


def settle(owner_id: int, *, task_id: Optional[int] = None, now: Optional[datetime] = None) -> int:
    """Self-verify the check-in each recently passed guide exam was offered for. One exam, one check-in."""
    from .db import db

    now = now or datetime.now(timezone.utc)
    settled = 0
    with db.cursor() as cur:
        cur.execute("""SELECT s.*, o.task_id FROM public.exam_offers o JOIN public.exam_sessions s ON s.id = o.session_id
                        WHERE o.owner_id = %s AND s.exam LIKE %s AND s.status <> 'open' AND o.task_id IS NOT NULL
                          AND s.finished_at > %s AND (%s::int IS NULL OR o.task_id = %s)""",
                    (int(owner_id), exams.GUIDE_PREFIX + "%", now - timedelta(hours=2 * CREDIT_HOURS), task_id, task_id))
        for session in cur.fetchall():
            rows = exams._rows(cur, session["id"])
            if not exams._proof(exams.pack_for(cur, session), session, rows)[0]:
                continue
            cur.execute("SELECT * FROM public.tasks WHERE id = %s", (session["task_id"],))
            if not _may_credit(cur, owner_id, cur.fetchone()):
                continue
            window = timedelta(hours=CREDIT_HOURS)
            cur.execute("""SELECT id FROM public.task_completions
                            WHERE task_id = %s AND credit_state = 'unverified' AND completed_at BETWEEN %s AND %s
                            ORDER BY abs(extract(epoch FROM completed_at - %s)) LIMIT 1 FOR UPDATE""",
                        (session["task_id"], session["finished_at"] - window, session["finished_at"] + window,
                         session["finished_at"]))
            completion = cur.fetchone()
            if completion and dokim.assess(
                    cur, completion_id=completion["id"], task_id=session["task_id"], tier="static", policy={},
                    actor=f"exam:{session['exam']}", skill="guide_exam", verdict="accepted",
                    credit_state="self_verified", rationale="passed an exam a guide wrote; its questions are unreviewed",
                    inputs={"session": str(session["id"]), "revision": session["revision"]},
                    idempotency_key=f"static:guide_exam:session:{session['id']}"):
                settled += 1
    return settled
