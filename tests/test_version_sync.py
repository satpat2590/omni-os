"""scripts/version_sync.py: the web app and the desktop shell carry VERSION, the release number."""
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import version_sync  # noqa: E402

FILES = sorted({rel for rel, _ in version_sync.TARGETS})


@pytest.fixture
def tree(tmp_path):
    """A copy of this checkout's versioned files, so the test edits real formats."""
    for rel in FILES + ["VERSION"]:
        dest = tmp_path / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, dest)
    return tmp_path


def test_this_checkout_is_in_step():
    assert version_sync.check() == []


def test_check_names_every_file_that_drifted_and_write_fixes_only_the_version(tree):
    before = {rel: (tree / rel).read_text() for rel in FILES}
    (tree / "VERSION").write_text("7.8.9\n")

    assert {rel for rel, _ in version_sync.check(tree)} == set(FILES)
    assert set(version_sync.write(tree)) == set(FILES)
    assert version_sync.check(tree) == []
    assert all(have == "7.8.9" for _, have in version_sync.found(tree))

    old = version_sync.release(ROOT)
    for rel in FILES:
        after = (tree / rel).read_text()
        # Only the version fields changed: putting the old number back restores the file exactly.
        assert after.replace('"7.8.9"', f'"{old}"') == before[rel], rel
    assert version_sync.write(tree) == []


def test_write_leaves_other_versions_alone(tree):
    lock = (tree / "web/package-lock.json").read_text()
    dependency_versions = lock.count('"version":') - 2
    (tree / "VERSION").write_text("7.8.9\n")
    version_sync.write(tree)
    after = (tree / "web/package-lock.json").read_text()
    assert after.count('"version": "7.8.9"') == 2
    assert after.count('"version":') - 2 == dependency_versions


def test_keeps_crlf_line_endings_and_changes_only_the_version_lines(tree):
    for rel in FILES:
        path = tree / rel
        path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    before = {rel: (tree / rel).read_bytes() for rel in FILES}
    (tree / "VERSION").write_text("7.8.9\n")

    version_sync.write(tree)

    old = version_sync.release(ROOT).encode()
    for rel in FILES:
        after = (tree / rel).read_bytes()
        assert b"\r\n" in after and b"\n" not in after.replace(b"\r\n", b""), rel
        assert after.replace(b'"7.8.9"', b'"' + old + b'"') == before[rel], rel
    assert version_sync.check(tree) == []


def test_check_exits_1_on_drift_and_0_once_written(tree, capsys):
    (tree / "VERSION").write_text("7.8.9\n")
    assert version_sync.main(["--check"], root=tree) == 1
    assert "web/package.json has" in capsys.readouterr().err
    assert version_sync.main(["--write"], root=tree) == 0
    assert version_sync.main(["--check"], root=tree) == 0


def test_refuses_a_version_that_is_not_semver(tree):
    (tree / "VERSION").write_text("v1.2\n")
    with pytest.raises(SystemExit, match="MAJOR.MINOR.PATCH"):
        version_sync.check(tree)


def test_a_file_without_its_version_field_fails_loudly(tree):
    (tree / "web/src-tauri/Cargo.lock").write_text("# empty\n")
    with pytest.raises(SystemExit, match="Cargo.lock"):
        version_sync.found(tree)
