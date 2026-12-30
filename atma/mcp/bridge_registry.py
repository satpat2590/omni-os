"""One row per bridge operation. A row gives the MCP tool, the REST route and the OpenAPI entry.

To add an operation, write a handler and add an ``Operation`` for it. The handler takes the
credential first, then its arguments by name:

- As an MCP tool (``tool=...``) its parameters are the tool's, and its docstring is the description.
  Keyword-only parameters stay off the tool: they are for what only REST sends.
- Over REST the same arguments come from the path, the query model and the body model, by name.

Something that doesn't fit, such as pairing, passes its own Starlette ``endpoint`` and still gets its
route and its OpenAPI entry here.
"""
from __future__ import annotations

import asyncio
import functools
import inspect
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from utils import dokim
from utils.dharma import DharmaError


class NotFound(LookupError):
    """An unknown task, or one this owner can't see or change. REST answers 404."""


class QueryModel(BaseModel):
    """Query models refuse fields they do not declare.

    A parameter the route does not know is a 422, not a silent no-op. Routes with no
    filters use ``EmptyQuery``.
    """
    model_config = ConfigDict(extra="forbid")


class EmptyQuery(QueryModel):
    """A route that accepts no query string."""


@dataclass(frozen=True)
class Operation:
    name: str                               # the OpenAPI operationId
    method: str
    path: str                               # Starlette's syntax: /api/tasks/{task_id:int}
    handler: Callable | None
    summary: str
    permission: str | None = None           # None: public, no credential
    returns: str | list | dict = "Error"    # a response schema's name, [name] for a list, or a raw response
    tool: str | None = None                 # the MCP tool's name, when there is one
    query: type[BaseModel] = EmptyQuery
    params: list | None = None              # query parameters to document, when the model can't say it
    body: type[BaseModel] | None = None
    body_schema: dict | None = None         # to document a body the endpoint reads itself
    body_required: bool = True
    body_as: str | None = None              # hand the handler the whole body as this argument
    invalid: str = "Invalid request"        # the 422 message for a bad body
    retry: bool = False                     # takes a request ID, so the same call can be sent twice
    status: int = 200
    described: str | None = None            # the success response's description
    errors: tuple[str, ...] = ("400",)
    rest: Mapping[str, Any] = field(default_factory=dict)   # arguments only REST passes
    endpoint: Callable | None = None        # instead of handler, for what doesn't fit

    @property
    def document_path(self) -> str:
        return re.sub(r":\w+}", "}", self.path)


# ---- MCP

def register_tools(server, operations, token: Callable[[], str]) -> None:
    for operation in operations:
        if operation.tool:
            server.add_tool(_tool(operation, token), name=operation.tool,
                            description=inspect.cleandoc(operation.handler.__doc__ or ""))


def _tool(operation: Operation, token):
    """The handler without its credential, which the connection supplies."""
    handler = operation.handler
    signature = inspect.signature(handler, eval_str=True)
    first, *rest = signature.parameters.values()
    shown = [p for p in rest if p.kind is not p.KEYWORD_ONLY]

    if inspect.iscoroutinefunction(handler):
        async def call(**arguments):
            return await handler(token(), **arguments)
    else:
        def call(**arguments):
            return handler(token(), **arguments)
    call.__name__ = operation.tool
    call.__signature__ = signature.replace(parameters=shown)
    call.__annotations__ = {p.name: p.annotation for p in shown} | {"return": signature.return_annotation}
    return call


# ---- REST. Authenticate has already checked the credential can read; each write checks its own
# permission, so a read-only grant gets 403.

def credential_of(request: Request) -> str:
    try:
        import local_server
        incoming = local_server.http_token.get()
        if incoming is not None:
            return incoming
    except Exception:
        pass
    return request.headers.get("authorization", "").partition(" ")[2]


def request_id_of(request: Request, given=None) -> str:
    """A client that may retry sends Idempotency-Key (or request_id); otherwise each call is new.
    Receipts are per connection and request ID, shared with MCP's request_id."""
    return str(request.headers.get("idempotency-key") or given or f"rest:{uuid.uuid4()}")


def invalid(what, exc: ValidationError):
    return JSONResponse({"error": what, "detail": jsonable_encoder(exc.errors(include_url=False))}, status_code=422)


def query_error(exc: ValidationError):
    """422 for a bad query. An undeclared parameter is named in ``error``; ``detail`` stays the field list."""
    unknown = [
        str(err["loc"][0])
        for err in exc.errors()
        if err.get("type") == "extra_forbidden" and err.get("loc")
    ]
    if unknown:
        noun = "parameter" if len(unknown) == 1 else "parameters"
        return invalid(f"Unrecognized query {noun}: {', '.join(unknown)}", exc)
    return invalid("Invalid query", exc)


async def respond(call, *args, status=200):
    try:
        if inspect.iscoroutinefunction(call):
            result = await call(*args)
        else:
            result = await asyncio.to_thread(call, *args)
    except PermissionError as exc:
        return JSONResponse({"error": str(exc) or "Not permitted"}, status_code=403)
    except (HTTPException, DharmaError) as exc:
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)
    except ValidationError as exc:
        return invalid("Invalid request", exc)
    except NotFound as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except dokim.NotPending as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except (ValueError, LookupError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse(jsonable_encoder(result), status_code=status)


async def read_body(request: Request, *, optional=False) -> dict:
    if optional and not await request.body():
        return {}
    try:
        body = await request.json()
    except ValueError:
        raise ValueError("Send a JSON object")
    if not isinstance(body, dict):
        raise ValueError("Send a JSON object")
    return body


def _fields(model: BaseModel) -> dict[str, Any]:
    return {name: getattr(model, name) for name in type(model).model_fields}


def _endpoint(operation: Operation):
    async def endpoint(request: Request):
        arguments = {**operation.rest, **request.path_params}
        try:
            arguments |= _fields(operation.query.model_validate(dict(request.query_params)))
        except ValidationError as exc:
            return query_error(exc)
        given = None
        if operation.body:
            try:
                sent = await read_body(request, optional=not operation.body_required)
                if operation.body_as:
                    given = sent.pop("request_id", None)
                    arguments[operation.body_as] = operation.body.model_validate(sent)
                else:
                    fields = _fields(operation.body.model_validate(sent))
                    given = fields.pop("request_id", None)
                    arguments |= fields
            except ValidationError as exc:
                return invalid(operation.invalid, exc)
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
        if operation.retry:
            arguments["request_id"] = request_id_of(request, given)
        return await respond(functools.partial(operation.handler, credential_of(request), **arguments),
                             status=operation.status)
    return endpoint


def rest_route(path, endpoint, methods, query=EmptyQuery):
    """A REST route that 422s any query parameter ``query`` does not declare."""
    route = Route(path, endpoint, methods=methods)
    route.query_models = dict.fromkeys(route.methods, query)
    return route


def routes(operations) -> list[Route]:
    """One route per path, so a 405 names every method the path has."""
    by_path: dict[str, dict[str, Operation]] = {}
    for op in operations:
        by_path.setdefault(op.path, {})[op.method] = op
    return [_route(path, methods) for path, methods in by_path.items()]


def _route(path, operations: Mapping[str, Operation]) -> Route:
    endpoints = {method: op.endpoint or _endpoint(op) for method, op in operations.items()}

    def for_method(table, method):
        return table["GET" if method == "HEAD" else method]     # HEAD is a read

    async def endpoint(request: Request):
        return await for_method(endpoints, request.method)(request)

    route = Route(path, endpoint, methods=list(operations))
    route.query_models = {method: for_method(operations, method).query for method in route.methods}
    return route


# ---- OpenAPI. Request bodies and query parameters come from the pydantic models that validate them.

def json_response(schema, description="OK"):
    return {"description": description, "content": {"application/json": {"schema": schema}}}


def ref(name):
    return {"$ref": f"#/components/schemas/{name}"}


def nullable(schema):
    return {"anyOf": [schema, {"type": "null"}]}


def body_ref(name, required=True):
    return {"required": required, "content": {"application/json": {"schema": ref(name)}}}


ERROR_RESPONSES = {"400": "BadRequest", "401": "Unauthorized", "404": "NotFound", "409": "Conflict",
                   "422": "Invalid", "429": "TooMany"}
# How the document describes each path parameter.
PATH_PARAMETERS = {
    "task_id": {"$ref": "#/components/parameters/TaskId"},
    "card_id": {"$ref": "#/components/parameters/BoardCardId"},
    **{name: {"name": name, "in": "path", "required": True, "schema": schema} for name, schema in {
        "username": {"type": "string"},
        "connection_id": {"type": "string", "format": "uuid"},
        "session_id": {"type": "string", "format": "uuid"},
        "offer_id": {"type": "string", "format": "uuid"},
        "completion_id": {"type": "integer"},
        "plugin_id": {"type": "string"},
        "tag_id": {"type": "integer", "minimum": 1},
        "rule_id": {"type": "integer"},
        "precedence_id": {"type": "integer"},
        "promotion_id": {"type": "integer"},
        "pin_id": {"type": "integer"},
        "pack_id": {"type": "string", "minLength": 1},
        "sentence_id": {"type": "integer", "minimum": 1},
        "asset_path": {"type": "string", "minLength": 1},
        "goal_id": {"type": "integer", "minimum": 1},
        "category": {"type": "string", "minLength": 1},
    }.items()},
}


def document_operation(op_id, summary, permission, response, *, status="200", body=None, params=(), retry=False,
                       public=False, errors=("400",)):
    """One operation: its permission in the description, its errors, and whether it takes a retry key."""
    responses = {status: response}
    if not public:
        responses["401"] = {"$ref": "#/components/responses/Unauthorized"}
        if permission != "read":
            responses["403"] = {"$ref": "#/components/responses/Forbidden"}
    for code in errors:
        responses[code] = {"$ref": "#/components/responses/" + ERROR_RESPONSES[code]}
    operation = {"operationId": op_id, "summary": summary, "responses": responses,
                 "parameters": [*params, *([{"$ref": "#/components/parameters/IdempotencyKey"}] if retry else [])]}
    if public:
        operation["security"] = []
    else:
        operation["description"] = f"Needs the `{permission}` permission."
        operation["x-atma-permission"] = permission
    if body:
        operation["requestBody"] = body
    if not operation["parameters"]:
        del operation["parameters"]
    return operation


def query_parameters(model):
    """Query parameters from a pydantic model, so the document and the validation agree."""
    schema = model.model_json_schema()
    params = []
    for name, prop in schema["properties"].items():
        # a query parameter is absent rather than null: document the value it takes when sent
        variants = [p for p in prop.pop("anyOf", ()) if p != {"type": "null"}]
        if variants:
            prop.update(variants[0])
        if "default" in prop and prop["default"] is None:
            del prop["default"]
        params.append({"name": name, "in": "query", "required": name in schema.get("required", ()), "schema": prop})
    return params


def _document(op: Operation) -> dict[str, Any]:
    response = op.returns
    if not isinstance(response, dict):
        schema = {"type": "array", "items": ref(response[0])} if isinstance(response, list) else ref(response)
        response = json_response(schema, op.described or ("Created" if op.status == 201 else "OK"))
    params = op.params
    if params is None:
        params = [] if op.query is EmptyQuery else query_parameters(op.query)
    body = op.body_schema or (body_ref(op.body.__name__, op.body_required) if op.body else None)
    return document_operation(op.name, op.summary, op.permission, response, status=str(op.status), body=body,
                              params=params, retry=op.retry, public=op.permission is None, errors=op.errors)


def document_paths(operations) -> dict[str, Any]:
    paths: dict[str, Any] = {}
    for op in operations:
        names = re.findall(r"{(\w+)}", op.document_path)
        item = paths.setdefault(op.document_path, {"parameters": [PATH_PARAMETERS[n] for n in names]} if names else {})
        item[op.method.lower()] = _document(op)
    return paths


def request_models(operations) -> list[type[BaseModel]]:
    """Each body model once, in the order the operations use them."""
    return list(dict.fromkeys(op.body for op in operations if op.body))
