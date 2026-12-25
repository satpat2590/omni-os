"""Level exams on the bridge: ``/api/exams`` (OMNI-320). The engine is ``utils/exams.py``.

Any connection may read results. Sitting an exam needs ``confirm``, which only the owner's own
clients hold: an agent answering for the owner would measure the agent.
"""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from bridge_registry import NotFound, Operation, nullable, ref
from utils import connections, exams
from utils.db import db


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


def list_exams(credential) -> list[dict[str, Any]]:
    """List level exams (such as Japanese), the owner's tested level, scores per skill and past results.
    Only the owner can sit an exam, in the app. Requires the read permission."""
    with db.cursor() as cur:
        connections.authorize(cur, credential, "read")
        return exams.overview(cur, connections.owner_id())


def settle(task_id=None) -> None:
    """Best effort: the exam or check-in is already saved, and the next Dokim sweep tries again."""
    try:
        exams.settle(connections.owner_id(), task_id=task_id)
    except Exception as exc:  # noqa: BLE001
        print(f"[WARN] exam evidence not matched yet: {type(exc).__name__}")


def _sit(credential, act):
    try:
        with db.cursor() as cur:
            connections.authorize(cur, credential, "confirm")
            session = act(cur, connections.owner_id())
    except exams.Unknown as exc:
        raise NotFound(str(exc)) from exc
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
        "pass_overall": _COUNT, "pass_skill": _COUNT,
        "level": {**nullable(_TEXT), "description": "The highest level whose latest result is a pass."},
        "tested": {"type": "boolean"}, "levels": _list(ref("ExamLevel")), "skills": _list(ref("ExamSkill")),
        "open_session": nullable({"type": "string", "format": "uuid"}),
        "history": _list(ref("ExamHistoryEntry"))}),
}


OPERATIONS = [
    Operation("listExams", "GET", "/api/exams", list_exams,
              "Level exams, the owner's level in each, and past results", "read", ["Exam"], tool="atma_list_exams",
              errors=()),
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
