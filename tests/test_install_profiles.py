"""Offline unit tests for install profiles, Soul Tree sync (OMNI-48), in-place upgrade, and profile-aware uninstall/release."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import install_profile  # noqa: E402
import local  # noqa: E402
import release  # noqa: E402
import uninstall  # noqa: E402


class RecordingRunner:
    """Offline command runner that records invocations and simulates psql/initdb."""

    def __init__(self, *, existing_dbs: set[str] | None = None):
        self.calls: list[tuple[list[str], dict]] = []
        self.existing_dbs = set(existing_dbs or set())

    def __call__(self, *args, **kwargs):
        cmd = [str(a) for a in args]
        self.calls.append((cmd, kwargs))
        tool = Path(cmd[0]).name
        if tool == "initdb":
            pg_dir = Path(cmd[cmd.index("-D") + 1])
            pg_dir.mkdir(parents=True, exist_ok=True)
            (pg_dir / "PG_VERSION").write_text("17\n")
            (pg_dir / "postgresql.conf").write_text("# test\n")
        if tool == "psql" and "-c" in cmd:
            sql = cmd[cmd.index("-c") + 1]
            for db in ("atma", "omni"):
                if f"datname='{db}'" in sql:
                    out = b"1\n" if db in self.existing_dbs else b""
                    return SimpleNamespace(returncode=0, stdout=out)
        if tool == "createdb":
            self.existing_dbs.add(cmd[1])
        return SimpleNamespace(returncode=0, stdout=b"")


def _fake_status_running(*args, **kwargs):
    return SimpleNamespace(returncode=0)


def _fake_status_stopped(*args, **kwargs):
    return SimpleNamespace(returncode=3)


# --- 1. install_profile.py ---


def test_profile_constants_and_specs():
    assert install_profile.PROFILES == ("atma", "omni")
    assert install_profile.DEFAULT_PROFILE == "omni"

    atma = install_profile.InstallState.for_profile("atma", installed_at="2026-12-06T00:00:00Z")
    assert atma.databases == ("atma",)
    assert atma.venvs == ("api",)
    assert atma.apps == ("Atma.app",)
    assert atma.upgraded_at is None

    omni = install_profile.InstallState.for_profile(
        "omni", installed_at="2026-12-06T00:00:00Z", upgraded_at="2026-12-06T01:00:00Z"
    )
    assert omni.databases == ("atma", "omni")
    assert omni.venvs == ("api", "base")
    assert omni.apps == ("Atma.app", "Omni.app")
    assert omni.upgraded_at == "2026-12-06T01:00:00Z"

    with pytest.raises(ValueError, match="Unknown install profile"):
        install_profile.validate_profile("invalid")


def test_install_state_atomic_roundtrip_and_fallback(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    assert install_profile.read_install_state(root) is None
    assert install_profile.detect_install_profile(root) == "omni"

    original = install_profile.InstallState.for_profile("atma", installed_at="2026-12-06T00:00:00Z")
    marker = install_profile.write_install_state(root, original)
    assert marker == root / ".omni-local" / "install.json"
    assert marker.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(marker.stat().st_mode) == 0o600
    assert not list(marker.parent.glob("*.tmp"))

    loaded = install_profile.read_install_state(root)
    assert loaded == original
    assert install_profile.detect_install_profile(root) == "atma"

    # Corrupted marker falls back cleanly to omni for backward compatibility
    marker.write_text("{not valid json")
    with pytest.raises(ValueError, match="Invalid install state"):
        install_profile.read_install_state(root)
    assert install_profile.detect_install_profile(root) == "omni"


# --- 2. local.py install plans (atma vs omni + Soul Tree sync) ---


def test_atma_profile_install_plan_skips_omni_and_syncs_soul_tree(tmp_path):
    root = tmp_path / "repo"
    state = root / ".omni-local"
    root.mkdir()
    runner = RecordingRunner()
    installed_apps: list[tuple[str, ...]] = []
    scheduled: list[bool] = []
    env = local.runtime_env(state)

    steps = local.plan_install(
        "atma",
        root=root,
        state=state,
        uv="/usr/bin/uv",
        bindir=Path("/pg/bin"),
        env=env,
        static_only=True,
        platform_name="darwin",
        runner=runner,
        status_runner=_fake_status_stopped,
        apps_installer=lambda r, s, apps: installed_apps.append(tuple(apps)),
        schedule_installer=lambda static_only: scheduled.append(static_only),
        autostart_installer=lambda enabled: None,
        service_installer=lambda: None,
    )

    step_names = [s.name for s in steps]
    assert "omni_migrate" not in step_names
    assert "soul_tree_sync" in step_names
    assert "bridge_service" not in step_names
    assert "autostart" in step_names
    assert step_names.index("atma_migrate") < step_names.index("soul_tree_sync")

    local.execute_steps(steps)

    cmds = [cmd for cmd, _ in runner.calls]
    # Only api venv created (with -e lib), never base
    assert any(cmd[:2] == ["/usr/bin/uv", "venv"] and str(state / "api") in cmd for cmd in cmds)
    assert not any(str(state / "base") in " ".join(cmd) for cmd in cmds)
    assert any(
        cmd[:3] == ["/usr/bin/uv", "pip", "install"]
        and str(root / "lib") in cmd
        and str(state / "api/bin/python") in cmd
        for cmd in cmds
    )

    # Only atma DB created, never omni
    created_dbs = [cmd[1] for cmd in cmds if Path(cmd[0]).name == "createdb"]
    assert created_dbs == ["atma"]

    # Soul Tree sync ran with api python and PYTHONPATH
    sync_calls = [(cmd, kw) for cmd, kw in runner.calls if cmd[-4:] == ["-m", "atma.cli", "tree", "sync"]]
    assert len(sync_calls) == 1
    sync_cmd, sync_kw = sync_calls[0]
    assert sync_cmd[0] == str(state / "api/bin/python")
    assert str(root / "lib/src") in sync_kw["env"]["PYTHONPATH"]
    assert str(root / "atma/api") in sync_kw["env"]["PYTHONPATH"]

    # Only Atma.app built, never Omni.app
    assert installed_apps == [("Atma.app",)]
    assert scheduled == [True]

    # .omni-local/install.json written with profile="atma"
    recorded = install_profile.read_install_state(root, state=state)
    assert recorded is not None
    assert recorded.profile == "atma"
    assert recorded.databases == ("atma",)
    assert recorded.venvs == ("api",)
    assert recorded.apps == ("Atma.app",)


def test_omni_profile_install_plan_includes_base_lib_and_soul_tree(tmp_path):
    root = tmp_path / "repo"
    state = root / ".omni-local"
    root.mkdir()
    runner = RecordingRunner()
    installed_apps: list[tuple[str, ...]] = []
    scheduled: list[bool] = []
    env = local.runtime_env(state)

    steps = local.plan_install(
        "omni",
        root=root,
        state=state,
        uv="/usr/bin/uv",
        bindir=Path("/pg/bin"),
        env=env,
        platform_name="darwin",
        runner=runner,
        status_runner=_fake_status_running,
        apps_installer=lambda r, s, apps: installed_apps.append(tuple(apps)),
        schedule_installer=lambda static_only: scheduled.append(static_only),
        autostart_installer=lambda enabled: None,
        service_installer=lambda: None,
    )

    step_names = [s.name for s in steps]
    assert "omni_migrate" in step_names
    assert "soul_tree_sync" in step_names
    assert "bridge_service" not in step_names
    assert "autostart" in step_names
    local.execute_steps(steps)

    cmds = [cmd for cmd, _ in runner.calls]
    # Both api and base venvs installed, and base includes -e lib
    base_pip = [
        cmd for cmd in cmds
        if cmd[:3] == ["/usr/bin/uv", "pip", "install"] and str(state / "base/bin/python") in cmd
    ]
    assert len(base_pip) == 1
    assert "-e" in base_pip[0]
    assert str(root / "core") in base_pip[0]
    assert str(root / "lib") in base_pip[0]

    # Both DBs created
    created_dbs = [cmd[1] for cmd in cmds if Path(cmd[0]).name == "createdb"]
    assert created_dbs == ["atma", "omni"]

    # Soul Tree sync + omni migrate both ran
    assert any(cmd[-4:] == ["-m", "atma.cli", "tree", "sync"] for cmd in cmds)
    assert any(cmd == [str(state / "base/bin/omni"), "migrate"] for cmd in cmds)

    # Both apps installed on macOS
    assert installed_apps == [("Atma.app", "Omni.app")]
    assert scheduled == [False]

    recorded = install_profile.read_install_state(root, state=state)
    assert recorded is not None
    assert recorded.profile == "omni"
    assert recorded.databases == ("atma", "omni")
    assert recorded.venvs == ("api", "base")
    assert recorded.apps == ("Atma.app", "Omni.app")


def test_non_macos_install_skips_app_bundles(tmp_path):
    root = tmp_path / "repo"
    state = root / ".omni-local"
    root.mkdir()
    runner = RecordingRunner()
    steps = local.plan_install(
        "atma",
        root=root,
        state=state,
        uv="/usr/bin/uv",
        bindir=Path("/pg/bin"),
        env=local.runtime_env(state),
        platform_name="linux",
        runner=runner,
        status_runner=_fake_status_running,
        schedule_installer=lambda _: None,
        service_installer=lambda: None,
    )
    assert "install_apps" not in [s.name for s in steps]
    assert "bridge_service" in [s.name for s in steps]


def test_macos_autostart_off_installs_per_user_bridge_service(tmp_path):
    root = tmp_path / "repo"
    state = root / ".omni-local"
    root.mkdir()
    runner = RecordingRunner()
    steps = local.plan_install(
        "atma",
        root=root,
        state=state,
        uv="/usr/bin/uv",
        bindir=Path("/pg/bin"),
        env=local.runtime_env(state),
        platform_name="darwin",
        runner=runner,
        status_runner=_fake_status_running,
        apps_installer=lambda r, s, apps: None,
        schedule_installer=lambda _: None,
        autostart=False,
        autostart_installer=lambda enabled: None,
        service_installer=lambda: None,
    )
    step_names = [s.name for s in steps]
    assert "bridge_service" in step_names
    assert "autostart" in step_names


def test_seed_owner_preserves_atma_owner_id_from_os_environ(tmp_path, monkeypatch):
    monkeypatch.setenv("ATMA_OWNER_ID", "42")
    root = tmp_path / "repo"
    state = root / ".omni-local"
    root.mkdir()
    runner = RecordingRunner()
    env = local.runtime_env(state)
    assert "ATMA_OWNER_ID" not in env  # runtime_env strips ATMA_* vars

    steps = local.plan_install(
        "atma",
        root=root,
        state=state,
        uv="/usr/bin/uv",
        bindir=Path("/pg/bin"),
        env=env,
        platform_name="linux",
        runner=runner,
        status_runner=_fake_status_running,
        schedule_installer=lambda _: None,
        service_installer=lambda: None,
    )
    local.execute_steps(steps)

    seed_calls = [
        cmd for cmd, _ in runner.calls
        if Path(cmd[0]).name == "psql" and "-d" in cmd and cmd[cmd.index("-d") + 1] == "atma"
    ]
    assert len(seed_calls) == 1
    assert "VALUES (42, 'Me')" in seed_calls[0][seed_calls[0].index("-c") + 1]


# --- 3. local.py in-place upgrade ---


def test_upgrade_requires_existing_install(tmp_path):
    root = tmp_path / "empty"
    state = root / ".omni-local"
    root.mkdir()
    with pytest.raises(SystemExit, match="No existing installation"):
        local.plan_upgrade(
            root=root,
            state=state,
            uv="/usr/bin/uv",
            bindir=Path("/pg/bin"),
            env=local.runtime_env(state),
        )


def test_upgrade_from_atma_adds_omni_and_migrates_plugins_without_touching_atma_db(tmp_path):
    root = tmp_path / "repo"
    state = root / ".omni-local"
    (state / "postgres").mkdir(parents=True)
    (state / "postgres/PG_VERSION").write_text("17\n")
    install_profile.write_install_state(
        root,
        install_profile.InstallState.for_profile("atma", installed_at="2026-12-01T10:00:00Z"),
        state=state,
    )

    runner = RecordingRunner(existing_dbs={"atma"})
    installed_apps: list[tuple[str, ...]] = []
    steps = local.plan_upgrade(
        root=root,
        state=state,
        uv="/usr/bin/uv",
        bindir=Path("/pg/bin"),
        env=local.runtime_env(state),
        platform_name="darwin",
        runner=runner,
        status_runner=_fake_status_running,
        apps_installer=lambda r, s, apps: installed_apps.append(tuple(apps)),
    )

    assert [s.name for s in steps] == [
        "dependencies",
        "cluster",
        "omni_migrate",
        "install_apps",
        "migrate_plugins",
        "write_install_state",
    ]

    local.execute_steps(steps)
    cmds = [cmd for cmd, _ in runner.calls]

    # base venv created with -e core and -e lib; api venv untouched
    assert any(str(state / "base/bin/python") in cmd and str(root / "lib") in cmd for cmd in cmds)
    assert not any(str(state / "api") in " ".join(cmd) for cmd in cmds)

    # Only omni DB created; atma DB never queried/created/migrated
    created_dbs = [cmd[1] for cmd in cmds if Path(cmd[0]).name == "createdb"]
    assert created_dbs == ["omni"]
    assert not any("atma/api/scripts/migrate.py" in " ".join(cmd) for cmd in cmds)
    assert not any("-d" in cmd and "atma" in cmd for cmd in cmds)

    # omni migrate & Goal 3.1 plugin transfer hook ran
    assert any(cmd == [str(state / "base/bin/omni"), "migrate"] for cmd in cmds)
    assert any(cmd == [str(state / "base/bin/omni"), "plugin", "migrate-from-atma"] for cmd in cmds)

    # Only Omni.app built
    assert installed_apps == [("Omni.app",)]

    # .omni-local/install.json flipped to omni, preserving installed_at and recording upgraded_at
    updated = install_profile.read_install_state(root, state=state)
    assert updated is not None
    assert updated.profile == "omni"
    assert updated.installed_at == "2026-12-01T10:00:00Z"
    assert updated.upgraded_at is not None
    assert updated.databases == ("atma", "omni")
    assert updated.venvs == ("api", "base")
    assert updated.apps == ("Atma.app", "Omni.app")


def test_upgrade_on_existing_omni_is_idempotent(tmp_path):
    root = tmp_path / "repo"
    state = root / ".omni-local"
    (state / "postgres").mkdir(parents=True)
    (state / "postgres/PG_VERSION").write_text("17\n")
    install_profile.write_install_state(
        root,
        install_profile.InstallState.for_profile("omni", installed_at="2026-12-01T10:00:00Z"),
        state=state,
    )

    runner = RecordingRunner(existing_dbs={"atma", "omni"})
    steps = local.plan_upgrade(
        root=root,
        state=state,
        uv="/usr/bin/uv",
        bindir=Path("/pg/bin"),
        env=local.runtime_env(state),
        platform_name="linux",
        runner=runner,
        status_runner=_fake_status_running,
    )
    assert "migrate_plugins" not in [s.name for s in steps]
    local.execute_steps(steps)
    recorded = install_profile.read_install_state(root, state=state)
    assert recorded is not None
    assert recorded.profile == "omni"
    assert recorded.installed_at == "2026-12-01T10:00:00Z"


# --- 4. Profile-aware uninstall.py ---


@pytest.mark.skipif(os.name == "nt", reason="macOS/POSIX installation layout")
def test_uninstall_purge_atma_profile_only_dumps_atma_db_and_removes_install_json(tmp_path):
    root = tmp_path / "omni"
    state = root / ".omni-local"
    home = tmp_path / "home"
    (state / "api/bin").mkdir(parents=True)
    (state / "postgres").mkdir(parents=True)
    (state / "socket").mkdir(parents=True)
    (state / "postgres/PG_VERSION").write_text("17\n")
    (state / "postgres/postmaster.pid").write_text("1\n")
    install_profile.write_install_state(
        root,
        install_profile.InstallState.for_profile("atma", installed_at="2026-12-06T00:00:00Z"),
        state=state,
    )

    dumped: list[str] = []

    def fake_run(args, **kwargs):
        tool = Path(args[0]).name
        if tool == "pg_dump":
            db = args[args.index("-d") + 1]
            dumped.append(db)
            Path(args[args.index("-f") + 1]).write_text(f"dump of {db}")
        if tool == "pg_ctl" and "stop" in args:
            (state / "postgres/postmaster.pid").unlink(missing_ok=True)

    inst = uninstall.Install(root=root, state=state, home=home, bindir=Path("/pg/bin"), run=fake_run, uid=501,
                               daemon_dir=tmp_path / "LaunchDaemons")
    backup = tmp_path / "backups" / "atma-backup"
    steps = uninstall.plan(inst, purge=True, backup=backup)
    for step in steps:
        if step.do:
            step.do()

    assert dumped == ["atma"]
    assert not state.exists()
    assert not (state / "install.json").exists()
    assert sorted(p.name for p in backup.iterdir()) == ["atma.dump", "install.json"]


# --- 5. release.py MANIFEST.json profiles ---


def test_release_manifest_includes_profiles(tmp_path):
    repo = tmp_path / "repo"
    (repo / "core").mkdir(parents=True)
    (repo / "core/pyproject.toml").write_text('[project]\nname = "omni-core"\nversion = "1.2.3"\n')
    (repo / "install.sh").write_text("#!/bin/sh\necho hi\n")
    (repo / "install.sh").chmod(0o755)
    fixed = {
        **os.environ,
        "GIT_AUTHOR_DATE": "2026-12-01T12:00:00Z",
        "GIT_COMMITTER_DATE": "2026-12-01T12:00:00Z",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.test",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.test",
    }
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, env=fixed)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, env=fixed)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True, env=fixed)

    (tarball, _), _ = release.build(tmp_path / "out", root=repo, skip_web=True)
    with tarfile.open(tarball) as tar:
        manifest_member = next(m for m in tar.getmembers() if m.name.endswith("/MANIFEST.json"))
        manifest = json.loads(tar.extractfile(manifest_member).read())
    assert manifest["profiles"] == ["atma", "omni"]
