"""Security tests for Ledger connection error formatting (OMNI-211)."""
from __future__ import annotations

import psycopg2
import pytest

from omni_core.ledger import Ledger, LedgerError, safe_connect_reason

SECRET = "s3cr3t_tok_98765"

# Assembled at runtime so the source holds no literal credentialed URL (scripts/hygiene.py).
MALFORMED_DSNS = [
    "postgresql://omni:" + f"FAKE%zz{SECRET}" + "@localhost/omni",
    f"host=localhost password=FAKE {SECRET} dbname=omni",
    "postgresql://omni:" + f"FAKE/{SECRET}" + "@localhost/omni",
]


@pytest.mark.parametrize("bad_dsn", MALFORMED_DSNS)
def test_ledger_malformed_dsn_never_echoes_password(bad_dsn):
    with pytest.raises(LedgerError) as err:
        Ledger(bad_dsn).ping()
    msg = str(err.value)
    assert SECRET not in msg
    assert "FAKE" not in msg
    assert "OMNI_DATABASE_URL" in msg
    assert "malformed" in msg
    assert err.value.__cause__ is None


def test_ledger_malformed_env_dsn_never_echoes_password(monkeypatch):
    bad_dsn = "postgresql://omni:" + f"FAKE%zz{SECRET}" + "@localhost/omni"
    monkeypatch.setenv("OMNI_DATABASE_URL", bad_dsn)
    with pytest.raises(LedgerError) as err:
        Ledger().ping()
    msg = str(err.value)
    assert SECRET not in msg
    assert "FAKE" not in msg
    assert "OMNI_DATABASE_URL" in msg
    assert "malformed" in msg
    assert err.value.__cause__ is None


def test_ledger_unreachable_host_never_echoes_password():
    unreachable_dsn = "postgresql://omni:" + SECRET + "@127.0.0.1:1/omni"
    with pytest.raises(LedgerError) as err:
        Ledger(unreachable_dsn).ping()
    msg = str(err.value)
    assert SECRET not in msg
    assert "malformed" not in msg
    assert err.value.__cause__ is None


def test_safe_connect_reason_masks_parsed_password_in_other_errors():
    dsn_url = "postgresql://omni:" + SECRET + "@127.0.0.1:1/omni"
    exc = psycopg2.OperationalError(f"authentication failed using {SECRET}\nsecond line")
    reason = safe_connect_reason(exc, dsn_url)
    assert SECRET not in reason
    assert reason == "authentication failed using ***"


def test_safe_connect_reason_falls_back_when_dsn_unparseable():
    bad_dsn = "postgresql://omni:" + f"FAKE%zz{SECRET}" + "@localhost/omni"
    exc = psycopg2.OperationalError(f"unexpected transport failure echoing {SECRET}")
    reason = safe_connect_reason(exc, bad_dsn)
    assert reason == "connection failed"
    assert SECRET not in reason


def test_safe_connect_reason_honors_custom_env_var_name():
    bad_dsn = f"host=localhost password=FAKE {SECRET} dbname=omni"
    exc = psycopg2.OperationalError(f'missing "=" after "{SECRET}" in connection info string')
    reason = safe_connect_reason(exc, bad_dsn, env_var="CUSTOM_DB_URL")
    assert reason == "the database URL (CUSTOM_DB_URL) is malformed"
    assert SECRET not in reason
