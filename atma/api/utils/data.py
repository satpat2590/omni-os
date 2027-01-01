from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import Any, Dict, List, Literal, Optional
from datetime import date, datetime
from uuid import UUID
import zoneinfo
from . import dokim_rules
from .routines import Routine


######## Data definition for the /api/tasks endpoints pertaining to Tasks table
class TaskCreate(BaseModel):
    # Dharma kind. None/"auto": Odin decides growth or errand, and schedule words ("3x a week")
    # make a routine. "task"/"routine": growth, never an errand. "errand": no Soul Tree, no points.
    kind: Optional[Literal["auto", "task", "routine", "errand"]] = None
    routine: Optional[Routine] = None
    tag_id: Optional[int] = None
    title: str
    description: Optional[str] = None
    category: Optional[str] = None
    priority: int = 3
    scheduled_on: Optional[date] = None
    due_date: Optional[datetime] = None
    is_recurring: bool = False
    recurrence_pattern: Optional[str] = None
    assigned_to: Optional[str] = None    # user name
    created_by: Optional[str] = None     # user name of creator
    verification: Optional[Dict[str, Any]] = None

    @field_validator('due_date')
    @classmethod
    def ensure_timezone(cls, v):
        if v and isinstance(v, datetime) and v.tzinfo is None:
            eastern = zoneinfo.ZoneInfo("America/New_York")
            return v.replace(tzinfo=eastern)
        return v

    @field_validator('verification')
    @classmethod
    def validate_verification(cls, v):
        return dokim_rules.validate_task_verification(v)

class TagMove(BaseModel):
    parent_tag_id: Optional[int]


class TaskResponse(BaseModel):
    progress: Optional[dict] = None
    routine: Optional[Routine] = None
    classification: Optional[dict] = None
    kind: Optional[str] = None
    id: int
    title: str
    description: Optional[str]
    category: Optional[str]
    priority: Optional[int]
    scheduled_on: Optional[date] = None
    due_date: Optional[datetime]
    is_recurring: Optional[bool]
    recurrence_pattern: Optional[str]
    is_active: bool
    created_at: datetime
    needs_completion: Optional[bool] = None
    last_completed: Optional[datetime] = None
    assigned_to: Optional[int] = None
    assigned_to_name: Optional[str] = None
    created_by: Optional[int] = None
    created_by_name: Optional[str] = None
    verification: Optional[Dict[str, Any]] = None
    verification_version: Optional[int] = None

class TaskRemainderResponse(TaskResponse):
    time_remaining: Optional[int] = None

class TaskUpdate(BaseModel):
    kind: Optional[Literal["task", "routine", "errand"]] = None
    routine: Optional[Routine] = None
    tag_id: Optional[int] = None
    title: Optional[str] = None
    description: Optional[str] = None
    category: Optional[str] = None
    priority: Optional[int] = None
    scheduled_on: Optional[date] = None
    due_date: Optional[datetime] = None
    is_recurring: Optional[bool] = None
    recurrence_pattern: Optional[str] = None
    is_active: Optional[bool] = None
    assigned_to: Optional[str] = None    # user name to reassign to
    verification: Optional[Dict[str, Any]] = None

    @field_validator('due_date')
    @classmethod
    def ensure_timezone(cls, v):
        if v and isinstance(v, datetime) and v.tzinfo is None:
            eastern = zoneinfo.ZoneInfo("America/New_York")
            return v.replace(tzinfo=eastern)
        return v

    @field_validator('verification')
    @classmethod
    def validate_verification(cls, v):
        return dokim_rules.validate_task_verification(v)
    

######## Data definition for the /completed tasks endpoints retrieving all finished tasks

class CompletionEvidence(BaseModel):
    """Proof offered with a check-in (stored as an evidence row, migrations 010 and 012).

    source names the instrument or service the proof came from (whoop, apple_health, strava, photo),
    not the agent that relays it. external_id is that service's ID for the observed thing (the
    workout ID): the same (source, external_id) is recorded once, so a retry, replay or second agent
    reporting the same workout cannot complete the task again.
    """
    model_config = ConfigDict(extra="forbid")
    kind: Literal["file", "image", "audio", "video", "text", "telemetry"] = "telemetry"
    source: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9][a-z0-9_.:-]*$")
    external_id: Optional[str] = Field(default=None, min_length=1, max_length=200)
    summary: Optional[str] = Field(default=None, max_length=500)
    uri: Optional[str] = Field(default=None, max_length=2000)
    content_hash: Optional[str] = Field(default=None, max_length=200)
    mime: Optional[str] = Field(default=None, max_length=200)
    meta: Dict = Field(default_factory=dict)


class CompletionData(BaseModel):
    notes: Optional[str] = ""
    quality: Optional[int] = 3
    evidence: Optional[CompletionEvidence] = None

class CompletionResponse(BaseModel):
    check_in: Optional[dict] = None
    id: int
    task_id: int
    task_title: str
    task_category: str
    completed_at: datetime
    notes: Optional[str]
    was_late: Optional[bool]
    quality: Optional[int] = None
    time_spent_minutes: Optional[int]
    points: int
    credit_state: str = "unverified"
    source: str = "self_report"
    connection_id: Optional[UUID] = None
    connection_name: Optional[str] = None
    verdict: Optional[str] = None      # Dokim's latest: accepted, rejected or needs_owner
    rationale: Optional[str] = None

class CompletionUpdate(BaseModel):
    notes: str


class CompletionActionResponse(BaseModel):
    message: str
    task_id: int
    completed_at: datetime
    points_earned: int
    is_recurring: bool
    next_due: Optional[datetime] = None
    completion_id: Optional[int] = None
    credit_state: Optional[str] = None
    evidence_id: Optional[UUID] = None


class DomainSummaryTotals(BaseModel):
    active_tasks: int
    overdue_tasks: int
    due_soon_tasks: int
    recurring_tasks: int
    # Point-earning completions only (stored task_completions.points > 0).
    # Zero, missing, and negative points do not count.
    completed_tasks: int
    verified_completions: int = 0
    total_points: int
    verified_points: int = 0
    self_verified_points: int = 0
    unverified_points: int = 0


class DomainSummaryItem(BaseModel):
    category: str
    active_tasks: int
    overdue_tasks: int
    due_soon_tasks: int
    recurring_tasks: int
    # Point-earning completions only (stored task_completions.points > 0).
    completed_tasks: int
    verified_completions: int = 0
    # Not always whole: a check-in on a task in two categories is shared equally.
    total_points: float
    verified_points: float = 0
    self_verified_points: float = 0
    unverified_points: float = 0
    last_completed_at: Optional[datetime] = None


class DomainSummaryResponse(BaseModel):
    generated_at: datetime
    due_soon_window_hours: int
    totals: DomainSummaryTotals
    domains: List[DomainSummaryItem]
    recent_completions: List[CompletionResponse]


class MaintenanceSnapshotResponse(BaseModel):
    generated_at: datetime
    due_soon_window_hours: int
    stale_after_days: int
    # completed_tasks and verified_completions count stored points > 0 only.
    counts: Dict[str, int]
    active_by_category: Dict[str, int]
    overdue_by_category: Dict[str, int]
    due_soon_by_category: Dict[str, int]
    points_by_category: Dict[str, float]
    verified_points_by_category: Dict[str, float] = Field(default_factory=dict)
    self_verified_points_by_category: Dict[str, float] = Field(default_factory=dict)
    unverified_points_by_category: Dict[str, float] = Field(default_factory=dict)
    overdue_tasks: List[TaskRemainderResponse]
    due_soon_tasks: List[TaskRemainderResponse]
    untagged_active_tasks: List[TaskRemainderResponse]
    stale_active_tasks: List[TaskRemainderResponse]
    recent_completions: List[CompletionResponse]


class SubtreeRuleCreate(BaseModel):
    subtree_slug: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=120)
    rule: Dict[str, Any]
    enabled: bool = True
    priority: int = 100

    @field_validator("subtree_slug")
    @classmethod
    def normalize_slug(cls, v):
        return dokim_rules.normalize_subtree_slug(v)

    @field_validator("rule")
    @classmethod
    def validate_rule(cls, v):
        return dokim_rules.validate_verification_rule(v)


class ProviderPrecedenceCreate(BaseModel):
    subtree_slug: str = "*"
    record_type: str = "*"
    providers: List[str] = Field(min_length=1)
    mode: str = "fallback"
    enabled: bool = True


class DokimRunRequest(BaseModel):
    provider_id: Optional[str] = None
    task_id: Optional[int] = None
    proactive: bool = True
    dry_run: bool = False
    force_due: bool = False


class TaskVerificationUpdate(BaseModel):
    verification: Optional[Dict[str, Any]] = None

    @field_validator("verification")
    @classmethod
    def validate_verification(cls, v):
        return dokim_rules.validate_task_verification(v)
