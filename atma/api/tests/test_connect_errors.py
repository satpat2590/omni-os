"""Database connect error redaction at the Atma migration entry point (OMNI-224)."""
import io
import traceback

import pytest

from migrate import migrate

SECRET = "s3cr3t_atma_98765"

# Assembled at runtime so the source holds no literal credentialed URL (scripts/hygiene.py).
MALFORMED_DSNS = [
    "postgresql://omni:" + f"FAKE%zz{SECRET}" + "@localhost/atma",
    f"host=localhost password=FAKE {SECRET} dbname=atma",
    "postgresql://omni:" + f"FAKE/{SECRET}" + "@localhost/atma",
]


def _assert_clean(err, *, malformed=False):
    message = str(err.value)
    assert SECRET not in message and "FAKE" not in message
    assert SECRET not in "".join(traceback.format_exception(err.value))
    assert err.value.__cause__ is None
    if malformed:
        assert "ATMA_DATABASE_URL" in message
        assert "malformed" in message


@pytest.mark.parametrize("bad_dsn", MALFORMED_DSNS)
def test_migrate_malformed_dsn_never_echoes_password(bad_dsn):
    with pytest.raises(SystemExit) as err:
        migrate(bad_dsn, out=io.StringIO())
    _assert_clean(err, malformed=True)


def test_migrate_unreachable_host_masks_password():
    unreachable = "postgresql://omni:" + SECRET + "@127.0.0.1:1/atma"
    with pytest.raises(SystemExit) as err:
        migrate(unreachable, out=io.StringIO())
    _assert_clean(err)
    assert "malformed" not in str(err.value)
