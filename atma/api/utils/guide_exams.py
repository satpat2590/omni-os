"""Exams a learning guide offers or writes (OMNI-350). The engine that asks and grades is ``exams.py``.

A guide is an agent such as Gyani. It may offer an exam; only the owner accepts one and answers it.
Where Atma ships no exam for a subject, the guide writes one in the same format, held to the same
checks. Nobody has reviewed those questions, so a pass makes one check-in ``self_verified``, never
``verified``, and only for a mental task named in an offer the owner accepted.
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional
from zoneinfo import ZoneInfo

from psycopg2.extras import Json

from . import dokim, dokim_groups, dokim_rules, exams, taxonomy

PASS = {"overall": 80, "skill": 60}     # set here, so a guide can't write an exam that anyone passes
MAX_DOCUMENT = 200_000
OFFER_HOURS = 24
DECLINED_HOURS = 12                     # after a no, the same subject can't be offered again for this long
CREDIT_HOURS = 24
CHECK_IN_HOURS = 12   # how far apart an exam and a check-in may be, for a task without a routine's calendar
MAX_TEXT = 4000
MIN_QUESTIONS = exams.CHECK_QUESTIONS   # per level, as a skill check asks; fewer is luck
_SUBJECT = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


# ---------------------------------------------------------------- exams a guide wrote

def _parse(row: Mapping[str, Any]) -> exams.Pack:
    try:
        return replace(exams.parse(row["document"]), revision=row["revision"], author=row["author"])
    except Exception as exc:  # noqa: BLE001 - whatever is wrong with it, only this exam is lost
        print(f"[WARN] guide exam unreadable ({row['exam']} revision {row['revision']}): {type(exc).__name__}")
        raise exams.Unknown(f"The exam {row['exam']!r} can't be read. Its guide can write it again") from None


def load(cur, owner_id: int, exam_id: str, revision: Optional[int] = None) -> Optional[exams.Pack]:
    cur.execute("""SELECT * FROM public.exam_packs WHERE owner_id = %s AND exam = %s
                      AND (%s::int IS NULL OR revision = %s) ORDER BY revision DESC LIMIT 1""",
                (int(owner_id), exam_id, revision, revision))
    row = cur.fetchone()
    return _parse(row) if row else None


def load_all(cur, owner_id: int) -> List[exams.Pack]:
    cur.execute("""SELECT DISTINCT ON (exam) * FROM public.exam_packs WHERE owner_id = %s
                    ORDER BY exam, revision DESC""", (int(owner_id),))
    out = []
    for row in cur.fetchall():
        try:
            out.append(_parse(row))
        except exams.Unknown:
            continue    # reported; one bad exam never hides the others
    return out


# Where answering questions is the work. Elsewhere under Mental (meditation, crafts, driving, performing) a
# quiz can't show the practice was done.
STUDY = tuple(f"mental/{area}" for area in (
    "business-and-strategy", "chemistry", "computer-science", "earth-and-astronomy", "education-and-pedagogy",
    "engineering", "humanities", "languages", "law-and-legal-studies", "mathematics", "medicine-and-health-sciences",
    "music/music-theory", "science", "social-sciences"))


def _within(a: str, b: str) -> bool:
    return a == b or a.startswith(b + "/")


def _clean(value: Any) -> Any:
    """The document with its text trimmed. Refuses text the database can't hold."""
    if isinstance(value, str):
        if "\x00" in value or any(0xD800 <= ord(ch) <= 0xDFFF for ch in value):
            raise ValueError("Text can't contain null characters or broken Unicode")
        return value.strip()
    if isinstance(value, Mapping):
        return {_clean(str(k)): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    return value


def _shape(doc: Mapping[str, Any]) -> List[str]:
    """Wrong types, which the parser would turn into odd text or the app couldn't show."""
    out: List[str] = []

    def text(where: str, row: Any, *keys: str, number: bool = False, optional: bool = False) -> None:
        if not isinstance(row, Mapping):
            out.append(f"{where}: must be an object")
            return
        for key in keys:
            value = row.get(key)
            if optional and value in (None, ""):
                continue
            if number and type(value) in (int, float):
                continue
            if not isinstance(value, str) or not value:
                out.append(f"{where}: {key} must be text")
            elif len(value) > MAX_TEXT:
                out.append(f"{where}: {key} is over {MAX_TEXT} characters")

    def rows(where: str, value: Any, kind: type = list) -> Any:
        if isinstance(value, kind):
            return value
        out.append(f"{where}: must be {'a list' if kind is list else 'an object'}")
        return kind()

    def questions(where: str, value: Any, *extra: str) -> None:
        for n, row in enumerate(rows(where, value), 1):
            here = f"{where} question {n}"
            text(here, row, "q", *extra, number=True)
            text(here, row, "en", "why", optional=True)
            if not isinstance(row, Mapping):
                continue
            answers = rows(f"{here}: a", row.get("a"))
            if len(answers) < exams.CHOICES or not all(
                    (isinstance(a, str) and a) or type(a) in (int, float) for a in answers):
                out.append(f"{here}: a takes {exams.CHOICES} answers, each text")

    text("exam", doc, "id", "name", "language", "node")
    text("exam", doc, "note", "speech", optional=True)
    for key in ("skills", "levels"):
        found = rows(key, doc.get(key))
        for row in found:
            text(key, row, "id", "name", *(("node", "strand") if key == "skills" else ("description",)))
        ids = [row.get("id") for row in found if isinstance(row, Mapping) and isinstance(row.get("id"), str)]
        if len(set(ids)) < len(ids):
            out.append(f"{key}: each id may appear once")
    for level, by_skill in rows("bank", doc.get("bank"), dict).items():
        for skill, blocks in rows(f"bank {level}", by_skill, dict).items():
            for block in rows(f"{level}.{skill}", blocks):
                where = f"{level}.{skill}"
                if not isinstance(block, Mapping):
                    out.append(f"{where}: each block must be an object")
                elif "symbols" in block:
                    text(where, block, "symbols", "instruction")
                elif "words" in block:
                    if not all(isinstance(w, str) for w in rows(where, block["words"])):
                        out.append(f"{where}: each word is text, 'written | meaning'")
                    if not set(map(str, rows(f"{where}: ask", block.get("ask")))) <= {"meaning", "recall", "reading"}:
                        out.append(f"{where}: ask takes meaning, recall and reading")
                elif "choices" in block:
                    text(where, block, "instruction")
                    questions(where, block["choices"])
                elif "passages" in block:
                    for passage in rows(where, block["passages"]):
                        text(f"{where} passage", passage, "text")
                        if isinstance(passage, Mapping):
                            questions(f"{where} passage", passage.get("questions"))
                elif "audio" in block:
                    questions(where, block["audio"], "say")
    return out


def _answers(pack: exams.Pack) -> List[str]:
    """Answers the exam couldn't accept: empty, or longer than a response may be."""
    return [f"{item.id}: every answer needs 1 to {exams.MAX_RESPONSE} characters"
            for items in pack.bank.values() for item in items
            if not item.accepted or not all(0 < len(a) <= exams.MAX_RESPONSE for a in (*item.accepted, *item.wrong))]


def _words(text: str) -> set:
    return set(re.findall(r"\w+", text.casefold()))


def covered_by(pack: exams.Pack) -> Optional[exams.Pack]:
    """The exam Atma ships for this subject, if any. The guide chooses its own names and node, so a match on
    any one of them is enough: a node, the language, or the name within the same part of the tree."""
    nodes = [pack.node, *(s.node for s in pack.skills)]
    base = lambda language: language.casefold().replace("_", "-").split("-")[0]
    for shipped in exams.packs().values():
        inside = {shipped.node, *(s.node for s in shipped.skills if _within(s.node, shipped.node))}
        a_language = base(shipped.language) != "en"
        name = _words(shipped.name)
        named = name <= _words(pack.name) or name <= _words(pack.id.replace("-", " "))
        near = _within(pack.node, shipped.node) or _within(shipped.node, pack.node)
        if (any(n in inside or (a_language and _within(n, shipped.node)) for n in nodes)
                or (a_language and base(pack.language) == base(shipped.language)) or (named and near)):
            return shipped
    return None


def _thin(pack: exams.Pack) -> List[str]:
    """Levels too small to mean anything. Shipped exams are reviewed, so only a guide's are held to this."""
    out = []
    for level in pack.levels:
        counts = list(level.draw.values())
        if not all(type(n) is int and n > 0 for n in counts):
            out.append(f"{level.id}: draw takes a whole number of questions, 1 or more, for each skill")
        elif sum(counts) < MIN_QUESTIONS:
            out.append(f"{level.id}: asks {sum(counts)} questions, needs at least {MIN_QUESTIONS} across its skills")
    return out


def _tree_nodes() -> List[str]:
    return [node.id for node in taxonomy._tree_view().nodes]


def write(cur, owner_id: int, author: str, document: Mapping[str, Any]) -> Dict[str, Any]:
    """Save an exam a guide wrote, or its next revision. Every problem comes back at once."""
    document = _clean(document)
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
        wrong = _shape(doc)
        if wrong:
            raise ValueError("The exam doesn't follow the format: " + "; ".join(wrong[:20]))
        pack = exams.parse(doc)
        found = _thin(pack) or exams.problems(pack, _tree_nodes()) + _answers(pack)
    except KeyError as exc:
        raise ValueError(f"The exam is missing {exc}") from None
    except (AttributeError, TypeError) as exc:
        raise ValueError(f"The exam doesn't follow the format: {exc}") from None
    if not pack.levels:
        found.append("needs at least one level")
    shipped = covered_by(pack)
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
    shipped = covered_by(pack) if pack.author else None     # one may have shipped since this was written
    if shipped is not None:
        raise ValueError(f"Atma has an exam for this subject now: offer {shipped.id!r} instead")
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
    if _sitting(cur, owner_id, pack.id):
        raise ValueError(f"The owner has {pack.name} open already. Wait until they finish or stop it")
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"exam_offer:{int(owner_id)}",))
    cur.execute("""SELECT 1 FROM public.exam_offers WHERE owner_id=%s AND exam=%s AND status='declined'
                      AND answered_at > now() - make_interval(hours => %s)""",
                (int(owner_id), exam_id, DECLINED_HOURS))
    if cur.fetchone():
        raise ValueError("The owner said no to an exam in this subject today. Don't offer it again. If they ask for it, "
                         "they can take it from Exams in Atma")
    cur.execute("UPDATE public.exam_offers SET status='replaced', answered_at=now() WHERE owner_id=%s AND status='open'",
                (int(owner_id),))
    offer_id = str(uuid.uuid4())
    cur.execute("""INSERT INTO public.exam_offers (id, owner_id, author, exam, revision, kind, level, skill, reason, task_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (offer_id, int(owner_id), author, exam_id, pack.revision, kind, level, skill, reason.strip(), task_id))
    return offers(cur, owner_id, offer_id)[0]


def _sitting(cur, owner_id: int, exam_id: str) -> bool:
    cur.execute("SELECT 1 FROM public.exam_sessions WHERE owner_id=%s AND exam=%s AND status='open'",
                (int(owner_id), exam_id))
    return cur.fetchone() is not None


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
            pack = exams.pack_for(cur, row)
            chosen, wanted = exams.sitting(pack, row["kind"], row["level"], row["skill"])
        except (LookupError, ValueError):
            continue    # the exam has changed since
        out.append({
            "id": str(row["id"]), "status": "expired" if row["status"] == "open" and row["stale"] else row["status"],
            "from": row["author"], "reason": row["reason"], "exam": pack.id, "exam_name": pack.name,
            "exam_author": pack.author, "kind": row["kind"], "level": row["level"],
            "level_name": chosen.name if row["level"] else None, "skill": row["skill"],
            "skill_name": pack.skill(row["skill"]).name if row["skill"] else None,
            "questions": sum(wanted.values()),
            "self_verifies": bool(pack.author) and _task_may_credit(cur, owner_id, row["task_id"], pack),
            "task_id": row["task_id"], "task": row["task"],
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
    cur.execute("""SELECT *, created_at <= now() - make_interval(hours => %s) AS stale FROM public.exam_offers
                    WHERE id=%s AND owner_id=%s FOR UPDATE""", (OFFER_HOURS, offer_id, int(owner_id)))
    row = cur.fetchone()
    if row is None:
        raise exams.Unknown("Unknown exam offer")
    if row["status"] == "accepted" and accept and row["session_id"]:
        return {"session": exams.get(cur, owner_id, row["session_id"])}
    if row["status"] != "open" or row["stale"]:
        raise ValueError("This offer is no longer open")
    session = None
    if accept:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"exam:{int(owner_id)}:{row['exam']}",))
        if _sitting(cur, owner_id, row["exam"]):    # one sitting is never shared by two offers
            raise ValueError("Finish or stop the exam you have open first")
        session = exams.start(cur, owner_id, row["exam"], row["kind"], level=row["level"], skill=row["skill"],
                              audio=audio, revision=row["revision"])
    cur.execute("UPDATE public.exam_offers SET status=%s, session_id=%s, answered_at=now() WHERE id=%s",
                ("accepted" if accept else "declined", session["id"] if session else None, offer_id))
    return {"session": session}


# ---------------------------------------------------------------- credit

def _may_credit(cur, owner_id: int, task: Mapping[str, Any], pack: exams.Pack) -> bool:
    """Whether a quiz nobody reviewed can stand behind this task. Only one filed under a study subject the
    exam is about: until a task is filed, nothing says it isn't a workout. Not when Dokim has real proof for it, the owner set
    their own policy, or a quiz can't show it was done (such as speaking)."""
    if task["category"] != "mental" or dokim.policy_of(task) is not None:
        return False
    if dokim_rules.resolve_task_rule(cur, task, int(owner_id)) is not None:
        return False
    groups = dokim_groups.load()
    ancestry = dokim_rules.task_subtree_ancestry(cur, task)
    own = [slug for slug in ancestry if not any(other.startswith(slug + "/") for other in ancestry)]
    found = [groups.for_node(slug) for slug in own]
    about = {pack.node, *(s.node for s in pack.skills if s.tested)}
    related = any(_within(slug, node) or _within(node, slug) for slug in own for node in about)
    return related and all(any(_within(slug, area) for area in STUDY) for slug in own) and all(
        g is None or (g.proof == "study" and g.rule is None) for g in found)


def _task_may_credit(cur, owner_id: int, task_id: Optional[int], pack: exams.Pack) -> bool:
    if task_id is None:
        return False
    cur.execute("SELECT * FROM public.tasks WHERE id = %s", (task_id,))
    task = cur.fetchone()
    return task is not None and _may_credit(cur, owner_id, task, pack)


def _passed(pack: exams.Pack, session: Mapping[str, Any], rows: List[Mapping[str, Any]]) -> bool:
    """A pass over enough questions. A level can ask fewer than it draws when a device can't play audio."""
    if session["kind"] == "check":
        return len(rows) >= MIN_QUESTIONS and exams._proof(pack, session, rows)[0]
    return any(level["passed"] and level["total"] >= MIN_QUESTIONS
               for level in (session["result"] or {}).get("levels", ()))


def _check_ins(cur, task_id: int, finished: datetime) -> tuple[datetime, datetime]:
    """When a check-in must have been made for this exam to stand behind it: the same day by a routine's own
    calendar, so today's exam never fills in yesterday's practice."""
    cur.execute("SELECT routine FROM public.tasks WHERE id = %s", (task_id,))
    zone = ((cur.fetchone() or {}).get("routine") or {}).get("timezone")
    if not zone:
        near = timedelta(hours=CHECK_IN_HOURS)
        return finished - near, finished + near
    day = finished.astimezone(ZoneInfo(zone)).replace(hour=0, minute=0, second=0, microsecond=0)
    return day, day + timedelta(days=1)


def settle(owner_id: int, *, task_id: Optional[int] = None, now: Optional[datetime] = None, database=None) -> int:
    """Self-verify the check-in each recently passed guide exam was offered for.

    A retake counts too, wherever it was started: the same exam sat within a day of the owner's yes. Each
    sitting settles one check-in, for the offer accepted last."""
    from .db import db

    now = now or datetime.now(timezone.utc)
    settled = 0
    with (database or db).cursor() as cur:
        cur.execute("""SELECT * FROM (
                           SELECT DISTINCT ON (s.id) s.*, o.task_id
                             FROM public.exam_sessions s JOIN public.exam_offers o
                               ON o.owner_id = s.owner_id AND o.exam = s.exam AND o.kind = s.kind
                              AND o.skill IS NOT DISTINCT FROM s.skill
                              AND (o.kind = 'placement' OR o.level = s.level) AND o.status = 'accepted'
                              AND (o.session_id = s.id OR s.started_at BETWEEN o.answered_at
                                                              AND o.answered_at + make_interval(hours => %s))
                            WHERE s.owner_id = %s AND s.exam LIKE %s AND s.status <> 'open' AND s.finished_at > %s
                            ORDER BY s.id, o.answered_at DESC) sat
                        WHERE task_id IS NOT NULL AND (%s::int IS NULL OR task_id = %s)""",
                    (CREDIT_HOURS, int(owner_id), exams.GUIDE_PREFIX + "%", now - timedelta(hours=2 * CREDIT_HOURS),
                     task_id, task_id))
        for session in cur.fetchall():
            rows = exams._rows(cur, session["id"])
            try:
                pack = exams.pack_for(cur, session)
            except exams.Unknown:
                continue    # reported; it must not hold up the others
            if not _passed(pack, session, rows) or not _task_may_credit(cur, owner_id, session["task_id"], pack):
                continue
            start, end = _check_ins(cur, session["task_id"], session["finished_at"])
            cur.execute("""SELECT id FROM public.task_completions
                            WHERE task_id = %s AND credit_state = 'unverified' AND completed_at >= %s AND completed_at < %s
                            ORDER BY abs(extract(epoch FROM completed_at - %s)) LIMIT 1 FOR UPDATE""",
                        (session["task_id"], start, end, session["finished_at"]))
            completion = cur.fetchone()
            if completion and dokim.assess(
                    cur, completion_id=completion["id"], task_id=session["task_id"], tier="static", policy={},
                    actor=f"exam:{session['exam']}", skill="guide_exam", verdict="accepted",
                    credit_state="self_verified", rationale="passed an exam a guide wrote; its questions are unreviewed",
                    inputs={"session": str(session["id"]), "revision": session["revision"]},
                    idempotency_key=f"static:guide_exam:session:{session['id']}"):
                settled += 1
    return settled
