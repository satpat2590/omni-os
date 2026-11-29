"""The public-hygiene scan and the commit-trailer check that CI runs on every pull request."""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_trailers  # noqa: E402
import hygiene  # noqa: E402


def _scan(tmp_path, text, **extra):
    f = tmp_path / "sample.md"
    f.write_text(text)
    return [name for _, _, name, _ in hygiene.scan([str(f)], {**hygiene.CHECKS, **extra})]


@pytest.mark.parametrize("text, finding", [
    ("contact: someone@gmail.com", "personal email"),
    ("db = postgresql://atma:hunter22@127.0.0.1:5432/atma", "credentials in a URL"),
    ("key = sk-ant-" + "a" * 24, "API token"),
    ("cd /Users/alice/omni", "home path"),
    ("ssh into 192.168.1.20", "private address"),
    ("-----BEGIN OPENSSH PRIVATE KEY-----", "private key"),
    ("the dev checkout is omnidev", "account name"),
    ("login omnisatya", "account name"),
    ("ask satya", "account name"),
    ("Account: Omnidev", "account name"),
])
def test_each_kind_of_leak_is_found(tmp_path, text, finding):
    assert _scan(tmp_path, text) == [finding]


@pytest.mark.parametrize("text", [
    "dev@example.com and 1234+bot@users.noreply.github.com",
    'ATMA_DATABASE_URL="postgresql://atma:…@127.0.0.1:5432/atma"',
    "postgresql:///postgres?host=$HOME/pgdata&port=5434",
    "the shared repo at /Users/Shared/omni-os.git",
    "ATMA_TEST_SERVER_URL=postgresql://postgres:${PGPASSWORD}@localhost/postgres",
    "the omni platform and an omnibus edit",
    "satisfaction is not an account, nor is satyamini",
])
def test_placeholders_and_conventions_are_not_findings(tmp_path, text):
    assert _scan(tmp_path, text) == []


def test_a_machine_can_add_private_patterns_without_publishing_them(tmp_path, monkeypatch):
    patterns = tmp_path / "private.txt"
    patterns.write_text("# owner's names\n\\bAlice\\b\n")
    monkeypatch.setenv("OMNI_HYGIENE_EXTRA", str(patterns))
    assert _scan(tmp_path, "Alice's tasks", **hygiene.extra_patterns()) == ["machine pattern 1"]


@pytest.mark.skipif(
    (ROOT / "core" / "registry.yaml").exists(),
    reason="instance branch (core/registry.yaml present); repository hygiene check is base-only",
)
def test_the_repository_itself_is_clean(monkeypatch):
    monkeypatch.chdir(ROOT)
    assert hygiene.main([]) == 0


def _git(repo, *args, **env):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com", **env}).stdout


def test_trailers_are_required_on_every_change_but_not_on_merges(tmp_path, capsys, monkeypatch):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "work")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "good\n\nCard: OMNI-12\nAgent: codex")
    monkeypatch.chdir(repo)
    assert check_trailers.main(["main..work"]) == 0
    _git(repo, "commit", "-q", "--allow-empty", "-m", "no trailers here")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "half\n\nCard: OMNI-3")
    assert check_trailers.main(["main..work"]) == 1
    out = capsys.readouterr().out
    assert "no trailers here" in out and "missing: Card, Agent" in out and "missing: Agent" in out
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge without trailers", "work")
    assert check_trailers.main(["HEAD^1..HEAD^2"]) == 1          # the branch's own commits still count
    assert "merge without trailers" not in capsys.readouterr().out


def _synthetic_leaks():
    """Stand-ins that match the public checks.

    The account token is taken from that check's pattern. The mailbox, home
    directory, and address are assembled so this file does not spell a machine
    account or those literals.
    """
    account_pattern = hygiene.CHECKS["account name"]
    account = re.search(r"\(\?:([^)]+)\)", account_pattern).group(1).split("|")[0]
    email_pattern = hygiene.CHECKS["personal email"]
    host = re.search(r"@\(([^)]+)\)", email_pattern).group(1).split("|")[0]
    tld = re.search(r"\\\.\(([^)]+)\)", email_pattern).group(1).split("|")[0]
    email = f"zz-fixture@{host}.{tld}"
    home_kinds = re.search(r"/\(([^)]+)\)/", hygiene.CHECKS["home path"]).group(1).split("|")
    assert home_kinds[-1] == "home"
    home = "/home/zz-fixture/app/"
    address = ".".join(("10", "254", "254", "254"))
    leaks = {"account name": account, "personal email": email, "home path": home, "private address": address}
    for name, text in leaks.items():
        assert re.search(hygiene.CHECKS[name], text), name
        for other, pattern in hygiene.CHECKS.items():
            if other != name:
                assert re.search(pattern, text) is None, (name, other)
    return leaks


def _write(root, rel, text):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


# Same file as docs/INSTANCE.md, including spellings that only collapse "." or "..".
_INSTANCE_NOTES_PATHS = [
    "docs/INSTANCE.md",
    "./docs/INSTANCE.md",
    "docs/./INSTANCE.md",
    "docs//INSTANCE.md",
    "docs/foo/../INSTANCE.md",
]

# Other files, including ones under docs/ and paths that merely look like the notes file.
_OTHER_PATHS = [
    "INSTANCE.md",
    "docs/OTHER.md",
    "docs/instance.md",
    "docs/INSTANCE.MD",
    "docs/INSTANCE.md.bak",
    "docs/INSTANCE.md.txt",
    "docs/INSTANCE.markdown",
    "docs/notes/INSTANCE.md",
    "docs/INSTANCE.md/nested.md",
    "docs/foo/INSTANCE.md",
    "other/docs/INSTANCE.md",
    "Docs/INSTANCE.md",
    "doc/INSTANCE.md",
    "docs/INSTANCE.md ",
    "docs\\INSTANCE.md",
]


@pytest.mark.parametrize("rel", _INSTANCE_NOTES_PATHS)
def test_instance_notes_may_name_accounts(tmp_path, monkeypatch, rel):
    leaks = _synthetic_leaks()
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, rel, leaks["account name"] + "\n" + leaks["account name"].upper() + "\n")
    assert [name for _, _, name, _ in hygiene.scan([rel], hygiene.CHECKS)] == []


def test_instance_notes_still_flag_every_other_check(tmp_path, monkeypatch):
    leaks = _synthetic_leaks()
    text = "\n".join([
        leaks["account name"],
        leaks["account name"].upper(),
        leaks["personal email"],
        leaks["home path"],
        leaks["private address"],
        leaks["account name"] + " " + leaks["personal email"],
        "FIXTURE_MACHINE",
    ]) + "\n"
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "docs/INSTANCE.md", text)
    checks = {**hygiene.CHECKS, "machine pattern 1": r"\bFIXTURE_MACHINE\b"}
    found = [name for _, _, name, _ in hygiene.scan(["docs/INSTANCE.md"], checks)]
    assert found == ["personal email", "home path", "private address", "personal email", "machine pattern 1"]


@pytest.mark.parametrize("rel", _OTHER_PATHS)
def test_account_names_still_fail_in_every_other_path(tmp_path, monkeypatch, rel):
    leaks = _synthetic_leaks()
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, rel, leaks["account name"] + "\n")
    assert [name for _, _, name, _ in hygiene.scan([rel], hygiene.CHECKS)] == ["account name"]


def test_an_absolute_instance_notes_path_is_not_exempt(tmp_path, monkeypatch):
    leaks = _synthetic_leaks()
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "docs" / "INSTANCE.md"
    _write(tmp_path, "docs/INSTANCE.md", leaks["account name"] + "\n")
    assert [name for _, _, name, _ in hygiene.scan([str(path)], hygiene.CHECKS)] == ["account name"]


def test_a_path_that_escapes_the_repo_root_is_not_exempt(tmp_path, monkeypatch):
    leaks = _synthetic_leaks()
    repo = tmp_path / "repo"
    repo.mkdir()
    _write(tmp_path, "outside/docs/INSTANCE.md", leaks["account name"] + "\n")
    monkeypatch.chdir(repo)
    found = [name for _, _, name, _ in hygiene.scan(["../outside/docs/INSTANCE.md"], hygiene.CHECKS)]
    assert found == ["account name"]


@pytest.mark.skipif(
    (ROOT / "core" / "registry.yaml").exists(),
    reason="instance branch (core/registry.yaml present); instance notes belong there",
)
def test_base_does_not_ship_instance_notes():
    tracked = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "--", "docs/INSTANCE.md"],
        check=True, capture_output=True, text=True,
    ).stdout
    assert tracked == ""
