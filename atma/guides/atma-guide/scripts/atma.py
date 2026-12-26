"""Call a guide tool on Atma's REST bridge. Uses only the Python standard library."""
import argparse
import http.client
import json
import os
from pathlib import Path
import ssl
import sys
from urllib.parse import urlencode, urlsplit

# Same names and arguments as MCP. Tests check these against the bridge registry.
TOOLS = {
    "atma_whoami": ("GET", "/api/whoami", "read"),
    "atma_list_active_tasks": ("GET", "/api/tasks", "read"),
    "atma_get_task": ("GET", "/api/tasks/{task_id}", "read"),
    "atma_calendar": ("GET", "/api/calendar", "read"),
    "atma_list_tags": ("GET", "/api/tags", "read"),
    "atma_get_skill_tree": ("GET", "/api/skill-tree", "read"),
    "atma_get_skill_tree_node": ("GET", "/api/skill-tree/nodes/{tag_id}", "read"),
    "atma_list_mastery": ("GET", "/api/mastery", "read"),
    "atma_get_mastery_node": ("GET", "/api/mastery/node", "read"),
    "atma_placement_status": ("GET", "/api/mastery/placement", "read"),
    "atma_list_exams": ("GET", "/api/exams", "read"),
    "atma_list_exam_offers": ("GET", "/api/exams/offers", "read"),
    "atma_create_task": ("POST", "/api/tasks", "manage"),
    "atma_update_task": ("PATCH", "/api/tasks/{task_id}", "manage"),
    "atma_reclassify_task": ("POST", "/api/tasks/{task_id}/classification", "manage"),
    "atma_offer_exam": ("POST", "/api/exams/offers", "manage"),
    "atma_write_exam": ("POST", "/api/exams/written", "manage"),
    "atma_complete_task": ("POST", "/api/tasks/{task_id}/complete", "check_in"),
}


class GuideError(Exception):
    pass


def connect():
    base = urlsplit(os.environ.get("ATMA_REST_BASE", ""))
    if (not base.hostname or base.username is not None or base.query or base.fragment
            or base.path.rstrip("/") != "/api"):
        raise GuideError("Set ATMA_REST_BASE to the paired bridge URL ending in /api.")
    if base.scheme == "https":
        context = ssl.create_default_context(cafile=os.environ.get("ATMA_CA_FILE"))
        return http.client.HTTPSConnection(base.hostname, base.port, timeout=30, context=context)
    if base.scheme == "http" and base.hostname in {"localhost", "127.0.0.1", "::1"}:
        return http.client.HTTPConnection(base.hostname, base.port, timeout=30)
    raise GuideError("Use HTTPS for a remote bridge.")


def request(conn, token, method, path, args):
    # http.client sends directly to the configured host and never follows redirects.
    headers = {"Authorization": "Bearer " + token, "User-Agent": "Atma-Guide/1"}
    body = None
    if method == "GET":
        if args:
            path += "?" + urlencode(args)
    else:
        body = json.dumps(args).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body, headers)
    response = conn.getresponse()
    data = response.read()
    if not 200 <= response.status < 300:
        message = f"Atma returned HTTP {response.status}"
        if response.status in {400, 404, 409, 422}:
            error = json.loads(data)
            if isinstance(error, dict):
                message += ": " + str(error.get("error", "Invalid request")).replace(token, "[redacted]")
        raise GuideError(message)
    return json.loads(data)


def call(tool, arguments):
    method, path, permission = TOOLS[tool]
    args = arguments.copy()
    for key in ("task_id", "tag_id"):
        if "{" + key + "}" in path:
            value = args.pop(key, None)
            if type(value) is not int or value < 1:
                raise GuideError(f"Expected a positive integer for {key}.")
            path = path.format(**{key: value})
    if method != "GET":
        if not isinstance(args.get("request_id"), str) or not args["request_id"].strip():
            raise GuideError("Supply a request_id and reuse it only for the same retry.")
        if tool == "atma_update_task":
            changes = args.get("changes")
            if (set(args) != {"changes", "request_id"} or not isinstance(changes, dict)
                    or set(changes) != {"description"} or not isinstance(changes["description"], str)):
                raise GuideError("Only changes.description is supported for lesson links.")
            args = {"request_id": args["request_id"], **changes}
        if "verification" in args:
            raise GuideError("Guides cannot set verification rules.")

    filename = os.environ.get("ATMA_CONNECTION_FILE")
    if not filename:
        raise GuideError("Set ATMA_CONNECTION_FILE to a private guide credential file.")
    token = Path(filename).read_text(encoding="utf-8").strip()
    if not token or any(c.isspace() for c in token):
        raise GuideError("Invalid guide credential file.")
    conn = connect()
    try:
        identity = request(conn, token, "GET", "/api/whoami", {})
        scopes = identity.get("permissions", []) if isinstance(identity, dict) else []
        if not isinstance(scopes, list) or "read" not in scopes or "confirm" in scopes:
            raise GuideError("Use a dedicated read connection without confirm.")
        if permission not in scopes:
            raise GuideError(f"This operation requires {permission}.")
        if tool == "atma_whoami":
            return identity
        return request(conn, token, method, path, args)
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool", choices=TOOLS)
    parser.add_argument("--stdin", action="store_true", help="read a JSON argument object from stdin")
    options = parser.parse_args()
    try:
        args = json.load(sys.stdin) if options.stdin else {}
        if not isinstance(args, dict):
            raise GuideError("Expected a JSON argument object.")
        print(json.dumps(call(options.tool, args), ensure_ascii=False))
    except GuideError as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, http.client.HTTPException):
        sys.exit("Check the bridge URL, TLS trust, credential file and JSON input.")


if __name__ == "__main__":
    main()
