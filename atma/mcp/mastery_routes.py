"""Mastery, placement and Japanese evidence on the bridge (OMNI-176)."""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from bridge_registry import NotFound, Operation
from utils import agent_quiz, connections, japanese_evidence, mastery, mastery_quiz, placement
from utils.db import db

NodeId = Annotated[str, Field(min_length=1, max_length=180)]
RequestId = Annotated[str, Field(min_length=1, max_length=180)]


class EvidenceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Annotated[str, Field(min_length=1, max_length=40)]
    payload: dict[str, Any]
    request_id: RequestId | None = None


class QuizStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    objective_id: Annotated[str, Field(min_length=1, max_length=80)]
    modality: Annotated[str, Field(min_length=1, max_length=40)] | None = None


class QuizAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    position: Annotated[int, Field(ge=1)]
    response: Annotated[str, Field(max_length=200)] | None = None
    hinted: bool = False


class PlacementBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subtree: NodeId = "mental/languages/japanese"
    session_id: str | None = None


class AgentQuizStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node_id: NodeId
    questions: list[dict[str, Any]]
    authorized: bool = False


class AgentQuizAnswers(BaseModel):
    model_config = ConfigDict(extra="forbid")
    responses: list[dict[str, Any]]


class PromoteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approve: bool = True


def _owner_read(credential, act):
    with db.cursor() as cur:
        connections.authorize(cur, credential, "read")
        return act(cur, connections.owner_id())


def _owner_confirm(credential, act):
    try:
        with db.cursor() as cur:
            connections.authorize(cur, credential, "confirm")
            return act(cur, connections.owner_id())
    except (mastery_quiz.Unknown, LookupError) as exc:
        raise NotFound(str(exc)) from exc


def list_mastery(credential, subtree: str = "mental/languages/japanese") -> dict[str, Any]:
    """Mastery and accumulating progress for a subtree. Requires read."""
    return _owner_read(credential, lambda cur, owner: mastery.overview(cur, owner, subtree))


def get_mastery_node(credential, node_id: str) -> dict[str, Any]:
    """One node's progress mode, projection and unlocks. Requires read."""
    def act(cur, owner):
        return {
            "node_id": node_id,
            "progress_mode": mastery.node_progress_mode(node_id),
            "projection": mastery.projection(cur, owner, node_id),
            "unlocks": mastery.node_unlocks(cur, owner, node_id),
        }
    return _owner_read(credential, act)


def ingest_evidence(credential, provider: str, payload: dict[str, Any], request_id: str | None = None) -> dict[str, Any]:
    """Ingest Japanese study or immersion evidence. Scores are graded on the server."""
    def act(cur, identity):
        del identity
        return japanese_evidence.ingest(cur, connections.owner_id(), provider, payload)
    if not request_id:
        key = "anon"
        if isinstance(payload, dict):
            key = payload.get("external_id") or payload.get("session_id") or "anon"
        request_id = f"evidence:{provider}:{key}"
    return connections.command(credential, "manage", request_id, "ingest_mastery_evidence",
                               {"provider": provider, "payload": payload}, act)


def start_quiz(credential, objective_id: str, modality: str | None = None) -> dict[str, Any]:
    """Start a timed local mastery quiz. Only the owner can sit it."""
    return _owner_confirm(credential, lambda cur, owner: mastery_quiz.start(cur, owner, objective_id, modality=modality))


def answer_quiz(credential, session_id: str, position: int, response: str | None = None,
                hinted: bool = False) -> dict[str, Any]:
    return _owner_confirm(credential, lambda cur, owner: mastery_quiz.answer(
        cur, owner, session_id, position, response, hinted=hinted))


def get_quiz(credential, session_id: str) -> dict[str, Any]:
    return _owner_confirm(credential, lambda cur, owner: mastery_quiz.view(
        cur, mastery_quiz._load(cur, owner, session_id)))


def placement_status(credential, subtree: str = "mental/languages/japanese") -> dict[str, Any]:
    """Whether the owner opted out of placement, and current mastery by node."""
    return _owner_read(credential, lambda cur, owner: placement.status(cur, owner, subtree))


def placement_opt_out(credential, subtree: str = "mental/languages/japanese",
                      session_id: str | None = None) -> dict[str, Any]:
    """Opt out of placement for a subtree the owner already knows."""
    del session_id
    return _owner_confirm(credential, lambda cur, owner: placement.opt_out(cur, owner, subtree))


def placement_allocate(credential, subtree: str = "mental/languages/japanese",
                       session_id: str | None = None) -> dict[str, Any]:
    """Allocate mastery from a finished placement exam by question-to-tag mapping."""
    def act(cur, owner):
        if not session_id:
            raise ValueError("session_id is required")
        return placement.allocate_from_session(cur, owner, session_id)
    return _owner_confirm(credential, act)


def start_agent_quiz(credential, node_id: str, questions: list[dict[str, Any]],
                     authorized: bool = False) -> dict[str, Any]:
    """Fallback quiz when the node has no fixed exam pack. Needs recorder authorization."""
    def act(cur, owner):
        ident = connections.authorize(cur, credential, "confirm")
        try:
            return agent_quiz.start(cur, owner, node_id, questions, recorder=ident["name"], authorized=authorized)
        except agent_quiz.Forbidden as exc:
            raise ValueError(str(exc)) from exc
    return _owner_confirm(credential, act)


def finish_agent_quiz(credential, session_id: str, responses: list[dict[str, Any]]) -> dict[str, Any]:
    return _owner_confirm(credential, lambda cur, owner: agent_quiz.answer_all(cur, owner, session_id, responses))


def promote_agent_quiz(credential, promotion_id: int, approve: bool = True) -> dict[str, Any]:
    def act(cur, owner):
        ident = connections.authorize(cur, credential, "manage")
        return agent_quiz.promote(cur, owner, promotion_id, reviewer=ident["name"], approve=approve)
    with db.cursor() as cur:
        connections.authorize(cur, credential, "manage")
        return act(cur, connections.owner_id())


class MasteryQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subtree: str = "mental/languages/japanese"


class NodeQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node_id: str


_TEXT = {"type": "string"}
MASTERY_RESPONSE_SCHEMAS = {
    "MasteryOverview": {"type": "object", "additionalProperties": True},
    "MasteryNode": {"type": "object", "additionalProperties": True},
    "MasteryQuiz": {"type": "object", "additionalProperties": True},
    "PlacementStatus": {"type": "object", "additionalProperties": True},
    "EvidenceReceipt": {"type": "object", "additionalProperties": True},
    "AgentQuiz": {"type": "object", "additionalProperties": True},
    "AgentPromotion": {"type": "object", "additionalProperties": True},
}

OPERATIONS = [
    Operation("listMastery", "GET", "/api/mastery", list_mastery,
              "Mastery and accumulating progress for a subtree", "read", "MasteryOverview",
              tool="atma_list_mastery", query=MasteryQuery, errors=()),
    Operation("getMasteryNode", "GET", "/api/mastery/node", get_mastery_node,
              "One node's progress mode, projection and unlocks", "read", "MasteryNode",
              tool="atma_get_mastery_node", query=NodeQuery, errors=("404",)),
    Operation("ingestMasteryEvidence", "POST", "/api/mastery/evidence", ingest_evidence,
              "Ingest Japanese study or immersion evidence", "manage", "EvidenceReceipt",
              tool="atma_ingest_mastery_evidence", status=201, body=EvidenceIn,
              invalid="Invalid evidence", retry=True, errors=("400", "422")),
    Operation("startMasteryQuiz", "POST", "/api/mastery/quizzes", start_quiz,
              "Start a timed local mastery quiz", "confirm", "MasteryQuiz",
              body=QuizStart, invalid="Invalid quiz", errors=("400", "422")),
    Operation("getMasteryQuiz", "GET", "/api/mastery/quizzes/{session_id}", get_quiz,
              "One mastery quiz session", "confirm", "MasteryQuiz", errors=("404",)),
    Operation("answerMasteryQuiz", "POST", "/api/mastery/quizzes/{session_id}/answers", answer_quiz,
              "Answer one mastery quiz question; the server grades the first response", "confirm",
              "MasteryQuiz", body=QuizAnswer, invalid="Invalid quiz answer", errors=("400", "404", "422")),
    Operation("placementStatus", "GET", "/api/mastery/placement", placement_status,
              "Placement opt-out and mastery for a subtree", "read", "PlacementStatus",
              tool="atma_placement_status", query=MasteryQuery, errors=()),
    Operation("placementOptOut", "POST", "/api/mastery/placement/opt-out", placement_opt_out,
              "Opt out of placement for a subtree the owner already knows", "confirm", "PlacementStatus",
              body=PlacementBody, invalid="Invalid placement request", errors=("400", "422")),
    Operation("placementAllocate", "POST", "/api/mastery/placement/allocate", placement_allocate,
              "Allocate mastery from a finished placement exam", "confirm", "PlacementStatus",
              body=PlacementBody, invalid="Invalid placement request", errors=("400", "422")),
    Operation("startAgentQuiz", "POST", "/api/mastery/agent-quizzes", start_agent_quiz,
              "Fallback agent-asked quiz when a node has no fixed exam pack", "confirm", "AgentQuiz",
              body=AgentQuizStart, invalid="Invalid agent quiz", errors=("400", "422")),
    Operation("finishAgentQuiz", "POST", "/api/mastery/agent-quizzes/{session_id}/finish", finish_agent_quiz,
              "Grade an agent-asked quiz on the server", "confirm", "AgentQuiz",
              body=AgentQuizAnswers, invalid="Invalid agent quiz", errors=("400", "404", "422")),
    Operation("promoteAgentQuiz", "POST", "/api/mastery/agent-quizzes/promotions/{promotion_id:int}",
              promote_agent_quiz, "Promote a reviewed agent quiz into a fixed pack", "manage",
              "AgentPromotion", tool="atma_promote_agent_quiz", body=PromoteBody,
              invalid="Invalid promotion", errors=("400", "404", "422")),
]
