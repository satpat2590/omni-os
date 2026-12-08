import json
import os
import secrets
from dataclasses import dataclass
from functools import lru_cache
from typing import Dict, Iterable, Optional, Set

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer


bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AgentPrincipal:
    name: str
    scopes: frozenset[str]


def _normalize_scopes(raw_scopes: Iterable[str] | None) -> frozenset[str]:
    scopes: Set[str] = set()
    for scope in raw_scopes or []:
        normalized = str(scope).strip().lower()
        if normalized:
            scopes.add(normalized)

    if "write" in scopes:
        scopes.add("read")

    if not scopes:
        scopes.update({"read", "write"})

    return frozenset(scopes)


def _register_token(
    registry: Dict[str, AgentPrincipal],
    name: str,
    token: str | None,
    scopes: Iterable[str] | None = None,
) -> None:
    if not token:
        return
    registry[token.strip()] = AgentPrincipal(name=name, scopes=_normalize_scopes(scopes))


@lru_cache(maxsize=1)
def load_agent_registry() -> Dict[str, AgentPrincipal]:
    registry: Dict[str, AgentPrincipal] = {}

    raw_json = os.getenv("ATMA_AGENT_TOKENS_JSON")
    if raw_json:
        parsed = json.loads(raw_json)
        if isinstance(parsed, dict):
            for agent_name, config in parsed.items():
                if isinstance(config, str):
                    _register_token(registry, agent_name, config, ("read", "write"))
                    continue

                if not isinstance(config, dict):
                    raise ValueError("ATMA_AGENT_TOKENS_JSON object entries must be strings or objects")

                _register_token(
                    registry,
                    config.get("name", agent_name),
                    config.get("token"),
                    config.get("scopes"),
                )
        elif isinstance(parsed, list):
            for config in parsed:
                if not isinstance(config, dict):
                    raise ValueError("ATMA_AGENT_TOKENS_JSON list entries must be objects")
                _register_token(
                    registry,
                    config.get("name", "agent"),
                    config.get("token"),
                    config.get("scopes"),
                )
        else:
            raise ValueError("ATMA_AGENT_TOKENS_JSON must be a JSON object or array")

    _register_token(registry, "atma-agent", os.getenv("ATMA_AGENT_TOKEN"), ("read", "write"))
    _register_token(registry, "atma-readonly", os.getenv("ATMA_READONLY_AGENT_TOKEN"), ("read",))

    return registry


# The built-in principals act for the owner: the human whose tree this is. Agents registered through
# ATMA_AGENT_TOKENS_JSON act as themselves (a users row of the same name).
OWNER_PRINCIPALS = ("atma-agent", "atma-readonly")


def owner_name() -> str:
    """ATMA_OWNER, else the name of user ATMA_OWNER_ID (default 1) in the database."""
    name = os.getenv("ATMA_OWNER")
    if name:
        return name
    from utils.db import db
    rows = db.table("users").select("name").eq("id", int(os.getenv("ATMA_OWNER_ID", "1"))).execute().data
    return rows[0]["name"] if rows else "owner"


def user_for_agent(principal: str) -> str:
    """The users.name an agent's task queries are scoped to."""
    return owner_name() if principal in OWNER_PRINCIPALS else principal


def principal_scope(principal: AgentPrincipal) -> tuple[Optional[int], bool]:
    """Resolve a principal to ``(user_id, is_owner)``.

    Owner principals (``OWNER_PRINCIPALS``) act for ``ATMA_OWNER_ID`` and may also reach the
    unassigned legacy rows that predate task assignment. Named agents act as their own ``users``
    row and may reach only rows assigned to them; ``user_id`` is ``None`` when no such row exists.
    """
    if principal.name in OWNER_PRINCIPALS:
        return int(os.getenv("ATMA_OWNER_ID", "1")), True
    from utils.db import db
    rows = db.table("users").select("id").eq("name", principal.name).execute().data
    return (rows[0]["id"] if rows else None), False


def authenticate_agent(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
) -> AgentPrincipal:
    try:
        registry = load_agent_registry()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Invalid agent auth configuration: {exc}",
        ) from exc

    if not registry:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Agent auth is not configured on this Atma service",
        )

    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bearer token required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    presented = credentials.credentials.strip()
    for token, principal in registry.items():
        if secrets.compare_digest(token, presented):
            return principal

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid agent token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_agent_scope(required_scope: str):
    normalized_scope = required_scope.strip().lower()

    def dependency(principal: AgentPrincipal = Depends(authenticate_agent)) -> AgentPrincipal:
        if normalized_scope not in principal.scopes:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Agent '{principal.name}' does not have '{normalized_scope}' scope",
            )
        return principal

    return dependency


require_read_agent = require_agent_scope("read")
require_write_agent = require_agent_scope("write")
