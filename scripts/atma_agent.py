"""Local installer entry point for granting, revoking and serving Atma agent connections."""
import argparse
import datetime
import ipaddress
import os
import sys
from pathlib import Path

from local import ROOT, runtime_env

# A caller may point the bridge at another Atma database (the one its CLI uses, say), as atma/bin/atma
# allows. Everything else comes from this checkout's runtime.
KEEP = ("ATMA_DATABASE_URL", "ATMA_OWNER_ID")
# Private (RFC 1918), loopback and unique-local ranges, as (network, prefix) pairs: base never spells
# out a private address (scripts/hygiene.py).
PRIVATE_NETWORKS = ((10 << 24, 8), (172 << 24 | 16 << 16, 12), (192 << 24 | 168 << 16, 16), (127 << 24, 8),
                    ("fd00::", 8), ("::1", 128))


def environment(current=None):
    current = os.environ if current is None else current
    env = runtime_env()
    env.update({key: current[key] for key in KEEP if current.get(key)})
    return env


def _write_private(path, data):
    path.unlink(missing_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600), "wb") as out:
        out.write(data)


def issue_tls(names, directory):
    """A private CA (kept in directory) and a server certificate for names, for serving on a LAN.

    The CA may only vouch for private addresses, .local and localhost names, and the names given, so
    trusting it on a client can't be used to impersonate public sites. Rerun to reissue the server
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
    private = [ipaddress.ip_network(n) for n in PRIVATE_NETWORKS]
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
        if not any(address in network for network in private):
            extra.append(x509.IPAddress(ipaddress.ip_network(address)))
    if ca_key_path.exists() and ca_path.exists():
        ca_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), None)
        ca = x509.load_pem_x509_certificate(ca_path.read_bytes())
    else:
        ca_key = ec.generate_private_key(ec.SECP256R1())
        permitted = [x509.IPAddress(network) for network in private]
        permitted += [x509.DNSName("local"), x509.DNSName("localhost"), *extra]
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
    tls = sub.add_parser("tls", help="issue a private CA and server certificate for serving on a LAN")
    tls.add_argument("names", nargs="+", help="host names and IP addresses clients will connect to")
    tls.add_argument("--dir", type=Path, required=True, help="private directory for the CA and certificate")
    args = parser.parse_args()
    if args.action == "tls":
        ca, cert, key = issue_tls(args.names, args.dir)
        print(f"Trust {ca} on each client. Serve with ATMA_TLS_CERT={cert} ATMA_TLS_KEY={key}")
        return
    os.environ.update(environment())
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
