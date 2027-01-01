"""A throwaway Atma bridge for the app's end-to-end tests.

    python e2e/bridge.py serve --port 8799 --db NAME [--app-dir dist] [--origins URL,...]   # ATMA_CORS_ORIGINS
    python e2e/bridge.py invite --db NAME --allow check_in manage confirm
    python e2e/bridge.py policy --db NAME --title TITLE
    python e2e/bridge.py drop --db NAME

Run it with the Atma API's interpreter (atma/api/.venv). ``serve`` creates database NAME on
ATMA_TEST_SERVER_URL, builds it from the migrations, seeds the owner and serves the bridge on
127.0.0.1 until it is stopped; then it drops the database. Like the Atma test suite, it refuses a
server that is not on this machine, and it only ever creates or drops databases named atma_e2e_*.
"""
import argparse
import io
import os
import re
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
API = ROOT / "atma" / "api"
sys.path[:0] = [str(API), str(API / "scripts"), str(ROOT / "atma" / "mcp")]

# A task policy under which the app's own check-in (an agent channel without evidence) waits for the owner.
POLICY = {"accept": ["owner", "agent"], "agent": {"sources": ["whoop"], "min_duration": 20}}


def server_parts():
    from psycopg2.extensions import parse_dsn
    url = os.environ.get("ATMA_TEST_SERVER_URL")
    if not url:
        raise SystemExit("Set ATMA_TEST_SERVER_URL to a local Postgres server (see .agents/skills/omni-test)")
    parts = parse_dsn(url)
    host = parts.get("host", "")
    if host and not (host.startswith("/") or host in ("localhost", "127.0.0.1", "::1")):
        raise SystemExit("ATMA_TEST_SERVER_URL must be a local server")
    return parts


def database_url(name):
    from psycopg2.extensions import make_dsn
    if not re.fullmatch(r"atma_e2e_[a-z0-9_]{1,40}", name):
        raise SystemExit("e2e databases are named atma_e2e_*")
    return make_dsn(**{**server_parts(), "dbname": name})


def admin(sql):
    import psycopg2
    from psycopg2.extensions import make_dsn
    con = psycopg2.connect(make_dsn(**server_parts()))
    con.autocommit = True
    try:
        with con.cursor() as cur:
            cur.execute(sql)
    finally:
        con.close()


def use(name):
    os.environ["ATMA_DATABASE_URL"] = database_url(name)
    os.environ["ATMA_OWNER_ID"] = "1"
    from utils.db import db
    return db


def serve(args):
    url = database_url(args.db)
    admin(f'create database "{args.db}"')
    try:
        from migrate import migrate
        migrate(url, out=io.StringIO())
        db = use(args.db)
        db.query("insert into users (id, name, user_type) values (1, 'Owner', 'human') on conflict do nothing")
        db.query("select setval('users_id_seq', 1, true)")
        # Keep the socket bound from port selection through server startup.
        with socket.create_server(("127.0.0.1", args.port)) as listener:
            port = listener.getsockname()[1]
            env = {"ATMA_CORS_ORIGINS": args.origins or "", "ATMA_PASSKEY_ORIGIN": f"http://localhost:{port}"}
            if args.app_dir:
                env["ATMA_APP_DIR"] = str(Path(args.app_dir).resolve())
            import signal
            import uvicorn
            import local_server
            # uvicorn re-raises the signal that stopped it; exiting from it lets the finally below drop the database.
            signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
            app = local_server.http_app(local_server.build_server(), env=env)
            print(f"bridge ready on http://127.0.0.1:{port}", flush=True)
            uvicorn.Server(uvicorn.Config(app, log_level="warning")).run(sockets=[listener])
    finally:
        try:
            from utils.db import db
            db.close()
        except Exception:
            pass
        admin(f'drop database if exists "{args.db}" with (force)')


def invite(args):
    use(args.db)
    from utils import connections
    _, code, _ = connections.invite(args.name, args.allow, minutes=5, passkey_only=args.passkey)
    print(code)


def policy(args):
    from psycopg2.extras import Json
    db = use(args.db)
    rows = db.query("UPDATE tasks SET verification=%s WHERE title=%s RETURNING id", (Json(POLICY), args.title))
    if not rows:
        raise SystemExit(f"No task titled {args.title!r}")
    print(rows[0]["id"])


def set_user(args):
    use(args.db)
    from utils import web_auth
    user = web_auth.upsert_web_user(args.username, args.password, role=args.role, display_name=args.display_name or "")
    print(user["username"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("serve")
    run.add_argument("--db", required=True)
    run.add_argument("--port", type=int, required=True)
    run.add_argument("--app-dir")
    run.add_argument("--origins")
    code = sub.add_parser("invite")
    code.add_argument("--db", required=True)
    code.add_argument("--name", default="e2e-app")
    code.add_argument("--allow", nargs="+", default=["check_in", "manage", "confirm"])
    code.add_argument("--passkey", action="store_true")
    pol = sub.add_parser("policy")
    pol.add_argument("--db", required=True)
    pol.add_argument("--title", required=True)
    usr = sub.add_parser("user")
    usr.add_argument("--db", required=True)
    usr.add_argument("--username", required=True)
    usr.add_argument("--password", required=True)
    usr.add_argument("--role", choices=("owner", "viewer"), default="owner")
    usr.add_argument("--display-name", default="")
    sub.add_parser("drop").add_argument("--db", required=True)
    args = parser.parse_args()
    if args.action == "drop":
        database_url(args.db)
        admin(f'drop database if exists "{args.db}" with (force)')
    else:
        {"serve": serve, "invite": invite, "policy": policy, "user": set_user}[args.action](args)


if __name__ == "__main__":
    main()
