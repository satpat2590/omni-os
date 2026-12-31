"""Level exams (OMNI-320): how good is the learner at a subject, measured rather than claimed.

An exam pack (``atma/exams/<id>.yaml``) is data: ordered levels, skills bound to Soul Tree nodes, and a
question bank. Nothing here knows about Japanese or finance, so another subject is another file.

Three kinds of session:

- ``placement`` starts at the first level and moves up until a level is failed.
- ``level`` asks one level.
- ``check`` asks ten questions on one skill, with the answer shown after each. It is practice and
  proof of study; it never sets a level.

The server draws the questions, keeps the answer key and grades the first response. A session that
ends becomes one ``study_session`` record, which Dokim's study groups use to confirm check-ins.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import threading
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from psycopg2.extras import Json

from . import taxonomy

EXAMS_DIR = Path(__file__).resolve().parents[2] / "exams"
EXAMS_ENV = "ATMA_EXAMS_DIR"
SUPPORTED_VERSION = 1
KINDS = ("placement", "level", "check")
# The parts of knowing a language. A pack maps its own skills onto these, so languages compare.
STRANDS = ("script", "vocabulary", "grammar", "reading", "listening", "speaking", "writing",
           "knowledge")   # any subject that isn't a language
PROVIDER = "atma_exams"
SIGNAL = "study_session"
CHECK_QUESTIONS = 10
CHOICES = 4
MAX_RESPONSE = 200
# Exams a learning guide wrote for one owner (utils/guide_exams.py). Their results never reach Dokim as
# study evidence: nobody has reviewed the questions.
GUIDE_PREFIX = "guide-"


class Unknown(LookupError):
    """No such exam or session for this owner."""


@dataclass(frozen=True)
class Item:
    id: str
    family: str                 # two items of one family give each other away; ask one at a time
    question: Mapping[str, Any]
    accepted: Tuple[str, ...]
    wrong: Tuple[str, ...] = ()  # for a choice; empty when typed
    order: int = 0


@dataclass(frozen=True)
class Skill:
    id: str
    name: str
    strand: str
    node: str
    tested: bool = True


@dataclass(frozen=True)
class Level:
    id: str
    name: str
    description: str
    draw: Mapping[str, int]


@dataclass(frozen=True)
class Pack:
    id: str
    name: str
    revision: int
    language: str
    speech: str
    node: str
    pass_overall: int
    pass_skill: int
    note: str
    skills: Tuple[Skill, ...]
    levels: Tuple[Level, ...]
    bank: Mapping[Tuple[str, str], Tuple[Item, ...]] = field(default_factory=dict)
    author: str = ""            # the guide that wrote it; empty for an exam that ships with Atma

    def level(self, level_id: str) -> Level:
        for level in self.levels:
            if level.id == level_id:
                return level
        raise ValueError(f"{self.name} has no level {level_id!r}")

    def skill(self, skill_id: str) -> Skill:
        for skill in self.skills:
            if skill.id == skill_id:
                return skill
        raise ValueError(f"{self.name} has no skill {skill_id!r}")


# ---------------------------------------------------------------- reading a pack

def _symbols(block, prefix) -> Iterable[Item]:
    """``し shi/si``: read the symbol, type any accepted spelling."""
    for entry in str(block["symbols"]).split(","):
        symbol, answers = entry.split()
        yield Item(f"{prefix}.{symbol}", f"{prefix}.{symbol}",
                   {"type": "typed", "instruction": block["instruction"], "prompt": symbol, "prompt_target": True},
                   tuple(answers.split("/")))


def _words(block, prefix, name) -> Iterable[Item]:
    """``written | reading | meaning`` (or ``written | meaning``). Wrong choices come from the same list."""
    words = []
    for line in block["words"]:
        parts = [p.strip() for p in str(line).split("|")]
        if len(parts) not in (2, 3) or not all(parts):
            raise ValueError(f"{prefix}: a word is 'written | reading | meaning', got {line!r}")
        words.append((parts[0], parts[1] if len(parts) == 3 else parts[0], parts[-1]))
    show = bool(block.get("show_reading"))
    label = lambda w: f"{w[0]}（{w[1]}）" if show and w[0] != w[1] else w[0]
    ask = {
        "meaning": ("What does this mean?", label, lambda w: w[2], True, False),
        "recall": (f"How do you say this in {name}?", lambda w: w[2], label, False, True),
        "reading": ("How is this read?", lambda w: w[0], lambda w: w[1], True, True),
    }
    for word in words:
        for kind in block["ask"]:
            instruction, prompt, answer, prompt_target, choices_target = ask[kind]
            if kind == "reading" and word[0] == word[1]:
                continue
            right = answer(word)
            wrong = tuple(dict.fromkeys(answer(w) for w in words if answer(w) != right))
            yield Item(f"{prefix}.{word[0]}.{kind}", f"{prefix}.{word[0]}",
                       {"type": "choice", "instruction": instruction, "prompt": prompt(word),
                        "prompt_target": prompt_target, "choices_target": choices_target}, (right,), wrong)


def _choice(row, prefix, instruction, *, target, extra=None) -> Item:
    """``{q, en?, why?, a: [right, wrong, wrong, wrong]}``. The right answer comes first in the file."""
    right, *wrong = [str(a) for a in row["a"]]
    question = {"type": "choice", "instruction": instruction, "prompt": str(row["q"]), "prompt_target": target,
                "choices_target": bool(row.get("choices_target", target)), **(extra or {})}
    if row.get("en"):
        question["hint"] = str(row["en"])
    basis = json.dumps([question, right], sort_keys=True, ensure_ascii=False)
    if row.get("why"):
        question["why"] = str(row["why"])   # view() keeps this back with the answer
    item_id = f"{prefix}.{hashlib.sha256(basis.encode()).hexdigest()[:10]}"
    return Item(item_id, item_id, question, (right,), tuple(wrong))


def _items(block, prefix, name) -> Iterable[Item]:
    if "symbols" in block:
        yield from _symbols(block, prefix)
    elif "words" in block:
        yield from _words(block, prefix, name)
    elif "choices" in block:
        for row in block["choices"]:
            yield _choice(row, prefix, block["instruction"], target=bool(block.get("target", True)))
    elif "passages" in block:
        for passage in block["passages"]:
            for row in passage["questions"]:
                yield _choice(row, prefix, "Read this, then answer.", target=False, extra={"passage": passage["text"]})
    elif "audio" in block:
        for row in block["audio"]:
            yield _choice(row, prefix, "Listen, then answer.", target=False, extra={"say": row["say"]})
    else:
        raise ValueError(f"{prefix}: a block needs symbols, words, choices, passages or audio")


def parse(doc: Mapping[str, Any]) -> Pack:
    if doc.get("version") != SUPPORTED_VERSION:
        raise ValueError(f"version must be {SUPPORTED_VERSION}, got {doc.get('version')!r}")
    skills = tuple(Skill(s["id"], s["name"], s["strand"], s["node"], bool(s.get("tested", True)))
                   for s in doc["skills"])
    levels = tuple(Level(v["id"], v["name"], v["description"], dict(v["draw"])) for v in doc["levels"])
    bank = {}
    for level_id, by_skill in doc["bank"].items():
        for skill_id, blocks in by_skill.items():
            prefix = f"{level_id}.{skill_id}"
            bank[(level_id, skill_id)] = tuple(i for block in blocks for i in _items(block, prefix, doc["name"]))
    return Pack(id=doc["id"], name=doc["name"], revision=int(doc["revision"]), language=doc["language"],
                speech=doc.get("speech") or "", node=doc["node"], pass_overall=int(doc["pass"]["overall"]),
                pass_skill=int(doc["pass"]["skill"]), note=str(doc.get("note") or "").strip(),
                skills=skills, levels=levels, bank=bank)


def problems(pack: Pack, node_ids: Iterable[str]) -> List[str]:
    """Everything that would make this pack unfair or unusable. The tests hold shipped packs to it."""
    out: List[str] = []
    known = set(node_ids)
    skills = {s.id: s for s in pack.skills}
    for node in [pack.node, *(s.node for s in pack.skills)]:
        if node not in known:
            out.append(f"the Soul Tree has no node {node}")
    out += [f"skill {s.id}: unknown strand {s.strand}" for s in pack.skills if s.strand not in STRANDS]
    drawn = {(level.id, skill) for level in pack.levels for skill in level.draw}
    out += [f"{key} has questions but is never asked" for key in pack.bank if key not in drawn]
    for level in pack.levels:
        for skill_id, count in level.draw.items():
            where = f"{level.id}.{skill_id}"
            if skill_id not in skills or not skills[skill_id].tested:
                out.append(f"{where}: not a tested skill")
                continue
            items = pack.bank.get((level.id, skill_id), ())
            families = {i.family for i in items}
            if len(families) < max(CHECK_QUESTIONS, 2 * count):
                out.append(f"{where}: {len(families)} separate questions, needs {max(CHECK_QUESTIONS, 2 * count)}")
    seen = set()
    for items in pack.bank.values():
        for item in items:
            if item.id in seen:
                out.append(f"{item.id}: duplicate")
            seen.add(item.id)
            if item.question["type"] == "choice":
                if len(set(item.wrong)) < CHOICES - 1 or set(item.wrong) & set(item.accepted):
                    out.append(f"{item.id}: needs {CHOICES - 1} different wrong choices")
    return out


_lock = threading.Lock()
_cache: Dict[str, Tuple[Any, Pack]] = {}


def packs() -> Dict[str, Pack]:
    """Every readable pack by id. One bad file is reported and skipped; it never hides the others."""
    folder = Path(os.environ.get(EXAMS_ENV, "").strip() or EXAMS_DIR).expanduser()
    found: Dict[str, Pack] = {}
    for path in sorted(folder.glob("*.yaml")):
        try:
            stamp = path.stat().st_mtime_ns
            with _lock:
                cached = _cache.get(str(path))
            if cached is None or cached[0] != stamp:
                cached = (stamp, parse(taxonomy.load_document(path)))
                with _lock:
                    _cache[str(path)] = cached
            found[cached[1].id] = cached[1]
        except Exception as exc:  # noqa: BLE001
            print(f"[WARN] exam pack unreadable ({path}): {exc}")
    return found


def pack_for(cur, session: Mapping[str, Any]) -> Pack:
    """The pack a session was started with."""
    return get_pack(session["exam"], cur, session["owner_id"], session["revision"])


def get_pack(exam_id: str, cur=None, owner_id: Optional[int] = None, revision: Optional[int] = None) -> Pack:
    if exam_id.startswith(GUIDE_PREFIX) and cur is not None:
        from . import guide_exams
        pack = guide_exams.load(cur, int(owner_id), exam_id, revision)
    else:
        pack = packs().get(exam_id)
    if pack is None:
        raise Unknown(f"Unknown exam {exam_id!r}")
    return pack


# ---------------------------------------------------------------- asking and grading

def normalize(text: str) -> str:
    """Typed answers ignore case, width, spaces, hyphens and apostrophes."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(ch for ch in folded if not ch.isspace() and ch not in "-'’")


def is_correct(question: Mapping[str, Any], accepted: Sequence[str], response: Optional[str]) -> bool:
    if response is None:
        return False
    if question["type"] == "typed":
        return normalize(response) in {normalize(a) for a in accepted}
    return response in accepted


def draw(items: Sequence[Item], count: int, seen: Mapping[str, int], rng: random.Random) -> List[Item]:
    """``count`` items, the least-asked first, one per family. Questions on one passage stay together."""
    ranked = sorted(items, key=lambda i: (seen.get(i.id, 0), rng.random()))
    chosen: List[Item] = []
    families = set()
    for item in ranked:
        if len(chosen) == count:
            break
        if item.family not in families:
            families.add(item.family)
            chosen.append(item)
    first = {}
    for index, item in enumerate(chosen):
        first.setdefault(item.question.get("passage") or item.id, index)
    return sorted(chosen, key=lambda i: first[i.question.get("passage") or i.id])


def _needs_audio(item: Item) -> bool:
    return "say" in item.question


def _ask(cur, session: Mapping[str, Any], pack: Pack, level_id: str, wanted: Mapping[str, int],
         rng: random.Random) -> int:
    """Append one level's questions to the session. Returns how many were added."""
    cur.execute("""SELECT a.item_id, count(*) AS n FROM public.exam_answers a
                     JOIN public.exam_sessions s ON s.id = a.session_id
                    WHERE s.owner_id = %s AND s.exam = %s GROUP BY a.item_id""",
                (session["owner_id"], pack.id))
    seen = {r["item_id"]: int(r["n"]) for r in cur.fetchall()}
    cur.execute("SELECT coalesce(max(position), 0) AS n FROM public.exam_answers WHERE session_id = %s",
                (str(session["id"]),))
    start = position = int(cur.fetchone()["n"])
    for skill_id, count in wanted.items():
        items = [i for i in pack.bank[(level_id, skill_id)] if session["audio"] or not _needs_audio(i)]
        for item in draw(items, count, seen, rng):
            question = dict(item.question)
            if question["type"] == "choice":
                choices = [item.accepted[0], *rng.sample(item.wrong, CHOICES - 1)]
                rng.shuffle(choices)
                question["choices"] = choices
            position += 1
            cur.execute("""INSERT INTO public.exam_answers
                               (session_id, position, level, skill, item_id, question, accepted)
                           VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                        (str(session["id"]), position, level_id, skill_id, item.id, Json(question),
                         Json(list(item.accepted))))
    return position - start


def _score(rows: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
    skills: Dict[str, Dict[str, int]] = {}
    for row in rows:
        tally = skills.setdefault(row["skill"], {"correct": 0, "total": 0})
        tally["total"] += 1
        tally["correct"] += bool(row["correct"])
    return {"correct": sum(s["correct"] for s in skills.values()),
            "total": sum(s["total"] for s in skills.values()), "skills": skills}


def grade_level(pack: Pack, level: Level, rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Pass needs the overall mark, and no skill far behind the rest."""
    score = _score(rows)
    share = lambda s: 100 * s["correct"] / s["total"] if s["total"] else 0
    passed = share(score) >= pack.pass_overall and all(share(s) >= pack.pass_skill for s in score["skills"].values())
    return {"level": level.id, **score, "passed": passed,
            "not_tested": [skill for skill in level.draw if skill not in score["skills"]]}


def _load(cur, owner_id: int, session_id: str, *, lock=False) -> Dict[str, Any]:
    try:
        session_id = str(uuid.UUID(str(session_id)))
    except ValueError:
        raise Unknown("Unknown exam session") from None
    cur.execute("SELECT * FROM public.exam_sessions WHERE id = %s AND owner_id = %s" + (" FOR UPDATE" if lock else ""),
                (session_id, int(owner_id)))
    row = cur.fetchone()
    if row is None:
        raise Unknown("Unknown exam session")
    return dict(row)


def _rows(cur, session_id) -> List[Dict[str, Any]]:
    cur.execute("SELECT * FROM public.exam_answers WHERE session_id = %s ORDER BY position", (str(session_id),))
    return [dict(r) for r in cur.fetchall()]


def view(cur, session: Mapping[str, Any]) -> Dict[str, Any]:
    """The session as the learner may see it. An answer key is included only once it can't help:
    after the session ends, or after that question of a skill check."""
    over = session["status"] != "open"
    questions = []
    for row in _rows(cur, session["id"]):
        answered = row["answered_at"] is not None
        out = {"position": row["position"], "level": row["level"], "skill": row["skill"], **row["question"],
               "answered": answered}
        if over or (answered and session["kind"] == "check"):
            out.update(response=row["response"], correct=row["correct"], answer=row["accepted"][0])
        else:
            out.pop("why", None)
        questions.append(out)
    return {"id": str(session["id"]), "exam": session["exam"], "kind": session["kind"], "level": session["level"],
            "skill": session["skill"], "status": session["status"], "started_at": session["started_at"],
            "finished_at": session["finished_at"], "result": session["result"], "questions": questions}


def sitting(pack: Pack, kind: str, level: Optional[str], skill: Optional[str]) -> Tuple[Level, Mapping[str, int]]:
    """The level a request starts at and how many questions each skill gets, or why it can't be sat."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    if kind == "placement":
        if level or skill:
            raise ValueError("A placement test picks its own levels")
        chosen = pack.levels[0]
    else:
        chosen = pack.level(level or "")
    if kind == "check":
        if skill not in chosen.draw:
            raise ValueError(f"{chosen.name} has no questions on {skill!r}")
        return chosen, {skill: CHECK_QUESTIONS}
    if skill:
        raise ValueError("Only a skill check names a skill")
    return chosen, chosen.draw


def start(cur, owner_id: int, exam_id: str, kind: str, *, level: Optional[str] = None, skill: Optional[str] = None,
          audio: bool = True, rng: Optional[random.Random] = None, revision: Optional[int] = None) -> Dict[str, Any]:
    """Start a session, or return the open one when it is the same request again. ``revision`` picks one
    revision of an exam a guide wrote; the latest is the default."""
    pack = get_pack(exam_id, cur, owner_id, revision)
    chosen, wanted = sitting(pack, kind, level, skill)

    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"exam:{int(owner_id)}:{pack.id}",))
    cur.execute("SELECT * FROM public.exam_sessions WHERE owner_id = %s AND exam = %s AND status = 'open'",
                (int(owner_id), pack.id))
    existing = cur.fetchone()
    if existing is not None:
        same = existing["kind"] == kind and existing["skill"] == skill and (
            kind == "placement" or existing["level"] == chosen.id)
        if not same:
            raise ValueError("Finish or stop the exam you have open first")
        return view(cur, existing)

    cur.execute("""INSERT INTO public.exam_sessions (id, owner_id, exam, revision, kind, level, skill, audio)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                (str(uuid.uuid4()), int(owner_id), pack.id, pack.revision, kind, chosen.id, skill, bool(audio)))
    session = dict(cur.fetchone())
    if not _ask(cur, session, pack, chosen.id, wanted, rng or random.SystemRandom()):
        raise ValueError("This device can't play the listening questions")
    if not pack.author:
        _register_provider(cur, int(owner_id))
    return view(cur, session)


def get(cur, owner_id: int, session_id: str) -> Dict[str, Any]:
    return view(cur, _load(cur, owner_id, session_id))


def answer(cur, owner_id: int, session_id: str, position: int, response: Optional[str], *,
           now: Optional[datetime] = None, rng: Optional[random.Random] = None) -> Dict[str, Any]:
    """Grade one response. The first one counts: sending another changes nothing."""
    session = _load(cur, owner_id, session_id, lock=True)
    rows = _rows(cur, session["id"])
    row = next((r for r in rows if r["position"] == position), None)
    if row is None:
        raise ValueError("This session has no such question")
    if row["answered_at"] is not None:
        return view(cur, session)
    if session["status"] != "open":
        raise ValueError("This session is over")
    response = (response or "").strip() or None
    if response is not None:
        if len(response) > MAX_RESPONSE:
            raise ValueError("That answer is too long")
        if row["question"]["type"] == "choice" and response not in row["question"]["choices"]:
            raise ValueError("Pick one of the choices")
    now = now or datetime.now(timezone.utc)
    row.update(response=response, correct=is_correct(row["question"], row["accepted"], response), answered_at=now)
    cur.execute("""UPDATE public.exam_answers SET response=%s, correct=%s, answered_at=%s
                    WHERE session_id=%s AND position=%s""",
                (response, row["correct"], now, str(session["id"]), position))
    if all(r["answered_at"] is not None for r in rows):
        session = _advance(cur, session, rows, now, rng or random.SystemRandom())
    return view(cur, session)


def _advance(cur, session, rows, now, rng) -> Dict[str, Any]:
    """Every question asked so far is answered: move a placement test up a level, or finish."""
    pack = pack_for(cur, session)
    if session["kind"] == "check":
        return _close(cur, session, rows, now, "finished", _score(rows))
    done = list(dict.fromkeys(r["level"] for r in rows))
    graded = [grade_level(pack, pack.level(lv), [r for r in rows if r["level"] == lv]) for lv in done]
    if session["kind"] == "placement" and graded[-1]["passed"]:
        ids = [level.id for level in pack.levels]
        after = ids.index(done[-1]) + 1
        if after < len(ids):
            _ask(cur, session, pack, ids[after], pack.levels[after].draw, rng)
            cur.execute("UPDATE public.exam_sessions SET level=%s WHERE id=%s RETURNING *",
                        (ids[after], str(session["id"])))
            return dict(cur.fetchone())
    return _close(cur, session, rows, now, "finished", {"levels": graded})


def stop(cur, owner_id: int, session_id: str, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """End early. Levels already finished keep their result; the unfinished one gets none."""
    session = _load(cur, owner_id, session_id, lock=True)
    if session["status"] != "open":
        return view(cur, session)
    rows = _rows(cur, session["id"])
    if session["kind"] == "check":
        result = _score([r for r in rows if r["answered_at"] is not None])
    else:
        pack = pack_for(cur, session)
        by_level: Dict[str, List[Dict[str, Any]]] = {}
        for row in rows:
            by_level.setdefault(row["level"], []).append(row)
        result = {"levels": [grade_level(pack, pack.level(lv), group) for lv, group in by_level.items()
                             if all(r["answered_at"] is not None for r in group)]}
    return view(cur, _close(cur, session, rows, now or datetime.now(timezone.utc), "stopped", result))


def _close(cur, session, rows, now, status, result) -> Dict[str, Any]:
    cur.execute("UPDATE public.exam_sessions SET status=%s, finished_at=%s, result=%s WHERE id=%s RETURNING *",
                (status, now, Json(result), str(session["id"])))
    closed = dict(cur.fetchone())
    _record_evidence(cur, closed, rows)
    # A failed statement aborts the transaction, so catching the error alone would still lose the close.
    cur.execute("SAVEPOINT exam_mastery")
    try:
        from . import placement
        placement.apply_exam_close(cur, closed, rows)
    except Exception as exc:  # noqa: BLE001
        cur.execute("ROLLBACK TO SAVEPOINT exam_mastery")
        print(f"[WARN] mastery not updated from exam: {type(exc).__name__}: {exc}")
    cur.execute("RELEASE SAVEPOINT exam_mastery")
    return closed


# ---------------------------------------------------------------- what the results say

def standing(cur, owner_id: int, pack: Pack) -> Dict[str, Any]:
    """The learner's level, from the latest verdict on each level. Untested stays untested."""
    cur.execute("""SELECT * FROM public.exam_sessions
                    WHERE owner_id = %s AND exam = %s ORDER BY coalesce(finished_at, started_at) DESC""",
                (int(owner_id), pack.id))
    sessions = [dict(r) for r in cur.fetchall()]
    latest: Dict[str, Dict[str, Any]] = {}
    for session in sessions:
        for graded in (session["result"] or {}).get("levels", ()):
            latest.setdefault(graded["level"], {**graded, "at": session["finished_at"]})
    level_id = next((lv.id for lv in reversed(pack.levels) if latest.get(lv.id, {}).get("passed")), None)
    opened = next((s for s in sessions if s["status"] == "open"), None)
    ended = [s for s in sessions if s["status"] != "open"]
    return {
        "id": pack.id, "name": pack.name, "node": pack.node, "language": pack.language, "speech": pack.speech,
        "note": pack.note, "author": pack.author, "pass_overall": pack.pass_overall, "pass_skill": pack.pass_skill,
        "level": level_id, "tested": bool(latest),
        "levels": [{"id": lv.id, "name": lv.name, "description": lv.description,
                    "questions": sum(lv.draw.values()), "skills": list(lv.draw), "latest": latest.get(lv.id)}
                   for lv in pack.levels],
        "skills": [{"id": s.id, "name": s.name, "strand": s.strand, "node": s.node, "tested": s.tested}
                   for s in pack.skills],
        "open_session": str(opened["id"]) if opened else None,
        "history": [{"id": str(s["id"]), "kind": s["kind"], "level": s["level"], "skill": s["skill"],
                     "status": s["status"], "finished_at": s["finished_at"], "result": s["result"]}
                    for s in ended[:20]],
    }


def overview(cur, owner_id: int) -> List[Dict[str, Any]]:
    from . import guide_exams

    return [standing(cur, owner_id, pack)
            for pack in [*packs().values(), *guide_exams.load_all(cur, owner_id)]]


# ---------------------------------------------------------------- Dokim

def could_prove(cur, owner_id: int, signals: Iterable[str]) -> bool:
    """Whether exams can send one of ``signals`` though the owner hasn't sat one yet. The provider's row
    appears with the first exam, and a check-in made before it still needs its pending check."""
    if SIGNAL not in signals or not packs():
        return False
    cur.execute("SELECT 1 FROM public.plugin_configs WHERE owner_id = %s AND plugin_id = %s", (int(owner_id), PROVIDER))
    return cur.fetchone() is None


def _register_provider(cur, owner_id: int) -> None:
    """Exams are a Dokim provider like any plugin. ``local`` says there is nothing to sync. An owner who
    turned it off keeps it off."""
    compat = {"compatible": True, "local": True, "signal_types": [SIGNAL], "dokim_sources": [PROVIDER]}
    cur.execute("""INSERT INTO public.plugin_configs
                       (owner_id, plugin_id, enabled, managed_by, dokim_registered, atma_compat, streams)
                   VALUES (%s, %s, TRUE, 'atma', TRUE, %s, ARRAY['sessions'])
                   ON CONFLICT (owner_id, plugin_id) DO NOTHING""", (owner_id, PROVIDER, Json(compat)))


PROOF_QUESTIONS = 5   # fewer than this on a skill is luck


def _proof(pack: Pack, session: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> tuple[bool, set]:
    """Whether the session was passed, and the skills it proves.

    A skill is proven by the pack's pass mark over every question one level asked on it. "I don't know"
    is wrong here, and a skill left unfinished proves nothing, so stopping while ahead doesn't help.
    """
    asked: Dict[tuple, List[Mapping[str, Any]]] = {}
    for row in rows:
        asked.setdefault((row["level"], row["skill"]), []).append(row)
    skills = {skill for (_, skill), group in asked.items()
              if len(group) >= PROOF_QUESTIONS and all(r["answered_at"] is not None for r in group)
              and 100 * sum(bool(r["correct"]) for r in group) >= pack.pass_overall * len(group)}
    if session["kind"] == "check":
        return bool(skills), skills
    return any(level["passed"] for level in (session["result"] or {}).get("levels", ())), skills


def _record_evidence(cur, session: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> None:
    """One record per ended session, passed or not. The Dokim groups accept only ``passed``."""
    tried = [r for r in rows if r.get("response") is not None]
    pack = pack_for(cur, session)
    if not tried or pack.author:
        return
    skills: Dict[str, Dict[str, Any]] = {}
    for row in tried:
        tally = skills.setdefault(row["skill"], {"attempted": 0, "correct": 0})
        tally["attempted"] += 1
        tally["correct"] += bool(row["correct"])
    correct = sum(s["correct"] for s in skills.values())
    passed, proven = _proof(pack, session, rows)
    for skill, tally in skills.items():
        tally["passed"] = skill in proven
    graded = [{"item_id": r["item_id"], "skill": r["skill"], "response": r.get("response"),
               "accepted": r.get("accepted") or [], "correct": r.get("correct")} for r in tried]
    metrics = {"language": pack.language, "exam": pack.id, "revision": session["revision"], "kind": session["kind"],
               "level": session["level"], "attempted": len(tried), "correct": correct, "passed": passed, "skills": skills,
               "started_at": session["started_at"].isoformat(), "grading": "server", "graded_responses": graded,
               "summary": f"{pack.name} {session['kind']}: {correct} of {len(tried)} correct"}
    digest = hashlib.sha256(json.dumps(metrics, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    cur.execute("""INSERT INTO public.plugin_records
                       (owner_id, plugin_id, stream, external_id, record_type, observed_at, ended_at, normalized,
                        content_hash)
                   VALUES (%s,%s,'sessions',%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (owner_id, plugin_id, external_id) DO NOTHING""",
                (session["owner_id"], PROVIDER, f"session:{session['id']}", SIGNAL, session["finished_at"],
                 session["finished_at"], Json(metrics), f"sha256:{digest}"))


def settle(owner_id: int, *, task_id: Optional[int] = None, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """Confirm check-ins an exam already proves, now rather than at the next sweep.

    Called after a session ends and after a check-in. Does nothing without a recent pass, so a
    failed exam, or a check-in waiting for another provider, doesn't use up the check-in's retries.
    """
    from . import dokim_runner, guide_exams
    from .db import db

    now = now or datetime.now(timezone.utc)
    guide_exams.settle(owner_id, task_id=task_id, now=now)
    clauses, params = "", [PROVIDER, SIGNAL, int(owner_id), now - timedelta(hours=48), now]
    if task_id is not None:
        clauses = " AND c.task_id = %s"
        params.append(int(task_id))
    waiting = db.query(
        "SELECT DISTINCT c.task_id FROM public.dokim_checks c "
        "  JOIN public.plugin_records r ON r.owner_id = c.owner_id AND r.plugin_id = %s "
        "   AND r.observed_at BETWEEN c.window_start AND c.window_end "
        "   AND jsonb_path_exists(r.normalized, '$.**.passed ? (@ == true)') "
        " WHERE c.status = 'pending' "
        "   AND c.rule_snapshot::text LIKE '%%' || %s || '%%' "
        "   AND c.owner_id = %s AND r.observed_at BETWEEN %s AND %s" + clauses, tuple(params))
    out = None
    for row in waiting:
        out = dokim_runner.run_dokim_checks(owner_id=int(owner_id), provider_id=PROVIDER, task_id=row["task_id"],
                                            now=now, proactive=False, force_due=True)
    return out
