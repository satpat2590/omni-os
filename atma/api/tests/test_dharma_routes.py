"""The Dharma operations moved to the bridge from the legacy app (OMNI-334): each one's permission, that
it stays inside the owner's rows, that a retry is safe, and that it matches the OpenAPI document."""
from datetime import datetime, timedelta, timezone

import pytest
from jsonschema import Draft202012Validator

from utils import connections

RULE = {"match": "any",
        "clauses": [{"signal": "workout", "predicates": [{"field": "minutes", "op": ">=", "value": 20}]}]}


def grant(*permissions):
    _, credential = connections.issue("-".join(permissions), list(permissions))
    return {"Authorization": f"Bearer {credential}"}


def conforms(app, name, value):
    components = app.get("/api/openapi.json").json()["components"]
    schema = {"$ref": f"#/components/schemas/{name}", "components": components}
    assert not [e.message for e in Draft202012Validator(schema).iter_errors(value)]


@pytest.fixture
def rows(clean_db):
    """The owner's tasks (one overdue, one due soon, one with no date), one of another user's, each checked in."""
    now = datetime.now(timezone.utc)
    clean_db.query("insert into users (id, name, user_type) values (2, 'alice', 'agent')")
    made = {}
    for name, category, user, due in (("late", "mental", 1, -30), ("soon", "physical", 1, 5), ("open", "mental", None, None),
                                      ("hers", "mental", 2, -30)):
        made[name] = clean_db.query(
            "insert into tasks (title, category, assigned_to, due_date) values (%s, %s, %s, %s) returning id",
            (name, category, user, due and now + timedelta(hours=due)))[0]["id"]
        made[name + "_check_in"] = clean_db.query(
            "insert into task_completions (task_id, points, notes) values (%s, 10, 'before') returning id",
            (made[name],))[0]["id"]
    return made


def test_due_lists_and_summaries_cover_only_the_owner(owner_app, rows):
    def titles(path, **params):
        response = owner_app.get(path, params=params)
        assert response.status_code == 200, response.text
        for task in response.json():
            conforms(owner_app, "TimedTask", task)
        return [t["title"] for t in response.json()]

    assert titles("/api/tasks/remainder") == ["late", "soon", "open"]
    assert titles("/api/tasks/remainder", category="mental") == ["late", "open"]
    assert titles("/api/tasks/overdue") == ["late"]
    assert titles("/api/tasks/overdue", category="physical") == []
    assert titles("/api/tasks/due-soon") == ["soon"]
    assert titles("/api/tasks/due-soon", hours=2) == []
    assert owner_app.get("/api/tasks/due-soon", params={"hours": 169}).status_code == 422

    domains = owner_app.get("/api/summary/domains").json()
    conforms(owner_app, "DomainSummaryResponse", domains)
    assert (domains["totals"]["active_tasks"], domains["totals"]["completed_tasks"]) == (3, 3)
    assert {c["task_title"] for c in domains["recent_completions"]} == {"late", "soon", "open"}
    snapshot = owner_app.get("/api/summary/maintenance", params={"hours": 48}).json()
    conforms(owner_app, "MaintenanceSnapshotResponse", snapshot)
    assert [t["title"] for t in snapshot["overdue_tasks"]] == ["late"]
    assert snapshot["counts"]["untagged_active_tasks"] == 3


def test_every_moved_operation_checks_its_permission(owner_app, rows, clean_db):
    read, manage = grant("read"), grant("manage")
    tag = clean_db.query("insert into tags (name, category) values ('Music', 'mental') returning id")[0]["id"]
    reads = ["/api/tasks/remainder", "/api/tasks/overdue", "/api/tasks/due-soon", "/api/summary/domains",
             "/api/summary/maintenance", "/api/dokim/rules", "/api/dokim/precedence", "/api/dokim/checks"]
    for path in reads:
        assert owner_app.get(path, headers={"Authorization": ""}).status_code == 401
        assert owner_app.get(path, headers=read).status_code == 200
        assert owner_app.get(path, headers=read, params={"nope": 1}).status_code == 422
    writes = [("PATCH", f"/api/completions/{rows['late_check_in']}", {"notes": "x"}),
              ("POST", "/api/dokim/rules", {"subtree_slug": "physical", "name": "gym", "rule": RULE}),
              ("DELETE", "/api/dokim/rules/1", None),
              ("POST", "/api/dokim/precedence", {"providers": ["whoop"]}),
              ("DELETE", "/api/dokim/precedence/1", None)]
    owner_only = [("DELETE", f"/api/tasks/{rows['late']}", None),
                  ("PATCH", f"/api/tags/{tag}/parent", {"parent_tag_id": None})]
    for method, path, body in writes + owner_only:
        assert owner_app.request(method, path, json=body, headers=read).status_code == 403, path
    for method, path, body in owner_only:          # an agent that manages tasks still can't do these
        assert owner_app.request(method, path, json=body, headers=manage).status_code == 403, path
    assert clean_db.query("select count(*) as n from tasks")[0]["n"] == 4
    assert clean_db.query("select notes from task_completions where id=%s", (rows["late_check_in"],)) == [
        {"notes": "before"}]


def test_notes_and_deletion_stay_inside_the_owners_rows(owner_app, rows, clean_db):
    def notes(name):
        return clean_db.query("select notes from task_completions where id=%s", (rows[name],))[0]["notes"]

    for name in ("late_check_in", "open_check_in"):         # a row with no assignee is the owner's
        edited = owner_app.patch(f"/api/completions/{rows[name]}", json={"notes": "after"})
        assert edited.status_code == 200 and notes(name) == "after"
        conforms(owner_app, "CompletionNotesResult", edited.json())
    for unknown in (rows["hers_check_in"], 999999):
        assert owner_app.patch(f"/api/completions/{unknown}", json={"notes": "x"}).status_code == 404
    assert notes("hers_check_in") == "before"

    assert owner_app.delete(f"/api/tasks/{rows['hers']}").status_code == 404
    key = {"Idempotency-Key": "gone"}
    deleted = owner_app.delete(f"/api/tasks/{rows['late']}", headers=key)
    assert deleted.status_code == 200, deleted.text
    conforms(owner_app, "Deleted", deleted.json())
    assert owner_app.delete(f"/api/tasks/{rows['late']}", headers=key).json() == deleted.json()    # a retry
    assert owner_app.delete(f"/api/tasks/{rows['late']}").status_code == 404
    assert {t["title"] for t in clean_db.query("select title from tasks")} == {"soon", "open", "hers"}


def test_dokim_rules_and_precedence(owner_app, clean_db):
    clean_db.query("insert into users (id, name, user_type) values (2, 'alice', 'agent')")
    body = {"subtree_slug": "Physical", "name": "gym", "rule": RULE, "priority": 50}
    made = owner_app.post("/api/dokim/rules", json=body)
    assert made.status_code == 200, made.text
    conforms(owner_app, "DokimRule", made.json())
    again = owner_app.post("/api/dokim/rules", json={**body, "enabled": False}).json()
    assert again["id"] == made.json()["id"] and again["enabled"] is False
    assert owner_app.get("/api/dokim/rules", params={"enabled_only": "true"}).json() == []
    assert owner_app.post("/api/dokim/rules", json={**body, "rule": {"clauses": "no"}}).status_code == 422
    assert owner_app.post("/api/dokim/rules", json={**body, "owner_id": 2}).status_code == 422
    assert owner_app.post("/api/dokim/rules", json={**body, "priority": 3_000_000_000}).status_code == 422
    hers = clean_db.query("update dokim_subtree_rules set owner_id=2 returning id")[0]["id"]
    assert owner_app.get("/api/dokim/rules").json() == []
    assert owner_app.delete(f"/api/dokim/rules/{hers}").status_code == 404

    ranked = owner_app.post("/api/dokim/precedence", json={"record_type": "workout", "providers": ["apple_health", "whoop"]})
    assert ranked.status_code == 200, ranked.text
    conforms(owner_app, "DokimPrecedence", ranked.json())
    assert [r["providers"] for r in owner_app.get("/api/dokim/precedence").json()] == [["apple_health", "whoop"]]
    bad_mode = owner_app.post("/api/dokim/precedence", json={"providers": ["whoop"], "mode": "sometimes"})
    assert bad_mode.status_code == 400
    path = f"/api/dokim/precedence/{ranked.json()['id']}"
    assert owner_app.delete(path).json()["deleted"] is True
    assert owner_app.delete(path).status_code == 404
    assert owner_app.get("/api/dokim/checks", params={"status": "lost"}).status_code == 400


def test_summaries_accept_old_rows_with_nulls(owner_app, rows, clean_db):
    clean_db.query("update tasks set priority=null, is_recurring=null")
    clean_db.query("update task_completions set was_late=null")
    for path, schema in (("/api/summary/domains", "DomainSummaryResponse"),
                         ("/api/summary/maintenance", "MaintenanceSnapshotResponse")):
        response = owner_app.get(path)
        assert response.status_code == 200, response.text
        conforms(owner_app, schema, response.json())


def test_every_operation_enforces_the_permission_it_documents(owner_app):
    """A row's permission is only documentation; its handler does the check. Call every handler with each
    grant, stopping at the check, so a row that promises more than its handler asks for is caught."""
    import asyncio
    import inspect

    import local_server

    grants = {frozenset(p): connections.issue("+".join(p), list(p))[1] for p in (
        ("read",), ("manage",), ("confirm",), ("check_in",), ("log_external",), ("manage", "confirm"))}

    def call(operation, credential):
        arguments = {name: "1" for name, p in inspect.signature(operation.handler).parameters.items()
                     if p.default is p.empty}
        arguments.pop(next(iter(inspect.signature(operation.handler).parameters)))
        if operation.body_as:
            arguments[operation.body_as] = operation.body(title="1")
        result = operation.handler(credential, **arguments)
        return asyncio.run(result) if inspect.iscoroutine(result) else result

    for operation in local_server.operations():
        if operation.handler is None or operation.permission is None:
            continue
        needs = set(operation.permission.split(","))
        for held, credential in {**grants, frozenset(): "bogus"}.items():
            allowed = bool(held) and (needs == {"read"} or needs <= held)
            if allowed:
                continue                    # what it does when allowed is each operation's own test
            with pytest.raises(PermissionError):
                call(operation, credential)
