"""Local installer entry point for granting, revoking and serving Atma agent connections."""
import argparse
import datetime
import getpass
import ipaddress
import json
import os
import secrets
import sys
from pathlib import Path

from local import ROOT, runtime_env

# A caller may point the bridge at another Atma database (the one its CLI uses, say), as atma/bin/atma
# allows. Everything else comes from this checkout's runtime.
KEEP = ("ATMA_DATABASE_URL", "ATMA_OWNER_ID")
ALLOW_CHOICES = ("read", "manage", "check_in", "confirm", "log_external")
EXPORT_FORMATS = ("remote-mcp", "mcp-json", "env", "curl", "bundle")


def environment(current=None):
    current = os.environ if current is None else current
    env = runtime_env()
    env.update({key: current[key] for key in KEEP if current.get(key)})
    return env


def _write_private(path, data):
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600), "wb") as out:
        out.write(data)


def _write_atomic_private(path, text):
    """Write text atomically to path with 0o600 permissions (never world-readable)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def issue_tls(names, directory):
    """A private CA (kept in directory) and a server certificate for names, for serving on a LAN.

    The CA may only vouch for .local and localhost names, plus any DNS name given, so trusting it
    on a client can't be used to impersonate public sites. It places no constraint on IP addresses:
    BoringSSL, which Electron uses, rejects IP name constraints. Rerun to reissue the server
    certificate; the CA is reused, so clients that trust it keep working.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    if not names:
        raise ValueError("Name at least one host or IP address clients will use")
    directory = Path(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    now = datetime.datetime.now(datetime.timezone.utc)
    pem = serialization.Encoding.PEM
    ca_key_path, ca_path = directory/"ca.key", directory/"ca.pem"
    sans, extra = [], []
    for name in names:
        try:
            address = ipaddress.ip_address(name)
        except ValueError:
            sans.append(x509.DNSName(name))
            if not (name == "localhost" or name.endswith(".local")):
                extra.append(x509.DNSName(name))
            continue
        sans.append(x509.IPAddress(address))
    if ca_key_path.exists() and ca_path.exists():
        ca_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), None)
        ca = x509.load_pem_x509_certificate(ca_path.read_bytes())
    else:
        ca_key = ec.generate_private_key(ec.SECP256R1())
        permitted = [x509.DNSName("local"), x509.DNSName("localhost"), *extra]
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Atma private LAN CA")])
        ca = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
              .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
              .not_valid_before(now - datetime.timedelta(minutes=5))
              .not_valid_after(now + datetime.timedelta(days=3650))
              .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
              .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False, key_encipherment=False,
                                           data_encipherment=False, key_agreement=False, key_cert_sign=True,
                                           crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
              .add_extension(x509.NameConstraints(permitted_subtrees=permitted, excluded_subtrees=None), critical=True)
              .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
              .sign(ca_key, hashes.SHA256()))
        _write_private(ca_key_path, ca_key.private_bytes(pem, serialization.PrivateFormat.PKCS8,
                                                         serialization.NoEncryption()))
        ca_path.write_bytes(ca.public_bytes(pem))
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])]))
            .issuer_name(ca.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=825))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                         crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    _write_private(directory/"server.key", key.private_bytes(pem, serialization.PrivateFormat.PKCS8,
                                                             serialization.NoEncryption()))
    (directory/"server.pem").write_bytes(cert.public_bytes(pem) + ca.public_bytes(pem))
    return directory/"ca.pem", directory/"server.pem", directory/"server.key"


def format_export_bundle(
    fmt,
    *,
    name,
    connection_id,
    token,
    permissions,
    mcp_url,
    rest_base,
    expires_at=None,
    ca_fingerprint=None,
):
    """Render a scoped credential bundle for hosted bots and remote MCP clients."""
    perms = sorted({"read", *permissions})
    remote_mcp = {
        "name": name,
        "connection_id": connection_id,
        "mcp_url": mcp_url,
        "rest_base": rest_base,
        "headers": {"Authorization": f"Bearer {token}"},
        "permissions": perms,
        "expires_at": expires_at,
        "ca_fingerprint": ca_fingerprint,
    }
    mcp_json = {
        "mcpServers": {
            "atma": {
                "url": mcp_url,
                "headers": {"Authorization": f"Bearer {token}"},
            }
        }
    }
    env_lines = [
        f"ATMA_MCP_URL={mcp_url}",
        f"ATMA_REST_BASE={rest_base}",
        f"ATMA_TOKEN={token}",
    ]
    if expires_at:
        env_lines.append(f"ATMA_EXPIRES_AT={expires_at}")
    if ca_fingerprint:
        env_lines.append(f"ATMA_CA_FINGERPRINT={ca_fingerprint}")
    env_text = "\n".join(env_lines)
    curl_text = f'curl -H "Authorization: Bearer {token}" {rest_base}/whoami'
    if fmt == "remote-mcp":
        return json.dumps(remote_mcp, indent=2)
    if fmt == "mcp-json":
        return json.dumps(mcp_json, indent=2)
    if fmt == "env":
        return env_text
    if fmt == "curl":
        return curl_text
    if fmt == "bundle":
        return json.dumps({
            "remote-mcp": remote_mcp,
            "mcp-json": mcp_json,
            "env": env_text,
            "curl": curl_text,
        }, indent=2)
    raise ValueError(f"Unsupported format: {fmt}")


def _resolve_bridge(url_arg, ca_fingerprint_arg):
    from local_server import ca_file, fingerprint, public_urls
    urls = public_urls(os.environ.get("ATMA_PUBLIC_URL"))
    raw = url_arg or (urls[0] if urls else "https://HOST:PORT")
    base = raw.rstrip("/").removesuffix("/mcp")
    ca_fp = ca_fingerprint_arg
    if ca_fp is None:
        ca = ca_file()
        if ca:
            ca_fp = fingerprint(ca.read_text())
    return base + "/mcp", base + "/api", ca_fp


def list_connections(connections_mod, *, as_json=False):
    """Print each granted connection with lifecycle status, last_used_at, and expires_at."""
    rows = connections_mod.list_connections()
    if as_json:
        print(json.dumps(rows, indent=2))
        return
    for row in rows:
        last_used = row["last_used_at"] or "never"
        expires = row["expires_at"] or "never"
        print(
            row["id"],
            row["name"],
            ",".join(row["permissions"]),
            row["status"],
            f"last_used={last_used}",
            f"expires={expires}",
        )


def list_invites(connections_mod, *, as_json=False, include_expired=True):
    """Print pairing invites (pending, redeemed, expired) without exposing secrets."""
    rows = connections_mod.list_invites(include_expired=include_expired)
    if as_json:
        print(json.dumps(rows, indent=2))
        return
    for row in rows:
        redeemed = row["redeemed_at"] or "no"
        conn_id = row["connection_id"] or "-"
        print(
            row["id"],
            row["name"],
            ",".join(row["permissions"]),
            row["status"],
            f"expires={row['expires_at']}",
            f"redeemed={redeemed}",
            f"connection={conn_id}",
        )


def list_web_users(web_auth_mod, *, as_json=False):
    """Print web sign-in users (role, status, last login) without exposing password hashes."""
    rows = web_auth_mod.list_web_users()
    if as_json:
        print(json.dumps(rows, indent=2))
        return
    for row in rows:
        status = "active" if row["is_active"] else "disabled"
        last_login = row["last_login_at"] or "never"
        parts = [
            row["username"],
            row["role"],
            status,
            ",".join(row["permissions"]),
            f"last_login={last_login}",
        ]
        if row["display_name"]:
            parts.append(f"display_name={row['display_name']}")
        print(*parts)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    grant = sub.add_parser("grant")
    grant.add_argument("name")
    grant.add_argument("--allow", choices=ALLOW_CHOICES, nargs="+", default=["read"])
    grant.add_argument("--file", type=Path, required=True)
    grant.add_argument("--expires-in", help="optional lifetime, e.g. 30d, 24h, 12h")

    export = sub.add_parser("export", help="grant a scoped connection and emit a hosted-bot/MCP config bundle")
    export.add_argument("name", help="connection name, e.g. hosted-bot")
    export.add_argument("--allow", choices=ALLOW_CHOICES, nargs="+", default=["read"])
    export.add_argument("--url", help="the bridge URL clients use (default: the first ATMA_PUBLIC_URL)")
    export.add_argument("--expires-in", help="optional lifetime, e.g. 30d, 24h, 12h")
    export.add_argument("--ca-fingerprint", help="optional private CA SHA-256 fingerprint")
    export.add_argument("--format", choices=EXPORT_FORMATS, default="remote-mcp")
    export.add_argument("--out", type=Path, help="write bundle atomically (0600) to this file instead of stdout")

    rotate = sub.add_parser("rotate", help="atomically replace a connection's bearer token")
    rotate.add_argument("target", help="connection UUID or unique active connection name")
    rotate.add_argument("--url", help="the bridge URL clients use (default: the first ATMA_PUBLIC_URL)")
    rotate.add_argument("--expires-in", help="optional new lifetime, e.g. 30d, 24h, 12h (omit to keep current)")
    rotate.add_argument("--ca-fingerprint", help="optional private CA SHA-256 fingerprint")
    rotate.add_argument("--format", choices=EXPORT_FORMATS, default="remote-mcp")
    rotate.add_argument("--out", type=Path, help="write rotated bundle atomically (0600) to this file instead of stdout")

    invite = sub.add_parser("invite", help="issue a one-time pairing code a client redeems for its own credential")
    invite.add_argument("name", help="what this connection will be called, e.g. phone or laptop-claude-code")
    invite.add_argument("--allow", choices=ALLOW_CHOICES, nargs="+", default=["read"])
    invite.add_argument("--minutes", type=int, default=15, help="how long the code stays valid (default 15)")
    invite.add_argument("--passkey", action="store_true",
                        help="only redeem this invite by enrolling a passkey in the web app")
    invite.add_argument("--url", help="the bridge URL clients use (default: the first ATMA_PUBLIC_URL)")
    invite.add_argument("--ca", type=Path, help="the private CA clients pin (default: ATMA_TLS_CA, or ca.pem "
                                                "beside ATMA_TLS_CERT); omit for a publicly trusted certificate")

    invites = sub.add_parser("invites", help="list pairing invites (pending, redeemed, expired)")
    invites.add_argument("--json", action="store_true", dest="as_json", help="output JSON")
    invites.add_argument("--active-only", action="store_true", help="hide expired unredeemed invites")

    lst = sub.add_parser("list", help="list granted agent connections")
    lst.add_argument("--json", action="store_true", dest="as_json", help="output JSON")

    sub.add_parser("revoke").add_argument("id")

    set_pw = sub.add_parser("set-password", help="create or update a web sign-in user password")
    set_pw.add_argument("username", help="login username or email (2-120 chars)")
    set_pw.add_argument("--role", choices=("owner", "viewer"), default="owner",
                        help="account role (default: owner)")
    set_pw.add_argument("--display-name", default="", help="optional display name")
    set_pw.add_argument("--password-stdin", action="store_true",
                        help="read password from stdin instead of prompting")

    users = sub.add_parser("users", help="list web sign-in users")
    users.add_argument("--json", action="store_true", dest="as_json", help="output JSON")

    disable_user = sub.add_parser("disable-user",
                                  help="disable a web sign-in user and revoke their web sessions")
    disable_user.add_argument("username", help="username to disable")

    sub.add_parser("serve").add_argument("--transport", choices=("stdio","streamable-http"), default="stdio")
    tls = sub.add_parser("tls", help="issue a private CA and server certificate for serving on a LAN")
    tls.add_argument("names", nargs="+", help="host names and IP addresses clients will connect to")
    tls.add_argument("--dir", type=Path, required=True, help="private directory for the CA and certificate")
    return parser


def _parse_expires_in(connections_mod, value):
    if not value:
        return None
    return datetime.datetime.now(datetime.timezone.utc) + connections_mod.parse_duration(value)


def dispatch(args, parser):
    """Run one subcommand. Each action is named; nothing falls through to serve."""
    if args.action == "tls":
        ca, cert, key = issue_tls(args.names, args.dir)
        print(f"Trust {ca} on each client. Serve with ATMA_TLS_CERT={cert} ATMA_TLS_KEY={key}")
        return
    if args.action not in {
        "grant", "export", "rotate", "invite", "invites", "list", "revoke",
        "set-password", "users", "disable-user", "serve",
    }:
        parser.error(f"unhandled command: {args.action}")
    os.environ.update(environment())
    sys.path[:0] = [str(ROOT/"atma/api"), str(ROOT/"atma/mcp")]
    from utils import connections, web_auth
    from utils.db import db
    if args.action == "grant":
        expires_at = _parse_expires_in(connections, args.expires_in)
        # Exclusive creation protects existing credentials and sets permissions at creation time.
        with os.fdopen(os.open(args.file, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600), "w") as out:
            try:
                with db.cursor() as cur:
                    ident, secret = connections.issue(args.name, args.allow, expires_at=expires_at, cursor=cur)
                    out.write(secret + "\n")
                    out.flush()
                    os.fsync(out.fileno())
            except BaseException:
                args.file.unlink(missing_ok=True)
                raise
        print(f"Granted {ident}. Credential saved in {args.file}")
    elif args.action == "export":
        expires_at = _parse_expires_in(connections, args.expires_in)
        mcp_url, rest_base, ca_fp = _resolve_bridge(args.url, args.ca_fingerprint)
        with db.cursor() as cur:
            ident, secret = connections.issue(args.name, args.allow, expires_at=expires_at, cursor=cur)
            rendered = format_export_bundle(
                args.format,
                name=args.name.strip(),
                connection_id=ident,
                token=secret,
                permissions=args.allow,
                mcp_url=mcp_url,
                rest_base=rest_base,
                expires_at=expires_at.isoformat() if expires_at else None,
                ca_fingerprint=ca_fp,
            )
            if args.out:
                _write_atomic_private(args.out, rendered + "\n")
        if args.out:
            print(args.out)
        else:
            print(rendered)
    elif args.action == "rotate":
        mcp_url, rest_base, ca_fp = _resolve_bridge(args.url, args.ca_fingerprint)
        rotate_kwargs = {}
        if args.expires_in is not None:
            rotate_kwargs["expires_at"] = _parse_expires_in(connections, args.expires_in)
        try:
            with db.cursor() as cur:
                rotated = connections.rotate_connection(args.target, cursor=cur, **rotate_kwargs)
                rendered = format_export_bundle(
                    args.format,
                    name=rotated["name"],
                    connection_id=rotated["id"],
                    token=rotated["token"],
                    permissions=rotated["permissions"],
                    mcp_url=mcp_url,
                    rest_base=rest_base,
                    expires_at=rotated["expires_at"],
                    ca_fingerprint=ca_fp,
                )
                if args.out:
                    _write_atomic_private(args.out, rendered + "\n")
        except ValueError as err:
            print(f"atma_agent: {err}", file=sys.stderr)
            raise SystemExit(1) from err
        if args.out:
            print(args.out)
        else:
            print(rendered)
    elif args.action == "invite":
        from local_server import ca_file, fingerprint, public_urls
        with db.cursor() as cur:
            _, code, expires = connections.invite(args.name, args.allow, minutes=args.minutes,
                                                   passkey_only=args.passkey, cursor=cur)
        urls = public_urls(os.environ.get("ATMA_PUBLIC_URL"))
        url = (args.url or (urls[0] if urls else "https://HOST:PORT")).removesuffix("/mcp")
        ca = args.ca or ca_file()
        pin = f" --fingerprint {fingerprint(ca.read_text())}" if ca else ""
        print(f"Pairing code for {args.name!r}: {code}  (one use, until {expires.astimezone():%H:%M %Z})")
        print(f"Permissions: {', '.join(sorted({'read', *args.allow}))}")
        if args.passkey:
            print(f"Open {url}/app/ and use the code to enroll a passkey.")
        else:
            print("On the client, with atma/mcp/atma_pair.py from this repository (Python 3.9+, nothing to install):")
            print(f"  python3 atma_pair.py {url} {code}{pin} --client claude-code")
            print("An agent can run that command itself. Send the code over a private channel.")
        list_connections(connections)
    elif args.action == "invites":
        list_invites(connections, as_json=args.as_json, include_expired=not args.active_only)
    elif args.action == "list":
        list_connections(connections, as_json=args.as_json)
    elif args.action == "revoke":
        rows = db.query("UPDATE atma_connections SET revoked_at=now() WHERE id=%s AND revoked_at IS NULL RETURNING id", (args.id,))
        print("Revoked" if rows else "No active connection with that ID")
    elif args.action == "set-password":
        if args.password_stdin:
            password = sys.stdin.readline().rstrip("\r\n")
        else:
            password = getpass.getpass("Password: ")
            confirm = getpass.getpass("Confirm password: ")
            if password != confirm:
                print("atma_agent: passwords do not match", file=sys.stderr)
                raise SystemExit(1)
        try:
            saved = web_auth.upsert_web_user(
                args.username,
                password,
                role=args.role,
                display_name=args.display_name,
            )
        except ValueError as err:
            print(f"atma_agent: {err}", file=sys.stderr)
            raise SystemExit(1) from err
        print(
            f"Saved web user {saved['username']} "
            f"(role={saved['role']}, permissions={','.join(saved['permissions'])})"
        )
    elif args.action == "users":
        list_web_users(web_auth, as_json=args.as_json)
    elif args.action == "disable-user":
        try:
            disabled = web_auth.disable_web_user(args.username)
        except ValueError as err:
            print(f"atma_agent: {err}", file=sys.stderr)
            raise SystemExit(1) from err
        if disabled:
            print(f"Disabled {args.username.strip().lower()} and revoked active web sessions")
        else:
            print(f"No web user found: {args.username}")
    elif args.action == "serve":
        from local_server import serve
        serve(args.transport)
    else:
        parser.error(f"unhandled command: {args.action}")


def main(argv=None):
    parser = build_parser()
    dispatch(parser.parse_args(argv), parser)


if __name__ == "__main__":
    main()
