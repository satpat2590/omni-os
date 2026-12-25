"""core/bin/omni-job points Python at this checkout's core and lib/src."""
import subprocess
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]


def test_omni_job_pythonpath_includes_lib_src(tmp_path):
    home = tmp_path / "home"
    core = home / "omni" / "core"
    lib_src = home / "omni" / "lib" / "src"
    bindir = core / ".venv" / "bin"
    bindir.mkdir(parents=True)
    lib_src.mkdir(parents=True)
    python = bindir / "python"
    # The startup probe is `python -I -c ...` (isolated, so it ignores PYTHONPATH).
    # A successful probe then execs `python -m omni_core.cli run JOB`, which sees PYTHONPATH.
    python.write_text(
        "#!/bin/sh\n"
        "case \" $* \" in\n"
        "  *\" -c \"*) exit 0 ;;\n"
        "esac\n"
        "printf '%s\\n' \"$PYTHONPATH\"\n"
    )
    python.chmod(0o755)
    result = subprocess.run(
        [str(CORE / "bin" / "omni-job"), "sample-job", "--", "true"],
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    parts = [Path(part) for part in result.stdout.strip().split(":")]
    assert parts == [core, lib_src]
