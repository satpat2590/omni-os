"""Level exams on the bridge: ``/api/exams`` (OMNI-320). The engine is ``utils/exams.py``.

Any connection may read results. Sitting an exam needs ``confirm``, which only the owner's own
clients hold: an agent answering for the owner would measure the agent.
"""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse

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


EXAM_REQUEST_MODELS = (ExamStart, ExamAnswer)


def list_exams(credential) -> list[dict[str, Any]]:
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
    with db.cursor() as cur:
        connections.authorize(cur, credential, "confirm")
        session = act(cur, connections.owner_id())
    if session["status"] != "open":
        settle()
    return session


def _ref(name):
    return {"$ref": f"#/components/schemas/{name}"}


def _nullable(schema):
    return {"anyOf": [schema, {"type": "null"}]}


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
    "ExamResult": {**_object({"levels": _list(_ref("ExamLevelResult")), **_SCORES}, optional=("levels", *_SCORES)),
                   "description": "`levels` for a placement test or level exam, a score for a skill check."},
    "ExamQuestion": _object({
        "position": {"type": "integer"}, "level": _TEXT, "skill": _TEXT,
        "type": {"type": "string", "enum": ["typed", "choice"]}, "instruction": _TEXT, "prompt": _TEXT,
        "prompt_target": {"type": "boolean", "description": "The prompt is in the language being tested."},
        "choices_target": {"type": "boolean"}, "hint": _TEXT, "passage": _TEXT,
        "say": {"type": "string", "description": "Speak this aloud; don't show it before it is answered."},
        "choices": _list(_TEXT), "answered": {"type": "boolean"},
        "response": _nullable(_TEXT), "correct": {"type": "boolean"}, "answer": _TEXT,
        "why": {"type": "string", "description": "Why the answer is right. Sent only with the answer."},
    }, optional=("choices_target", "hint", "passage", "say", "choices", "response", "correct", "answer",
                 "why")),
    "ExamSession": _object({
        "id": {"type": "string", "format": "uuid"}, "exam": _TEXT, "kind": _KIND, "level": _TEXT,
        "skill": _nullable(_TEXT), "status": {"type": "string", "enum": ["open", "finished", "stopped"]},
        "started_at": _TIME, "finished_at": _nullable(_TIME), "result": _nullable(_ref("ExamResult")),
        "questions": _list(_ref("ExamQuestion"))}),
    "ExamLevel": _object({"id": _TEXT, "name": _TEXT, "description": _TEXT, "questions": _COUNT,
                          "skills": _list(_TEXT), "latest": _nullable(_ref("ExamLevelResult"))}),
    "ExamSkill": _object({"id": _TEXT, "name": _TEXT, "strand": {"type": "string", "enum": list(exams.STRANDS)},
                          "node": _TEXT, "tested": {"type": "boolean"}}),
    "ExamHistoryEntry": _object({
        "id": {"type": "string", "format": "uuid"}, "kind": _KIND, "level": _TEXT, "skill": _nullable(_TEXT),
        "status": _TEXT, "finished_at": _TIME, "result": _nullable(_ref("ExamResult"))}),
    "Exam": _object({
        "id": _TEXT, "name": _TEXT, "node": _TEXT, "language": _TEXT, "speech": _TEXT, "note": _TEXT,
        "pass_overall": _COUNT, "pass_skill": _COUNT,
        "level": {**_nullable(_TEXT), "description": "The highest level whose latest result is a pass."},
        "tested": {"type": "boolean"}, "levels": _list(_ref("ExamLevel")), "skills": _list(_ref("ExamSkill")),
        "open_session": _nullable({"type": "string", "format": "uuid"}),
        "history": _list(_ref("ExamHistoryEntry"))}),
}


def exam_openapi_paths(operation, json_response, body) -> dict[str, Any]:
    session = json_response(_ref("ExamSession"))
    session_id = {"name": "session_id", "in": "path", "required": True, "schema": {"type": "string", "format": "uuid"}}
    return {
        "/api/exams": {"get": operation(
            "listExams", "Level exams, the owner's level in each, and past results", "read",
            json_response(_list(_ref("Exam"))), errors=())},
        "/api/exams/sessions": {"post": operation(
            "startExam", "Start an exam, or return the same one if it is already open", "confirm", session,
            body=body("ExamStart"), errors=("400", "404", "422"))},
        "/api/exams/sessions/{session_id}": {"parameters": [session_id], "get": operation(
            "getExamSession", "One exam session, with answers once it is over", "confirm", session, errors=("404",))},
        "/api/exams/sessions/{session_id}/answers": {"parameters": [session_id], "post": operation(
            "answerExamQuestion", "Answer one question. The first response counts; repeating it is safe.", "confirm",
            session, body=body("ExamAnswer"), errors=("400", "404", "422"))},
        "/api/exams/sessions/{session_id}/stop": {"parameters": [session_id], "post": operation(
            "stopExam", "End early; an unfinished level gets no result", "confirm", session, errors=("404",))},
    }


def make_exam_routes(*, rest, respond, credential, read_body, invalid, not_found) -> list:
    def guarded(call):
        def run():
            try:
                return call()
            except exams.Unknown as exc:
                raise not_found(str(exc))
        return run

    async def parsed(request, model):
        """The validated body, or the error response to send."""
        try:
            return model.model_validate(await read_body(request)), None
        except ValidationError as exc:
            return None, invalid("Invalid exam request", exc)
        except ValueError as exc:
            return None, JSONResponse({"error": str(exc)}, status_code=400)

    async def listing(request: Request):
        return await respond(list_exams, credential(request))

    async def start(request: Request):
        body, error = await parsed(request, ExamStart)
        return error or await respond(guarded(lambda: _sit(credential(request), lambda cur, owner: exams.start(
            cur, owner, body.exam, body.kind, level=body.level, skill=body.skill, audio=body.audio))))

    async def show(request: Request):
        token = credential(request)

        def load():
            with db.cursor() as cur:
                connections.authorize(cur, token, "confirm")
                return exams.get(cur, connections.owner_id(), request.path_params["session_id"])
        return await respond(guarded(load))

    async def answer(request: Request):
        body, error = await parsed(request, ExamAnswer)
        return error or await respond(guarded(lambda: _sit(credential(request), lambda cur, owner: exams.answer(
            cur, owner, request.path_params["session_id"], body.position, body.response))))

    async def stop(request: Request):
        return await respond(guarded(lambda: _sit(credential(request), lambda cur, owner: exams.stop(
            cur, owner, request.path_params["session_id"]))))

    return [
        rest("/api/exams", listing, ["GET"]),
        rest("/api/exams/sessions", start, ["POST"]),
        rest("/api/exams/sessions/{session_id}", show, ["GET"]),
        rest("/api/exams/sessions/{session_id}/answers", answer, ["POST"]),
        rest("/api/exams/sessions/{session_id}/stop", stop, ["POST"]),
    ]
