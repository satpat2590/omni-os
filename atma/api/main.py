 # main.py
"""The legacy FastAPI surface over Dharma: HTTP adapters only. Add nothing here.

The bridge (``atma/mcp/local_server.py``) is Atma's HTTP API. This stays only for installs that still
run it, or ``atma_remote_server.py``, which calls it. What it can do that the bridge can't: set a
task's category, priority, due date or assignee, and let a named agent act as its own user.

The domain logic is in ``utils/dharma.py`` and ``utils/skill_tree.py``. Import it from there, not
from here: importing this module builds an app and loads ``.env``.
"""
import os
import asyncio
from datetime import datetime, timezone
from typing import Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from dotenv import load_dotenv
from utils.auth import AgentPrincipal, principal_scope, require_read_agent, require_write_agent, user_for_agent
from utils.data import (
    CompletionActionResponse,
    CompletionData,
    CompletionResponse,
    CompletionUpdate,
    DokimRunRequest,
    DomainSummaryResponse,
    MaintenanceSnapshotResponse,
    SubtreeRuleCreate,
    ProviderPrecedenceCreate,
    TagMove,
    TaskCreate,
    TaskRemainderResponse,
    TaskResponse,
    TaskUpdate,
    TaskVerificationUpdate,
)
from utils.db import db
from utils.dharma import (
    DEFAULT_DUE_SOON_HOURS,
    DEFAULT_STALE_DAYS,
    CreditFilter,
    DharmaError,
    _resolve_user_id,
    _resolve_user_name,
    build_domain_summary_payload,
    build_maintenance_snapshot_payload,
    classify_active_tasks,
    complete_task_record,
    delete_task,
    due_sort_key,
    fetch_completion_rows,
    fetch_tasks,
    filter_tasks_by_category,
    transform_completion_rows,
    with_time_remaining,
)
from utils.skill_tree import build_skill_tree_node_detail, build_skill_tree_payload
from utils.tags import auto_tag_task
from utils import dokim, dokim_precedence, dokim_runner, governance

# Set up the FastAPI backend. Use uvicorn as your web server (preferably)
app = FastAPI()

load_dotenv()

DEFAULT_CORS_ORIGINS = ("http://localhost:3000", "http://localhost:5173")


def cors_origins() -> List[str]:
    """Allowed CORS origins: loopback defaults plus comma-separated ATMA_CORS_ORIGINS."""
    origins = list(DEFAULT_CORS_ORIGINS)
    for raw in os.getenv("ATMA_CORS_ORIGINS", "").split(","):
        origin = raw.strip()
        if origin and origin not in origins:
            origins.append(origin)
    return origins


# CORS for your frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins(),
    allow_methods=["*"],
    allow_headers=["*"],
)


def _declared_query_names(dependant) -> set:
    """Query parameter names a route and its dependencies actually read."""
    names = set()
    for field in getattr(dependant, "query_params", ()):
        names.add(getattr(field, "alias", None) or field.name)
    for child in getattr(dependant, "dependencies", ()):
        names.update(_declared_query_names(child))
    return names


class StrictQueryRoute(APIRoute):
    """Refuse query parameters the handler does not declare.

    FastAPI otherwise ignores them, so a caller can believe a filter ran.
    The body matches FastAPI's own validation error: ``{"detail": [...]}``.
    """

    def get_route_handler(self):
        original = super().get_route_handler()

        async def strict_query(request: Request):
            allowed = _declared_query_names(self.dependant)
            unknown = [key for key in request.query_params.keys() if key not in allowed]
            if unknown:
                return JSONResponse(
                    status_code=422,
                    content={
                        "detail": [
                            {
                                "type": "extra_forbidden",
                                "loc": ["query", name],
                                "msg": f"Unrecognized query parameter: {name}",
                                "input": request.query_params.get(name),
                            }
                            for name in unknown
                        ]
                    },
                )
            return await original(request)

        return strict_query


app.router.route_class = StrictQueryRoute


def _principal_tasks(agent: AgentPrincipal, *, active_only: bool = True) -> List[Dict]:
    """Tasks in the authenticated principal's ownership scope.

    Owner principals also see unassigned legacy rows; named agents see only their own assignments.
    """
    user_id, is_owner = principal_scope(agent)
    if is_owner:
        return fetch_tasks(active_only=active_only, owner_id=user_id)
    return fetch_tasks(active_only=active_only, assigned_to=agent.name)


def _completion_owned_by(completion_id: int, agent: AgentPrincipal) -> Dict:
    """Load a completion and enforce that it belongs to the principal's ownership scope.

    Raises 404 for a missing completion or one owned by someone else, so a caller learns nothing
    about another owner's rows.
    """
    user_id, is_owner = principal_scope(agent)
    if user_id is None:
        raise HTTPException(status_code=404, detail="Completion not found")
    if is_owner:
        rows = db.query(
            "SELECT c.id, c.task_id FROM task_completions c JOIN tasks t ON t.id = c.task_id"
            " WHERE c.id = %s AND (t.assigned_to = %s OR t.assigned_to IS NULL)",
            (completion_id, user_id),
        )
    else:
        rows = db.query(
            "SELECT c.id, c.task_id FROM task_completions c JOIN tasks t ON t.id = c.task_id"
            " WHERE c.id = %s AND t.assigned_to = %s",
            (completion_id, user_id),
        )
    if not rows:
        raise HTTPException(status_code=404, detail="Completion not found")
    return rows[0]


def _task_owned_by(task_id: int, agent: AgentPrincipal) -> Dict:
    """Load a task and enforce that it belongs to the principal's ownership scope.

    Same rule as ``_completion_owned_by``: 404 for a missing task or one owned by someone else,
    so a caller learns nothing about another owner's rows. Owner principals may also reach
    unassigned legacy rows. A named agent reaches only rows assigned to its own ``users`` row,
    and a principal with no ``users`` row reaches nothing.
    """
    user_id, is_owner = principal_scope(agent)
    if user_id is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if is_owner:
        rows = db.query(
            "SELECT id FROM tasks WHERE id = %s AND (assigned_to = %s OR assigned_to IS NULL)",
            (task_id, user_id),
        )
    else:
        rows = db.query(
            "SELECT id FROM tasks WHERE id = %s AND assigned_to = %s",
            (task_id, user_id),
        )
    if not rows:
        raise HTTPException(status_code=404, detail="Task not found")
    return rows[0]


def _scoped_completion_history(agent: AgentPrincipal, *, limit: int, offset: int,
                               task_id: Optional[int] = None) -> List[Dict]:
    """Completion history in the principal's ownership scope.

    Owner principals include unassigned legacy rows. A named agent with no ``users`` row sees
    nothing, the same as the agent history route. ``task_id`` keeps only that task's rows.
    """
    user_id, is_owner = principal_scope(agent)
    if user_id is None:
        return []
    rows = fetch_completion_rows(
        limit=limit, offset=offset, owner_id=user_id, include_unassigned=is_owner, task_id=task_id,
    )
    return transform_completion_rows(rows)


def _creation_attribution(task: TaskCreate, agent: AgentPrincipal) -> tuple[Optional[int], Optional[int]]:
    """``(assigned_to, created_by)`` for a new task.

    The owner principal keeps the legacy default: assigned to ``ATMA_OWNER_ID`` unless the body
    names someone, and ``created_by`` only when the body names someone. A named agent is attributed
    to its own ``users`` row. Naming another owner is a 404 and creates nothing, the same answer as
    touching another owner's row.
    """
    user_id, is_owner = principal_scope(agent)
    if is_owner:
        assigned = _resolve_user_id(task.assigned_to) if task.assigned_to else user_id
        creator = _resolve_user_id(task.created_by)
        return assigned, creator
    if user_id is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.assigned_to and _resolve_user_id(task.assigned_to) != user_id:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.created_by and _resolve_user_id(task.created_by) != user_id:
        raise HTTPException(status_code=404, detail="Task not found")
    return user_id, user_id


######## Endpoint implementation for our lovely web server API ###########
@app.get("/")
def read_root():
    return {"message": "Atma API"}

@app.head("/")
async def head_root():
    """
    Handles HEAD requests for the root path.
    This is often used for health checks.
    """
    return  # Returning nothing (or an empty string) is sufficient for HEAD (exquisite dome)


@app.get("/api/agent/me")
async def get_authenticated_agent(agent: AgentPrincipal = Depends(require_read_agent)):
    """Return the authenticated agent principal for integration testing."""
    return {
        "agent": agent.name,
        "scopes": sorted(agent.scopes),
    }


@app.get("/api/tasks", response_model=List[TaskResponse])
async def get_active_tasks(
    assigned_to: Optional[str] = None,
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """
        Retrieve active tasks in the authenticated principal's ownership scope

        :request: Optional `assigned_to` query param (user name)
                  to only return tasks assigned to that user
        :response: A list of TaskResponse objects
    """
    if principal_scope(agent)[1] and assigned_to:
        tasks = fetch_tasks(active_only=True, assigned_to=assigned_to)
    else:
        tasks = _principal_tasks(agent, active_only=True)
    tasks.sort(key=due_sort_key)
    return tasks

@app.get("/api/tasks/remainder", response_model=List[TaskRemainderResponse])
async def get_tasks_with_remainder(category: Optional[str] = None, assigned_to: Optional[str] = None):
    """
    Retrieve all active tasks with calculated time remaining in hours
    """
    now = datetime.now(timezone.utc)
    tasks = filter_tasks_by_category(fetch_tasks(active_only=True, assigned_to=assigned_to), category)
    tasks.sort(key=due_sort_key)
    return [with_time_remaining(task, now) for task in tasks]


@app.get("/api/tasks/overdue", response_model=List[TaskRemainderResponse])
async def get_overdue_tasks(category: Optional[str] = None, assigned_to: Optional[str] = None):
    """Retrieve active tasks with due dates in the past."""
    now = datetime.now(timezone.utc)
    tasks = filter_tasks_by_category(fetch_tasks(active_only=True, assigned_to=assigned_to), category)
    overdue_tasks, _, _ = classify_active_tasks(tasks, DEFAULT_DUE_SOON_HOURS, now)
    return [with_time_remaining(task, now) for task in overdue_tasks]


@app.get("/api/tasks/due-soon", response_model=List[TaskRemainderResponse])
async def get_due_soon_tasks(
    hours: int = Query(DEFAULT_DUE_SOON_HOURS, ge=1, le=168),
    category: Optional[str] = None,
    assigned_to: Optional[str] = None,
):
    """Retrieve active tasks due within the requested number of hours."""
    now = datetime.now(timezone.utc)
    tasks = filter_tasks_by_category(fetch_tasks(active_only=True, assigned_to=assigned_to), category)
    _, due_soon_tasks, _ = classify_active_tasks(tasks, hours, now)
    return [with_time_remaining(task, now) for task in due_soon_tasks]

@app.post("/api/tasks", response_model=TaskResponse)
async def create_task(task: TaskCreate, agent: AgentPrincipal = Depends(require_write_agent)):
    """
        Create a new task using the TaskCreate data definition in /utils/data.py

        A named agent is attributed to its own principal. The owner principal keeps the legacy
        default: assigned to the owner unless the body names someone, and created_by only when
        the body names someone.

        :request: A TaskCreate object
        :response: A TaskResponse object
    """
    assigned, creator = _creation_attribution(task, agent)
    try:
        # Governed capture is the default. ATMA_LEGACY_AUTOTAG=1 restores the old background LLM
        # tagger for a category-only task; it can invent tags, so it is opt-in.
        legacy = os.getenv("ATMA_LEGACY_AUTOTAG") == "1" and os.getenv("ATMA_GOVERNANCE") != "1"
        if not legacy or not task.category or task.routine or task.scheduled_on or task.tag_id is not None:
            result = await asyncio.to_thread(governance.create, task, assigned, creator)
            result["assigned_to_name"] = _resolve_user_name(result.get("assigned_to"))
            result["created_by_name"] = _resolve_user_name(result.get("created_by"))
            return result
        insert_data = {
            "title": task.title,
            "description": task.description,
            "category": task.category,
            "priority": task.priority,
            "due_date": task.due_date.isoformat() if task.due_date else None,
            "is_recurring": task.is_recurring,
            "recurrence_pattern": task.recurrence_pattern
        }

        if assigned is not None:
            insert_data["assigned_to"] = assigned
        if creator is not None:
            insert_data["created_by"] = creator

        response = db.table('tasks').insert(insert_data).execute()

     # Retrieve task ID to place within task_tags table
        task_id = response.data[0]['id']

     # Auto-tag with AI in the background, so task creation returns immediately
        async def _auto_tag_in_background():
            # Auto-tag with AI, but do not fail task creation if tagging is unavailable
            try:
                tags = await auto_tag_task(response.data[0])
                print("\nThe list of leaf-node tag IDs:", tags)
                for tag_id in tags:
                    db.table('task_tags').insert({
                        'task_id': task_id,
                        'tag_id': tag_id
                    }).execute()
            except Exception as tagging_error:
                print(f"[WARN] Auto-tagging failed for task_id={task_id}: {tagging_error}")

        asyncio.create_task(_auto_tag_in_background())

        # Enrich response with user names
        result = response.data[0]
        result["assigned_to_name"] = _resolve_user_name(result.get("assigned_to"))
        result["created_by_name"] = _resolve_user_name(result.get("created_by"))
        return result
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.patch("/api/tags/{tag_id}/parent")
def move_tag(tag_id: int, change: TagMove, agent: AgentPrincipal = Depends(require_write_agent)):
    if agent.name != "atma-agent":
        raise HTTPException(status_code=403, detail="Owner write token required")
    try:
        return governance.move(tag_id, change.parent_tag_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.patch("/api/tasks/{task_id}", response_model=TaskResponse)
async def update_task(
    task_id: int,
    task: TaskUpdate,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """
        Update fields of a task based on the TaskUpdate data definition in /utils/data.py

        :request: A TaskUpdate object
        :response: A TaskResponse object with the new fields of the updated task
    """
    _task_owned_by(task_id, agent)
    try:
     # Populate the JSON request body so that you can update the fields in the row for the task_id.
     # Pydantic v2: model_fields_set records which fields the client explicitly sent,
     # so an explicit `null` is treated as "clear this field" rather than "leave unchanged".
        update_data = {}
        provided = task.model_fields_set
        if "title" in provided:
            update_data["title"] = task.title
        if "description" in provided:
            update_data["description"] = task.description
        if "category" in provided:
            update_data["category"] = task.category
            update_data["classification"] = None  # A manual category supersedes automatic routing.
        if "priority" in provided:
            update_data["priority"] = task.priority
        if "scheduled_on" in provided:
            update_data["scheduled_on"] = task.scheduled_on
        if "due_date" in provided:
            update_data["due_date"] = task.due_date.isoformat() if task.due_date else None
        if "is_recurring" in provided:
            update_data["is_recurring"] = task.is_recurring
        if "recurrence_pattern" in provided:
            update_data["recurrence_pattern"] = task.recurrence_pattern
        if "is_active" in provided:
            update_data["is_active"] = task.is_active
        if "assigned_to" in provided:
            user_id = _resolve_user_id(task.assigned_to) if task.assigned_to else None
            update_data["assigned_to"] = user_id
        
        if "routine" in provided:
            update_data["routine"] = task.routine
        if "kind" in provided and task.kind:
            update_data["kind"] = task.kind
        if "tag_id" in provided:
            update_data["tag_id"] = task.tag_id
        if "verification" in provided:
            update_data["verification"] = task.verification
        result = governance.edit(task_id, update_data, reporter=f"api:{agent.name}")
        if not result:
            raise HTTPException(status_code=404, detail="Task not found")
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/tasks/{task_id}/complete", response_model=CompletionActionResponse)
async def complete_task(
    task_id: int,
    completion_data: Optional[CompletionData] = None,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """Complete a task, log the completion, and advance recurrence if needed."""
    _task_owned_by(task_id, agent)
    try:
        return complete_task_record(task_id, completion_data)
    except DharmaError as refused:
        raise HTTPException(status_code=refused.status_code, detail=refused.detail) from refused
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.patch("/api/tasks/disable/{task_id}", response_model=CompletionActionResponse)
async def disable_task(
    task_id: int,
    completion_data: Optional[CompletionData] = None,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """
    Complete task - log completion and handle recurring tasks
    
    Optional request body:
    {
        "quality": 1-5,
        "notes": "string"
    }
    """
    _task_owned_by(task_id, agent)
    try:
        return complete_task_record(task_id, completion_data)
    except DharmaError as refused:
        raise HTTPException(status_code=refused.status_code, detail=refused.detail) from refused
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    


@app.delete("/api/tasks/{task_id}")
async def hard_delete_task(task_id: int, agent: AgentPrincipal = Depends(require_write_agent)):
    """Permanently delete a task and its removable dependents in one transaction."""
    _task_owned_by(task_id, agent)
    try:
        with db.cursor() as cur:
            if not delete_task(cur, task_id):
                raise HTTPException(status_code=404, detail="Task not found")
        return {"message": "Task and all related records permanently deleted"}
    except HTTPException:
        raise
    except DharmaError as refused:
        raise HTTPException(status_code=refused.status_code, detail=refused.detail) from refused
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    

####################### /api/completed

@app.get("/api/completed", response_model=List[CompletionResponse])
async def get_completed_tasks(
    limit: int = 50,
    offset: int = 0,
    task_id: Optional[int] = Query(None, ge=1),
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Completed tasks in the authenticated principal's ownership scope.

    ``task_id`` keeps one task's history inside that same scope.
    """
    return _scoped_completion_history(agent, limit=limit, offset=offset, task_id=task_id)

@app.patch("/api/completed/{completion_id}")
async def update_completion_notes(
    completion_id: int,
    update: CompletionUpdate,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """Update notes for a completion in the caller's ownership scope."""
    _completion_owned_by(completion_id, agent)
    response = db.table('task_completions').update({
        "notes": update.notes
    }).eq('id', completion_id).execute()
    
    if not response.data:
        raise HTTPException(status_code=404, detail="Completion not found")
    
    return {"message": "Notes updated"}


@app.get("/api/summary/domains", response_model=DomainSummaryResponse)
async def get_domain_summary(
    hours: int = Query(DEFAULT_DUE_SOON_HOURS, ge=1, le=168),
    recent_completion_limit: int = Query(10, ge=1, le=50),
    credit: CreditFilter = Query("all"),
):
    """Return an LLM-friendly breakdown of task and points state by top-level domain."""
    return build_domain_summary_payload(hours, recent_completion_limit, credit=credit)


@app.get("/api/summary/maintenance", response_model=MaintenanceSnapshotResponse)
async def get_maintenance_snapshot(
    hours: int = Query(DEFAULT_DUE_SOON_HOURS, ge=1, le=168),
    stale_days: int = Query(DEFAULT_STALE_DAYS, ge=1, le=90),
    recent_completion_limit: int = Query(10, ge=1, le=50),
    credit: CreditFilter = Query("all"),
):
    """Return a compact operational view for an LLM or MCP wrapper."""
    return build_maintenance_snapshot_payload(hours, stale_days, recent_completion_limit, credit=credit)


######## SKILL TREE VISUALIZATION


@app.get("/api/skill-tree")
async def get_skill_tree(credit: CreditFilter = Query("all")):
    """Get hierarchical skill tree with credit-segmented points"""
    return build_skill_tree_payload(credit=credit)


@app.get("/api/skill-tree/nodes/{tag_id}")
async def get_skill_tree_node(
    tag_id: int,
    credit: CreditFilter = Query("all"),
    limit: int = Query(30, ge=1, le=100),
):
    """Get Soul Tree rollup, active tasks, and recent completions for one tag subtree."""
    detail = build_skill_tree_node_detail(tag_id=tag_id, credit=credit, limit=limit)
    if detail is None:
        raise HTTPException(status_code=404, detail="Tag not found")
    return detail


@app.get("/api/skill-tree/categories/{category}")
async def get_skill_tree_category(
    category: str,
    credit: CreditFilter = Query("all"),
    limit: int = Query(30, ge=1, le=100),
):
    """Get Soul Tree rollup, active tasks, and recent completions for one category domain."""
    detail = build_skill_tree_node_detail(category=category, credit=credit, limit=limit)
    if detail is None:
        raise HTTPException(status_code=404, detail="Category not found")
    return detail


######## Agent-only API surface for Hermes / MCP wrappers

@app.get("/api/agent/tasks", response_model=List[TaskResponse])
async def agent_get_active_tasks(
    category: Optional[str] = None,
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Agent-scoped active task listing. Filters by agent's assigned tasks."""
    tasks = fetch_tasks(active_only=True, assigned_to=user_for_agent(agent.name))
    tasks = filter_tasks_by_category(tasks, category)
    tasks.sort(key=lambda t: t.get("id", 0))
    return tasks


@app.get("/api/agent/tasks/remainder", response_model=List[TaskRemainderResponse])
async def agent_get_tasks_with_remainder(
    category: Optional[str] = None,
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Agent-scoped active tasks with time remaining."""
    now = datetime.now(timezone.utc)
    tasks = fetch_tasks(active_only=True, assigned_to=user_for_agent(agent.name))
    tasks = filter_tasks_by_category(tasks, category)
    tasks.sort(key=due_sort_key)
    return [with_time_remaining(task, now) for task in tasks]


@app.get("/api/agent/tasks/overdue", response_model=List[TaskRemainderResponse])
async def agent_get_overdue_tasks(
    category: Optional[str] = None,
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Agent-scoped overdue task view."""
    now = datetime.now(timezone.utc)
    tasks = fetch_tasks(active_only=True, assigned_to=user_for_agent(agent.name))
    tasks = filter_tasks_by_category(tasks, category)
    overdue_tasks, _, _ = classify_active_tasks(tasks, DEFAULT_DUE_SOON_HOURS, now)
    return [with_time_remaining(task, now) for task in overdue_tasks]


@app.get("/api/agent/tasks/due-soon", response_model=List[TaskRemainderResponse])
async def agent_get_due_soon_tasks(
    hours: int = Query(DEFAULT_DUE_SOON_HOURS, ge=1, le=168),
    category: Optional[str] = None,
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Agent-scoped near-due task view."""
    now = datetime.now(timezone.utc)
    tasks = fetch_tasks(active_only=True, assigned_to=user_for_agent(agent.name))
    tasks = filter_tasks_by_category(tasks, category)
    _, due_soon_tasks, _ = classify_active_tasks(tasks, hours, now)
    return [with_time_remaining(task, now) for task in due_soon_tasks]


@app.post("/api/agent/tasks", response_model=TaskResponse)
async def agent_create_task(
    task: TaskCreate,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """Agent-safe task creation endpoint. Auto-sets created_by to agent's user mapping."""
    if not task.created_by:
        task.created_by = user_for_agent(agent.name)
    if not task.assigned_to:
        task.assigned_to = user_for_agent(agent.name)
    return await create_task(task, agent)


def _agent_owns_task(task_id: int, agent: AgentPrincipal) -> Dict:
    """Load a task and enforce that it is owned by the agent's mapped user."""
    mapped_user = user_for_agent(agent.name)
    resp = db.table("tasks").select("*").eq("id", task_id).execute()
    if not resp.data:
        raise HTTPException(status_code=404, detail="Task not found")
    task_row = resp.data[0]

    # Ownership: the task's assigned user must resolve to the agent's mapped user.
    assigned_id = task_row.get("assigned_to")
    owner_name = _resolve_user_name(assigned_id) if assigned_id else None
    if mapped_user and owner_name and owner_name != mapped_user:
        raise HTTPException(
            status_code=403,
            detail=f"Agent '{agent.name}' may not modify a task owned by '{owner_name}'",
        )
    return task_row


@app.patch("/api/agent/tasks/{task_id}", response_model=TaskResponse)
async def agent_update_task(
    task_id: int,
    task: TaskUpdate,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """Agent-safe task update endpoint."""
    _agent_owns_task(task_id, agent)
    return await update_task(task_id, task, agent)


@app.post("/api/agent/tasks/{task_id}/complete", response_model=CompletionActionResponse)
async def agent_complete_task(
    task_id: int,
    completion_data: Optional[CompletionData] = None,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """Agent-safe task completion endpoint."""
    _agent_owns_task(task_id, agent)
    return await complete_task(task_id, completion_data, agent)


@app.get("/api/agent/completed", response_model=List[CompletionResponse])
async def agent_get_completed_tasks(
    limit: int = 50,
    offset: int = 0,
    task_id: Optional[int] = Query(None, ge=1),
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Agent-safe completed task history endpoint, scoped to the agent's ownership.

    ``task_id`` keeps one task's history inside that same scope.
    """
    return _scoped_completion_history(agent, limit=limit, offset=offset, task_id=task_id)


@app.patch("/api/agent/completed/{completion_id}")
async def agent_update_completion_notes(
    completion_id: int,
    update: CompletionUpdate,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """Agent-safe completion note update endpoint."""
    _completion_owned_by(completion_id, agent)
    return await update_completion_notes(completion_id, update, agent)


@app.get("/api/agent/summary/domains", response_model=DomainSummaryResponse)
async def agent_get_domain_summary(
    hours: int = Query(DEFAULT_DUE_SOON_HOURS, ge=1, le=168),
    recent_completion_limit: int = Query(10, ge=1, le=50),
    credit: CreditFilter = Query("all"),
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Agent-safe domain summary endpoint."""
    return await get_domain_summary(hours=hours, recent_completion_limit=recent_completion_limit, credit=credit)


@app.get("/api/agent/summary/maintenance", response_model=MaintenanceSnapshotResponse)
async def agent_get_maintenance_snapshot(
    hours: int = Query(DEFAULT_DUE_SOON_HOURS, ge=1, le=168),
    stale_days: int = Query(DEFAULT_STALE_DAYS, ge=1, le=90),
    recent_completion_limit: int = Query(10, ge=1, le=50),
    credit: CreditFilter = Query("all"),
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Agent-safe maintenance snapshot endpoint."""
    return await get_maintenance_snapshot(
        hours=hours,
        stale_days=stale_days,
        recent_completion_limit=recent_completion_limit,
        credit=credit,
    )


@app.get("/api/agent/skill-tree")
async def agent_get_skill_tree(
    credit: CreditFilter = Query("all"),
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """Agent-safe skill tree endpoint."""
    return await get_skill_tree(credit=credit)


######## Dokim Verification Engine API (OMNI-126)


def _default_owner_id() -> int:
    return int(os.getenv("ATMA_OWNER_ID", "1"))


@app.get("/api/dokim/providers")
async def api_list_dokim_providers(include_builtins: bool = True):
    """List Dokim verification providers (enabled & registered plugins + built-in verifiers)."""
    return dokim.list_providers(owner_id=_default_owner_id(), include_builtins=include_builtins)


def _dokim_rules_owner(agent: AgentPrincipal) -> int:
    """The ``users`` id whose Dokim subtree rules this principal may read or write.

    A principal with no ``users`` row has none. Callers answer 404 on a write, the same as a
    rule owned by someone else, so the caller learns nothing about other owners.
    """
    user_id, _is_owner = principal_scope(agent)
    if user_id is None:
        raise HTTPException(status_code=404, detail="Dokim subtree rule not found")
    return user_id


@app.get("/api/dokim/rules")
async def api_list_dokim_rules(
    subtree_slug: Optional[str] = None,
    enabled_only: bool = False,
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """List declarative Dokim subtree verification rules in the caller's ownership scope."""
    user_id, _is_owner = principal_scope(agent)
    if user_id is None:
        return []
    try:
        return dokim.list_subtree_rules(
            owner_id=user_id,
            subtree_slug=subtree_slug,
            enabled_only=enabled_only,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/dokim/rules")
async def api_upsert_dokim_rule(
    payload: SubtreeRuleCreate,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """Create or update a Dokim subtree rule owned by the caller's principal."""
    owner_id = _dokim_rules_owner(agent)
    try:
        return dokim.upsert_subtree_rule(
            owner_id=owner_id,
            subtree_slug=payload.subtree_slug,
            name=payload.name,
            rule=payload.rule,
            enabled=payload.enabled,
            priority=payload.priority,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/dokim/rules/{rule_id}")
async def api_delete_dokim_rule(
    rule_id: int,
    agent: AgentPrincipal = Depends(require_write_agent),
):
    """Delete a Dokim subtree rule owned by the caller's principal.

    Another owner's rule is a 404, and the row is left unchanged.
    """
    owner_id = _dokim_rules_owner(agent)
    deleted = dokim.delete_subtree_rule(owner_id=owner_id, rule_id=rule_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Dokim subtree rule not found")
    return {"deleted": True, "id": rule_id}


@app.get("/api/dokim/precedence")
async def api_list_dokim_precedence(
    subtree_slug: Optional[str] = None,
    record_type: Optional[str] = None,
    enabled_only: bool = False,
):
    """List Dokim provider precedence rules."""
    try:
        return dokim_precedence.list_provider_precedence(
            owner_id=_default_owner_id(),
            subtree_slug=subtree_slug,
            record_type=record_type,
            enabled_only=enabled_only,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/dokim/precedence")
async def api_upsert_dokim_precedence(
    payload: ProviderPrecedenceCreate,
    _: AgentPrincipal = Depends(require_write_agent),
):
    """Create or update a Dokim provider precedence rule."""
    try:
        return dokim_precedence.upsert_provider_precedence(
            owner_id=_default_owner_id(),
            subtree_slug=payload.subtree_slug,
            record_type=payload.record_type,
            providers=payload.providers,
            mode=payload.mode,
            enabled=payload.enabled,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/dokim/precedence/{precedence_id}")
async def api_delete_dokim_precedence(
    precedence_id: int,
    _: AgentPrincipal = Depends(require_write_agent),
):
    """Delete a Dokim provider precedence rule."""
    deleted = dokim_precedence.delete_provider_precedence(
        owner_id=_default_owner_id(),
        precedence_id=precedence_id,
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="Dokim provider precedence rule not found")
    return {"deleted": True, "id": precedence_id}


@app.get("/api/dokim/checks")
async def api_list_dokim_checks(
    status: Optional[str] = None,
    task_id: Optional[int] = None,
    provider_id: Optional[str] = None,
    limit: int = Query(50, ge=1, le=500),
):
    """List Dokim corroboration checks, newest first."""
    try:
        return dokim.list_checks(
            owner_id=_default_owner_id(),
            status=status,
            task_id=task_id,
            provider_id=provider_id,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/dokim/run")
async def api_run_dokim_checks(
    payload: Optional[DokimRunRequest] = None,
    _: AgentPrincipal = Depends(require_write_agent),
):
    """Trigger a Dokim check-queue corroboration and optional proactive sweep."""
    req = payload or DokimRunRequest()
    return await asyncio.to_thread(
        dokim_runner.run_dokim_checks,
        db,
        _default_owner_id(),
        provider_id=req.provider_id,
        task_id=req.task_id,
        proactive=req.proactive,
        dry_run=req.dry_run,
        force_due=req.force_due or bool(req.provider_id),
    )


@app.put("/api/tasks/{task_id}/verification", response_model=TaskResponse)
async def api_set_task_verification(
    task_id: int,
    payload: TaskVerificationUpdate,
    _: AgentPrincipal = Depends(require_write_agent),
):
    """Set or clear a task's Dokim verification specification."""
    try:
        result = governance.edit(task_id, {"verification": payload.verification})
        if not result:
            raise HTTPException(status_code=404, detail="Task not found")
        result["assigned_to_name"] = _resolve_user_name(result.get("assigned_to"))
        result["created_by_name"] = _resolve_user_name(result.get("created_by"))
        return result
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/completions/{completion_id}/assessments")
async def api_list_completion_assessments(
    completion_id: int,
    agent: AgentPrincipal = Depends(require_read_agent),
):
    """List append-only Dokim assessments for a completion in the agent's scope, newest first."""
    _completion_owned_by(completion_id, agent)
    try:
        return dokim.list_assessments(completion_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
