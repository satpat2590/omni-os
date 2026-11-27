"""Local installer entry point for granting, revoking and serving Atma agent connections."""
import argparse
import os
import sys
from pathlib import Path

from local import ROOT, runtime_env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    grant = sub.add_parser("grant")
    grant.add_argument("name")
    grant.add_argument("--allow", choices=("read","manage","check_in"), nargs="+", default=["read"])
    grant.add_argument("--file", type=Path, required=True)
    sub.add_parser("list")
    sub.add_parser("revoke").add_argument("id")
    sub.add_parser("serve").add_argument("--transport", choices=("stdio","streamable-http"), default="stdio")
    args = parser.parse_args()
    os.environ.update(runtime_env())
    sys.path[:0] = [str(ROOT/"atma/api"), str(ROOT/"atma/mcp")]
    from utils import connections
    from utils.db import db
    if args.action == "grant":
        # Exclusive creation protects existing credentials and sets permissions at creation time.
        with os.fdopen(os.open(args.file, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600), "w") as out:
            try:
                with db.cursor() as cur:
                    ident, secret = connections.issue(args.name, args.allow, cursor=cur)
                    out.write(secret + "\n")
                    out.flush()
                    os.fsync(out.fileno())
            except BaseException:
                args.file.unlink(missing_ok=True)
                raise
        print(f"Granted {ident}. Credential saved in {args.file}")
    elif args.action == "list":
        for row in db.query("SELECT id,name,permissions,revoked_at FROM atma_connections ORDER BY created_at"):
            print(row["id"], row["name"], ",".join(row["permissions"]), "revoked" if row["revoked_at"] else "active")
    elif args.action == "revoke":
        rows = db.query("UPDATE atma_connections SET revoked_at=now() WHERE id=%s AND revoked_at IS NULL RETURNING id", (args.id,))
        print("Revoked" if rows else "No active connection with that ID")
    else:
        from local_server import serve
        serve(args.transport)


if __name__ == "__main__":
    main()
