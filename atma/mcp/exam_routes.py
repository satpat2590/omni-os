"""Level exams on the bridge: ``/api/exams`` (OMNI-320). The engine is ``utils/exams.py``.

Any connection may read results. Sitting an exam needs ``confirm``, which only the owner's own
clients hold: an agent answering for the owner would measure the agent. An agent can offer an exam,
and write one for a subject Atma has none for (``utils/guide_exams.py``).
"""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from bridge_registry import NotFound, Operation, nullable, ref
from utils import connections, exams, guide_exams
from utils.db import db


Slug = Annotated[str, Field(min_length=1, max_length=80)]
Kind = Literal["placement", "level", "check"]
Reason = Annotated[str, Field(max_length=300)]
RequestId = Annotated[str, Field(min_length=1, max_length=180)]


class ExamStart(BaseModel):
    """``POST /api/exams/sessions``. ``level`` for a level exam; ``level`` and ``skill`` for a skill check."""
    model_config = ConfigDict(extra="forbid")
    exam: Annotated[str, Field(min_length=1, max_length=80)]
    kind: Literal["placement", "level", "check"]
    level: Annotated[str, Field(min_length=1, max_length=80)] | None = None
    skill: Annotated[str, Field(min_length=1, max_length=80)] | None = None
    audio: bool = Field(True, description="False when this device has no voice for the language: "
                                          "listening is then left out and reported as not tested.")


class ExamAnswer(BaseModel):
    """One response. ``null`` means "I don't know"."""
    model_config = ConfigDict(extra="forbid")
    position: Annotated[int, Field(ge=1)]
    response: Annotated[str, Field(max_length=exams.MAX_RESPONSE)] | None = None


class ExamOfferBody(BaseModel):
    """``POST /api/exams/offers``."""
    model_config = ConfigDict(extra="forbid")
    exam: Slug
    kind: Kind
    level: Slug | None = None
    skill: Slug | None = None
    reason: Reason = ""
    task_id: int | None = None
    request_id: RequestId | None = None


class ExamOfferReply(BaseModel):
    """``POST /api/exams/offers/{offer_id}/reply``."""
    model_config = ConfigDict(extra="forbid")
    accept: bool
    audio: bool = True


class NewExam(BaseModel):
    """``POST /api/exams/written``: an exam in the format ``atma/guides/atma-guide/references/WRITING-EXAMS.md`` describes."""
    model_config = ConfigDict(extra="forbid")
    exam: dict[str, Any]
    request_id: RequestId | None = None


def list_exams(credential) -> list[dict[str, Any]]:
    """List level exams (such as Japanese), the owner's tested level, scores per skill and past results.
    Only the owner can sit an exam, in the app. Requires the read permission."""
    with db.cursor() as cur:
        connections.authorize(cur, credential, "read")
        return exams.overview(cur, connections.owner_id())


def _guide(credential, request_id, operation, arguments, act):
    try:
        return connections.command(credential, "manage", request_id, operation, arguments,
                                   lambda cur, identity: act(cur, connections.owner_id(), identity["name"]))
    except exams.Unknown as exc:
        raise NotFound(str(exc)) from exc


def offer_exam(credential, request_id: RequestId, exam: Slug, kind: Kind, level: Slug | None = None,
               skill: Slug | None = None, reason: Reason = "", task_id: int | None = None) -> dict[str, Any]:
    """Offer the owner an exam. It opens in their Atma app, where they say yes or no and answer the
    questions; you never ask or grade them. Get exam, level and skill IDs from atma_list_exams.
    kind is placement (find their level), level (name the level) or check (ten questions; name the level
    and skill). Give a one-sentence reason, and the task_id it is for. For an exam you wrote,
    self_verifies says whether a pass will count for that task: it must be filed under a mental node
    (atma_reclassify_task). Read the answer and the result with atma_list_exam_offers."""
    fields = dict(exam=exam, kind=kind, level=level, skill=skill, reason=reason, task_id=task_id)
    return _guide(credential, request_id, "offer_exam", fields,
                  lambda cur, owner, author: guide_exams.offer(cur, owner, author, exam, kind, level=level,
                                                               skill=skill, reason=reason, task_id=task_id))


def write_exam(credential, request_id: RequestId, exam: dict[str, Any]) -> dict[str, Any]:
    """Write an exam for a subject atma_list_exams has none for, then offer it. The owner sees that you
    wrote it and that nobody has reviewed it. exam is:
    {"id": "amharic", "name": "Amharic", "language": "am", "node": "mental/languages",
     "skills": [{"id": "greetings", "name": "Greetings", "node": "mental/languages"}],
     "levels": [{"id": "level-1", "name": "First words", "description": "...", "draw": {"greetings": 10}}],
     "bank": {"level-1": {"greetings": [{"instruction": "Choose the meaning.", "target": true,
       "choices": [{"q": "ሰላም", "a": ["Hello", "Water", "House", "Thank you"], "why": "..."}]}]}}}
    The right answer comes first; Atma shuffles them. A level asks at least 10 questions in
    all, and the bank holds twice what each skill draws. node is the closest existing Soul Tree node. Writing the same id again
    makes a new revision. Problems come back as a list: fix them all and send it again."""
    return _guide(credential, request_id, "write_exam", {"exam": exam},
                  lambda cur, owner, author: guide_exams.write(cur, owner, author, exam))


def list_offers(credential) -> list[dict[str, Any]]:
    """List recent exam offers: open, accepted, declined, replaced or expired, with the scores of each exam
    the owner sat."""
    with db.cursor() as cur:
        connections.authorize(cur, credential, "read")
        return guide_exams.offers(cur, connections.owner_id())


def reply_to_offer(credential, offer_id, accept, audio=True):
    return _owner(credential, lambda cur, owner: guide_exams.reply(cur, owner, offer_id, accept, audio=audio))


def settle(task_id=None) -> None:
    """Best effort: the exam or check-in is already saved, and the next Dokim sweep tries again."""
    try:
        exams.settle(connections.owner_id(), task_id=task_id)
    except Exception as exc:  # noqa: BLE001
        print(f"[WARN] exam evidence not matched yet: {type(exc).__name__}")


def _owner(credential, act):
    try:
        with db.cursor() as cur:
            connections.authorize(cur, credential, "confirm")
            return act(cur, connections.owner_id())
    except exams.Unknown as exc:
        raise NotFound(str(exc)) from exc


def _sit(credential, act):
    session = _owner(credential, act)
    if session["status"] != "open":
        settle()
    return session


def start_exam(credential, exam, kind, level=None, skill=None, audio=True):
    return _sit(credential, lambda cur, owner: exams.start(cur, owner, exam, kind, level=level, skill=skill,
                                                           audio=audio))


def get_session(credential, session_id):
    try:
        with db.cursor() as cur:
            connections.authorize(cur, credential, "confirm")
            return exams.get(cur, connections.owner_id(), session_id)
    except exams.Unknown as exc:
        raise NotFound(str(exc)) from exc


def answer_question(credential, session_id, position, response=None):
    return _sit(credential, lambda cur, owner: exams.answer(cur, owner, session_id, position, response))


def stop_exam(credential, session_id):
    return _sit(credential, lambda cur, owner: exams.stop(cur, owner, session_id))


_TEXT = {"type": "string"}
_COUNT = {"type": "integer", "minimum": 0}
_TIME = {"type": "string", "format": "date-time"}
_KIND = {"type": "string", "enum": list(exams.KINDS)}


def _object(properties, optional=()):
    return {"type": "object", "properties": properties, "required": [k for k in properties if k not in optional]}


def _list(schema):
    return {"type": "array", "items": schema}


_TALLY = _object({"correct": _COUNT, "total": _COUNT})
_SCORES = {"correct": _COUNT, "total": _COUNT, "skills": {"type": "object", "additionalProperties": _TALLY}}

EXAM_RESPONSE_SCHEMAS = {
    "ExamLevelResult": _object({"level": _TEXT, **_SCORES, "passed": {"type": "boolean"},
                                "not_tested": _list(_TEXT), "at": _TIME}, optional=("at",)),
    "ExamResult": {**_object({"levels": _list(ref("ExamLevelResult")), **_SCORES}, optional=("levels", *_SCORES)),
                   "description": "`levels` for a placement test or level exam, a score for a skill check."},
    "ExamQuestion": _object({
        "position": {"type": "integer"}, "level": _TEXT, "skill": _TEXT,
        "type": {"type": "string", "enum": ["typed", "choice"]}, "instruction": _TEXT, "prompt": _TEXT,
        "prompt_target": {"type": "boolean", "description": "The prompt is in the language being tested."},
        "choices_target": {"type": "boolean"}, "hint": _TEXT, "passage": _TEXT,
        "say": {"type": "string", "description": "Speak this aloud; don't show it before it is answered."},
        "choices": _list(_TEXT), "answered": {"type": "boolean"},
        "response": nullable(_TEXT), "correct": {"type": "boolean"}, "answer": _TEXT,
        "why": {"type": "string", "description": "Why the answer is right. Sent only with the answer."},
    }, optional=("choices_target", "hint", "passage", "say", "choices", "response", "correct", "answer",
                 "why")),
    "ExamSession": _object({
        "id": {"type": "string", "format": "uuid"}, "exam": _TEXT, "kind": _KIND, "level": _TEXT,
        "skill": nullable(_TEXT), "status": {"type": "string", "enum": ["open", "finished", "stopped"]},
        "started_at": _TIME, "finished_at": nullable(_TIME), "result": nullable(ref("ExamResult")),
        "questions": _list(ref("ExamQuestion"))}),
    "ExamLevel": _object({"id": _TEXT, "name": _TEXT, "description": _TEXT, "questions": _COUNT,
                          "skills": _list(_TEXT), "latest": nullable(ref("ExamLevelResult"))}),
    "ExamSkill": _object({"id": _TEXT, "name": _TEXT, "strand": {"type": "string", "enum": list(exams.STRANDS)},
                          "node": _TEXT, "tested": {"type": "boolean"}}),
    "ExamHistoryEntry": _object({
        "id": {"type": "string", "format": "uuid"}, "kind": _KIND, "level": _TEXT, "skill": nullable(_TEXT),
        "status": _TEXT, "finished_at": _TIME, "result": nullable(ref("ExamResult"))}),
    "Exam": _object({
        "id": _TEXT, "name": _TEXT, "node": _TEXT, "language": _TEXT, "speech": _TEXT, "note": _TEXT,
        "author": {"type": "string", "description": "The guide that wrote it, unreviewed. Empty when it ships with Atma"},
        "pass_overall": _COUNT, "pass_skill": _COUNT,
        "level": {**nullable(_TEXT), "description": "The highest level whose latest result is a pass."},
        "tested": {"type": "boolean"}, "levels": _list(ref("ExamLevel")), "skills": _list(ref("ExamSkill")),
        "open_session": nullable({"type": "string", "format": "uuid"}),
        "history": _list(ref("ExamHistoryEntry"))}),
    "ExamOffer": _object({
        "id": {"type": "string", "format": "uuid"},
        "status": {"type": "string", "enum": ["open", "accepted", "declined", "replaced", "expired"]},
        "from": _TEXT, "reason": _TEXT, "exam": _TEXT, "exam_name": _TEXT,
        "exam_author": {"type": "string", "description": "The guide that wrote the exam, unreviewed, or empty"},
        "kind": _KIND, "level": nullable(_TEXT), "level_name": nullable(_TEXT), "skill": nullable(_TEXT),
        "skill_name": nullable(_TEXT), "questions": _COUNT,
        "self_verifies": {"type": "boolean", "description": "A pass can self-verify the task's check-in. Only for an exam a "
                                                          "guide wrote; Dokim decides for one that ships with Atma"},
        "task_id": nullable({"type": "integer"}),
        "task": nullable(_TEXT), "session_id": nullable({"type": "string", "format": "uuid"}),
        "session_status": nullable(_TEXT), "result": nullable(ref("ExamResult")), "created_at": _TIME,
        "answered_at": nullable(_TIME)}),
    "ExamOfferAnswer": _object({"session": nullable(ref("ExamSession"))}),
    "WrittenExam": _object({"exam": _TEXT, "name": _TEXT, "revision": {"type": "integer"},
                            "levels": _list(_object({"id": _TEXT, "name": _TEXT, "skills": _list(_TEXT)}))}),
}


OPERATIONS = [
    Operation("listExams", "GET", "/api/exams", list_exams,
              "Level exams, the owner's level in each, and past results", "read", ["Exam"], tool="atma_list_exams",
              errors=()),
    Operation("listExamOffers", "GET", "/api/exams/offers", list_offers,
              "Exams a guide offered, the owner's answers, and the results", "read", ["ExamOffer"],
              tool="atma_list_exam_offers", errors=()),
    Operation("offerExam", "POST", "/api/exams/offers", offer_exam,
              "Offer the owner an exam. It replaces an offer still waiting", "manage", "ExamOffer",
              tool="atma_offer_exam", status=201, body=ExamOfferBody, invalid="Invalid exam offer", retry=True,
              errors=("400", "404", "422")),
    Operation("replyToExamOffer", "POST", "/api/exams/offers/{offer_id}/reply", reply_to_offer,
              "The owner's yes or no. A yes starts the exam", "confirm", "ExamOfferAnswer", body=ExamOfferReply,
              invalid="Invalid reply", errors=("400", "404", "422")),
    Operation("writeExam", "POST", "/api/exams/written", write_exam,
              "Save an exam a guide wrote for a subject Atma has none for", "manage", "WrittenExam",
              tool="atma_write_exam", status=201, body=NewExam, invalid="Invalid exam", retry=True,
              errors=("400", "422")),
    Operation("startExam", "POST", "/api/exams/sessions", start_exam,
              "Start an exam, or return the same one if it is already open", "confirm", "ExamSession",
              body=ExamStart, invalid="Invalid exam request", errors=("400", "404", "422")),
    Operation("getExamSession", "GET", "/api/exams/sessions/{session_id}", get_session,
              "One exam session, with answers once it is over", "confirm", "ExamSession", errors=("404",)),
    Operation("answerExamQuestion", "POST", "/api/exams/sessions/{session_id}/answers", answer_question,
              "Answer one question. The first response counts; repeating it is safe.", "confirm", "ExamSession",
              body=ExamAnswer, invalid="Invalid exam request", errors=("400", "404", "422")),
    Operation("stopExam", "POST", "/api/exams/sessions/{session_id}/stop", stop_exam,
              "End early; an unfinished level gets no result", "confirm", "ExamSession", errors=("404",)),
]
