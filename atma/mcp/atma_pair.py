#!/usr/bin/env python3
"""Pair this machine with an Atma bridge, using a one-time code from the bridge's owner.

    python3 atma_pair.py https://my-mac.local:8766 ABCDE-FGHJK --fingerprint SHA256:AB:CD:... --client claude-code

Standard library only, so it runs on Windows, macOS and Linux (Python 3.9+) and an agent can run it
itself. It:

1. pins the bridge's private CA when you pass --fingerprint (the owner's `atma_agent.py invite`
   prints it): it downloads /.well-known/atma/ca.pem without trusting it, and keeps it only if its
   SHA-256 matches. Without --fingerprint it uses the system's trusted CAs (a tunnel or a public
   certificate);
2. reads /.well-known/atma and redeems the code at /api/pair, over the verified connection.
   Every request sends an explicit User-Agent; Cloudflare answers 403 to Python urllib's default;
3. saves the credential (mode 600) and the CA under --dir, and prints the configuration for your
   client. The credential is never printed.
"""
import argparse
import hashlib
import json
import os
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

CLIENTS = ("claude-code", "claude-desktop", "remote-mcp", "mcp-json", "curl", "env")
LOOPBACK = ("127.0.0.1", "::1", "localhost")
# Same number as the bridge API (local_server.API_VERSION). Duplicated so this file stays stdlib-only.
VERSION = "1.0.0"
# Cloudflare's bot rules (error 1010) block urllib's default "Python-urllib/x.y" User-Agent.
USER_AGENT = f"atma-pair/{VERSION} (+https://github.com/satpat2590/omni-os)"


def default_dir():
    if os.name == "nt":
        return Path(os.environ.get("APPDATA", Path.home())) / "atma"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "atma"


def base_url(value):
    """The bridge's origin from any URL the owner gave (with or without /mcp or a trailing slash)."""
    url = urlsplit(value.strip())
    if url.scheme not in ("https", "http") or not url.hostname or url.username or url.query or url.fragment:
        raise ValueError("Give the bridge's https:// URL")
    if url.scheme == "http" and url.hostname not in LOOPBACK:
        raise ValueError("Pair over HTTPS; plain HTTP is only for this machine (localhost)")
    return f"{url.scheme}://{url.netloc}"


def fingerprint(pem_text):
    der = ssl.PEM_cert_to_DER_cert(pem_text)
    hexed = hashlib.sha256(der).hexdigest().upper()
    return "SHA256:" + ":".join(hexed[i:i+2] for i in range(0, len(hexed), 2))


def same_fingerprint(a, b):
    def norm(value):
        return value.upper().removeprefix("SHA256:").replace(":", "").strip()
    return norm(a) == norm(b)


def _http_error(status, message):
    """Text for a failed bridge call. A 403 is usually a proxy, not a missing bridge."""
    if status == 403:
        return f"{message} (HTTP {status}; Cloudflare or a proxy may be blocking the request)"
    return f"{message} (HTTP {status})"


def _json_dict(text):
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _request(url, *, context, data=None, opener=None):
    """Build and send one bridge request. Every call goes through here so the User-Agent is set."""
    request = urllib.request.Request(
        url, method="POST" if data is not None else "GET",
        data=None if data is None else json.dumps(data).encode(),
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    try:
        with (opener or urllib.request.urlopen)(request, context=context, timeout=20) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(errors="replace")


def pin_ca(base, expected, *, opener=None):
    """Download the bridge's CA without trusting it, and return it only if it is the pinned one."""
    blind = ssl.create_default_context()
    blind.check_hostname = False
    blind.verify_mode = ssl.CERT_NONE
    status, pem = _request(base + "/.well-known/atma/ca.pem", context=blind, opener=opener)
    if status != 200:
        raise RuntimeError(_http_error(status, "The bridge has no private CA to pin") + "; drop --fingerprint")
    if not same_fingerprint(fingerprint(pem), expected):
        raise RuntimeError("The bridge's CA does not match the fingerprint you were given. Stop: you may "
                           "not be talking to your bridge.")
    return pem


def pair(base, code, *, ca_pem=None, opener=None):
    """Redeem the code over a verified connection. Returns the discovery document and the pairing."""
    context = ssl.create_default_context(cadata=ca_pem) if ca_pem else ssl.create_default_context()
    status, text = _request(base + "/.well-known/atma", context=context, opener=opener)
    if status != 200:
        raise RuntimeError(_http_error(status, f"{base} does not look like an Atma bridge"))
    discovery = json.loads(text)
    status, text = _request(discovery["auth"]["pairing"]["url"], context=context, data={"code": code},
                            opener=opener)
    if status != 201:
        raise RuntimeError(_json_dict(text).get("error") or _http_error(status, "Pairing failed"))
    return discovery, json.loads(text) if text else {}


def save(directory, name, credential, ca_pem=None, *, force=False):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "-" for ch in name) or "atma"
    credential_path = directory / f"{safe}.credential"
    flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if force else os.O_EXCL)
    with os.fdopen(os.open(credential_path, flags, 0o600), "w") as out:
        out.write(credential + "\n")
    ca_path = None
    if ca_pem:
        ca_path = directory / "atma-ca.pem"
        ca_path.write_text(ca_pem)
    return credential_path, ca_path


def config(client, mcp_url, rest_base, credential_path, ca_path=None):
    """How to point a client at the bridge. The credential stays in its file; commands read it."""
    windows = os.name == "nt"
    read = f'$(Get-Content "{credential_path}")' if windows else f'$(cat "{credential_path}")'
    trust = ""
    if ca_path:
        trust = (f'$env:NODE_EXTRA_CA_CERTS = "{ca_path}"\n' if windows
                 else f'export NODE_EXTRA_CA_CERTS="{ca_path}"\n')
    if client == "claude-code":
        return (f"{trust}claude mcp add --transport http atma {mcp_url} "
                f'--header "Authorization: Bearer {read}"')
    if client == "claude-desktop":
        env = {"ATMA_AUTH": f"Bearer <the contents of {credential_path}>"}
        if ca_path:
            env["NODE_EXTRA_CA_CERTS"] = str(ca_path)
        snippet = {"mcpServers": {"atma": {"command": "npx", "args": [
            "-y", "mcp-remote", mcp_url, "--header", "Authorization:${ATMA_AUTH}"], "env": env}}}
        return ("Add to claude_desktop_config.json, replacing the placeholder with the credential:\n"
                + json.dumps(snippet, indent=2))
    if client == "remote-mcp":
        snippet = {
            "mcp_url": mcp_url,
            "rest_base": rest_base,
            "headers": {"Authorization": f"Bearer <the contents of {credential_path}>"},
        }
        if ca_path:
            snippet["ca_file"] = str(ca_path)
        return json.dumps(snippet, indent=2)
    if client == "mcp-json":
        snippet = {
            "mcpServers": {
                "atma": {
                    "url": mcp_url,
                    "headers": {"Authorization": f"Bearer <the contents of {credential_path}>"},
                }
            }
        }
        return json.dumps(snippet, indent=2)
    if client == "curl":
        cacert = f' --cacert "{ca_path}"' if ca_path else ""
        return f'curl{cacert} -H "Authorization: Bearer {read}" {rest_base}/whoami'
    if client == "env":
        lines = [f"ATMA_MCP_URL={mcp_url}", f"ATMA_REST_BASE={rest_base}", f"ATMA_CONNECTION_FILE={credential_path}"]
        if ca_path:
            lines.append(f"ATMA_CA_FILE={ca_path}")
        return "\n".join(lines)
    raise ValueError(f"Choose a client: {', '.join(CLIENTS)}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("url", help="the bridge URL the owner gave you")
    parser.add_argument("code", help="the one-time pairing code (XXXXX-XXXXX)")
    parser.add_argument("--fingerprint", help="the bridge CA's SHA-256 fingerprint, to pin a private CA")
    parser.add_argument("--client", choices=CLIENTS + ("all",), default="all")
    parser.add_argument("--dir", type=Path, default=default_dir(), help=f"where to save (default {default_dir()})")
    parser.add_argument("--force", action="store_true", help="replace a credential file of the same name")
    args = parser.parse_args(argv)
    try:
        base = base_url(args.url)
        ca_pem = pin_ca(base, args.fingerprint) if args.fingerprint else None
        discovery, paired = pair(base, args.code, ca_pem=ca_pem)
        credential_path, ca_path = save(args.dir, paired["name"], paired["credential"], ca_pem, force=args.force)
    except (ValueError, RuntimeError, OSError, ssl.SSLError) as error:
        print(f"atma_pair: {error}", file=sys.stderr)
        return 1
    print(f"Paired as {paired['name']!r} ({', '.join(paired['permissions'])}).")
    print(f"Credential: {credential_path}" + (f"\nCA: {ca_path}" if ca_path else ""))
    for client in (CLIENTS if args.client == "all" else (args.client,)):
        print(f"\n# {client}\n" + config(client, paired["mcp_url"], paired["rest_base"], credential_path, ca_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
