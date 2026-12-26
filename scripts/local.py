"""Install, upgrade, and operate the single-user Omni OS local alpha.

    ./install.sh [--profile atma|omni] [--static-only] [--autostart|--no-autostart]
    ./install.sh install [--profile atma|omni] [--static-only] [--autostart|--no-autostart]
    ./install.sh upgrade [--static-only]
    ./install.sh update [--force]
    ./install.sh autostart on|off|status
    ./install.sh check | test | build | uninstall

Profiles:
    atma    Standalone Atma (atma DB, api venv, Atma.app, Soul Tree sync, classifier schedule)
    omni    Full Omni OS + Atma (atma + omni DBs, api + base venvs, Atma.app + Omni.app) [default]
"""
from __future__ import annotations

import argparse
import os
import platform as _platform
import plistlib
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

from install_profile import (
    DEFAULT_PROFILE,
    PROFILES,
    InstallState,
    detect_install_profile,
    install_state_path,
    profile_apps,
    profile_databases,
    profile_venvs,
    read_install_state,
    utc_now,
    validate_profile,
    write_install_state,
)

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".omni-local"
PG = STATE / "postgres"
SOCKET = STATE / "socket"
REGISTRY = STATE / "registry.json"

_APP_BUNDLES = {
    "Omni.app": ("Omni", "dev.omni.platform"),
    "Atma.app": ("Atma", "dev.omni.atma"),
}


@dataclass
class InstallStep:
    name: str
    description: str
    do: Callable[[], None]


def run(*args, **kwargs):
    return subprocess.run(list(map(str, args)), check=True, **kwargs)


def _exe(name):
    return f"{name}.exe" if os.name == "nt" else name


def _postgres_tools_present(bindir: Path) -> bool:
    return all((bindir / _exe(tool)).is_file() for tool in ("pg_ctl", "initdb", "psql", "createdb", "postgres"))


def _candidate_bindirs():
    """Likely PostgreSQL bin directories on macOS, Linux and Windows."""
    found = []
    pg_config = shutil.which("pg_config")
    if pg_config:
        found.append(Path(pg_config).resolve().parent)
        try:
            found.append(Path(subprocess.check_output([pg_config, "--bindir"], text=True).strip()))
        except (OSError, subprocess.CalledProcessError):
            pass
    for prefix in ("/opt/homebrew", "/usr/local"):
        found.extend(sorted(Path(prefix, "opt").glob("postgresql@*/bin"), reverse=True))
    linux_root = Path("/usr/lib/postgresql")
    if linux_root.is_dir():
        found.extend(sorted(linux_root.glob("*/bin"), reverse=True))
    for env_name in ("ProgramFiles", "ProgramFiles(x86)", "PROGRAMFILES"):
        base = os.environ.get(env_name)
        if base:
            found.extend(sorted(Path(base).glob("PostgreSQL/*/bin"), reverse=True))
    # Preserve order while dropping duplicates.
    unique = []
    seen = set()
    for path in found:
        key = str(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def find_postgres():
    """The bin directory of a PostgreSQL 16+ with server tools that can run this cluster, or None."""
    installed = PG / "PG_VERSION"
    for bindir in _candidate_bindirs():
        if not _postgres_tools_present(bindir):
            continue
        try:
            version = subprocess.check_output([str(bindir / _exe("postgres")), "--version"], text=True).split()[2]
            major = int(version.split(".")[0])
        except (OSError, subprocess.CalledProcessError, IndexError, ValueError):
            continue
        if major >= 16 and (not installed.exists() or str(major) == installed.read_text().strip()):
            return bindir
    return None


def preflight():
    uv = shutil.which("uv")
    bindir = find_postgres()
    if bindir is None:
        raise SystemExit("Install PostgreSQL 16+ including server tools. Put pg_config on PATH.")
    if not uv:
        raise SystemExit("Install uv and Python 3.12, then rerun ./install.sh (or .\\install.ps1 on Windows).")
    if hasattr(os, "getuid") and os.getuid() == 0:
        raise SystemExit("Run as the local user who will own the cluster.")
    if os.name != "nt" and len(os.fsencode(SOCKET / ".s.PGSQL.5432")) >= 104:
        raise SystemExit("Use a shorter checkout path for the PostgreSQL socket.")

    return uv, bindir


def python(component, *, state: Path = STATE):
    if os.name == "nt":
        return state / component / "Scripts" / "python.exe"
    return state / component / "bin/python"


def pg_port():
    """Private cluster port. Unix installs keep 5432 on a socket; Windows uses TCP 55432."""
    override = os.environ.get("OMNI_PGPORT", "").strip()
    if override:
        return override
    return "55432" if os.name == "nt" else "5432"


def component_packages(root: Path = ROOT) -> dict[str, list]:
    return {
        "api": ["-r", root / "atma/api/requirements.txt", "-e", root / "lib"],
        "base": ["-e", root / "core", "-e", root / "lib", "numpy", "scikit-learn"],
    }


def dependencies(
    uv,
    components: Optional[Sequence[str]] = None,
    *,
    root: Path = ROOT,
    state: Path = STATE,
    runner: Callable = run,
):
    packages = component_packages(root)
    targets = profile_venvs(DEFAULT_PROFILE) if components is None else tuple(components)
    for component in targets:
        deps = packages[component]
        if not python(component, state=state).exists():
            runner(uv, "venv", "--python", "3.12", state / component)
        runner(uv, "pip", "install", "--python", python(component, state=state), *deps)


def cluster(
    bindir,
    env,
    databases: Optional[Sequence[str]] = None,
    *,
    state: Path = STATE,
    runner: Callable = run,
    status_runner: Callable = subprocess.run,
):
    pg = state / PG.name
    socket = state / SOCKET.name
    socket.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not (pg / "PG_VERSION").exists():
        runner(bindir / _exe("initdb"), "-D", pg, "-A", "trust", "--encoding=UTF8", "--locale=C")
        with (pg / "postgresql.conf").open("a") as conf:
            if os.name == "nt":
                conf.write("\nlisten_addresses = '127.0.0.1'\nport = " + pg_port() + "\n")
            else:
                socket_dir = str(socket).replace("'", "''")
                conf.write("\nlisten_addresses = ''\nunix_socket_directories = '" + socket_dir + "'\nport = 5432\n")
        if os.name == "nt":
            hba = pg / "pg_hba.conf"
            with hba.open("a") as handle:
                handle.write("\nhost all all 127.0.0.1/32 trust\nhost all all ::1/128 trust\n")
    if status_runner([bindir / _exe("pg_ctl"), "-D", pg, "status"], stdout=subprocess.DEVNULL).returncode:
        runner(bindir / _exe("pg_ctl"), "-D", pg, "-l", state / "postgres.log", "-w", "start", env=env)
    targets = profile_databases(DEFAULT_PROFILE) if databases is None else tuple(databases)
    for db in targets:
        exists = runner(
            bindir / _exe("psql"), "-XAt", "-d", "postgres", "-c",
            "select 1 from pg_database where datname='" + db + "'",
            env=env, capture_output=True,
        )
        if not exists.stdout.strip():
            runner(bindir / _exe("createdb"), db, env=env)


def owner_id(env=None) -> int:
    source = os.environ if env is None else env
    value = int(source.get("ATMA_OWNER_ID", "1"))
    if value < 1:
        raise ValueError(f"ATMA_OWNER_ID must be a positive integer, got {value}")
    return value


def seed_owner_sql(uid=None) -> str:
    target = owner_id() if uid is None else int(uid)
    if target < 1:
        raise ValueError(f"ATMA_OWNER_ID must be a positive integer, got {target}")
    return (
        f"INSERT INTO users(id, name) VALUES ({target}, 'Me') ON CONFLICT (id) DO NOTHING; "
        "SELECT setval(pg_get_serial_sequence('users', 'id'), "
        "COALESCE((SELECT MAX(id) FROM users), 1), true);"
    )


def runtime_env(state=None):
    """The environment for this install's processes. `state` points it at another .omni-local."""
    socket = SOCKET if state is None else state / SOCKET.name
    state = STATE if state is None else state
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PG", "ATMA_", "PYTHON"))}
    env.update(
        LC_ALL="C",
        PGHOST="127.0.0.1" if os.name == "nt" else str(socket),
        PGPORT=pg_port(),
        ATMA_DATABASE_URL="dbname=atma",
        OMNI_DATABASE_URL="dbname=omni",
        ATMA_GOVERNANCE="1",
        PYTHON_DOTENV_DISABLED="1",
        TOKENIZERS_PARALLELISM="false",
        ATMA_CLASSIFIER_INDEX_CACHE_DIR=str(state / "classifier_cache"),
    )
    nlp_dir = state / "nlp"
    if (nlp_dir / "encoder.onnx").is_file():
        env["ATMA_CLASSIFIER_NLP_DIR"] = str(nlp_dir)
    return env


def soul_tree_sync_cmd(*, state: Path = STATE) -> list[str]:
    return [str(python("api", state=state)), "-P", "-m", "atma.cli", "tree", "sync"]


def soul_tree_sync_env(env: dict[str, str], *, root: Path = ROOT) -> dict[str, str]:
    py_path = os.pathsep.join([str(root), str(root / "atma/api"), str(root / "lib/src")])
    return {**env, "PYTHONPATH": py_path}


def install_apps_for_profile(
    root: Path,
    state: Path,
    apps: Sequence[str],
    *,
    home: Optional[Path] = None,
    runner: Callable = run,
):
    """Build and install only the macOS .app bundles required for the given profile/action."""
    if set(apps) == {"Atma.app", "Omni.app"} and home is None and runner is run:
        from bundles import install_apps
        install_apps(root, state)
        return

    apps_dir = (home or Path.home()) / "Applications"
    binary = state / "OmniDesktop"
    runner(
        "xcrun", "swiftc", "-parse-as-library", "-target",
        _platform.machine() + "-apple-macos13.0",
        root / "mac/Desktop.swift", "-o", binary,
    )
    for app_name in apps:
        name, identifier = _APP_BUNDLES[app_name]
        bundle = apps_dir / f"{name}.app"
        info = bundle / "Contents/Info.plist"
        if bundle.exists() and (not info.is_file() or plistlib.loads(info.read_bytes()).get("CFBundleIdentifier") != identifier):
            raise RuntimeError(f"Another application already exists at {bundle}")
        executable = bundle / "Contents/MacOS" / name
        executable.parent.mkdir(parents=True, exist_ok=True)
        replacement = executable.with_suffix(".new")
        shutil.copy2(binary, replacement)
        replacement.replace(executable)
        info.write_bytes(plistlib.dumps(dict(
            CFBundleName=name,
            CFBundleIdentifier=identifier,
            CFBundlePackageType="APPL",
            CFBundleExecutable=name,
            CFBundleVersion="1",
            CFBundleShortVersionString="0.1",
            LSMinimumSystemVersion="13.0",
            OmniCheckout=str(root),
        )))
        runner("codesign", "--force", "--sign", "-", bundle)
        print(f"Installed {bundle}")


def _configure_classifier(static_only: bool, login_agent: bool = True) -> None:
    from classifier import config, configure, install_schedule
    if static_only:
        configure(dict(config(), mode="static"))
    # With autostart on, the classifier's timer is a boot service instead.
    if login_agent:
        install_schedule()


def _apply_autostart(enabled: bool, *, root: Path, state: Path, bindir: Path) -> None:
    import autostart
    host = autostart.Host(root=root, state=state, bindir=bindir)
    if enabled:
        try:
            autostart.enable(host)
        except BaseException:
            # The classifier step skipped the login timer, expecting a boot service.
            if autostart.CLASSIFIER not in autostart.installed(host):
                from classifier import install_schedule
                install_schedule()
            raise
    else:
        autostart.disable(host, restart=True)


def _install_bridge_service() -> None:
    from host_service import install_bridge
    install_bridge()


def plan_install(
    profile: str = DEFAULT_PROFILE,
    *,
    root: Path = ROOT,
    state: Path = STATE,
    uv: str,
    bindir: Path,
    env: dict[str, str],
    static_only: bool = False,
    platform_name: str = sys.platform,
    runner: Callable = run,
    status_runner: Callable = subprocess.run,
    apps_installer: Optional[Callable[[Path, Path, Sequence[str]], None]] = None,
    schedule_installer: Optional[Callable[[bool], None]] = None,
    autostart: Optional[bool] = None,
    autostart_installer: Optional[Callable[[bool], None]] = None,
    service_installer: Optional[Callable[[], None]] = None,
    owner_uid: Optional[int] = None,
) -> list[InstallStep]:
    """Build the ordered step plan for installing the given profile ('atma' or 'omni').

    ``autostart`` None keeps what the install records. It is on for a new install on macOS,
    and for one recorded before the setting existed.
    """
    profile = validate_profile(profile)
    if autostart is None:
        try:
            previous = read_install_state(root, state=state)
        except ValueError:
            previous = None
        autostart = platform_name == "darwin" and (previous is None or previous.autostart)
    if autostart and platform_name != "darwin":
        raise SystemExit("Autostart is only supported on macOS.")
    autostart_fn = autostart_installer or (
        lambda enabled: _apply_autostart(enabled, root=root, state=state, bindir=bindir))
    dbs = profile_databases(profile)
    venvs = profile_venvs(profile)
    apps = profile_apps(profile)
    install_apps_fn = apps_installer or (lambda r, s, a: install_apps_for_profile(r, s, a, runner=runner))
    schedule_fn = schedule_installer or (
        lambda static: _configure_classifier(static, login_agent=not autostart))
    service_fn = service_installer or _install_bridge_service

    autostart_problems: list[str] = []

    def _autostart() -> None:
        try:
            autostart_fn(autostart)
        except (SystemExit, OSError, subprocess.CalledProcessError) as exc:
            autostart_problems.append(str(exc))   # reported once the install is complete

    steps: list[InstallStep] = [
        InstallStep(
            name="dependencies",
            description=f"Install virtualenvs: {', '.join(venvs)}",
            do=lambda: dependencies(uv, venvs, root=root, state=state, runner=runner),
        ),
        InstallStep(
            name="cluster",
            description=f"Initialize PostgreSQL cluster and databases: {', '.join(dbs)}",
            do=lambda: cluster(bindir, env, dbs, state=state, runner=runner, status_runner=status_runner),
        ),
        InstallStep(
            name="atma_migrate",
            description="Run Atma database migrations",
            do=lambda: runner(python("api", state=state), root / "atma/api/scripts/migrate.py", env=env),
        ),
        InstallStep(
            name="seed_owner",
            description="Ensure Atma owner row exists",
            do=lambda: runner(
                bindir / _exe("psql"), "-X", "-v", "ON_ERROR_STOP=1", "-d", "atma", "-c",
                seed_owner_sql(owner_id() if owner_uid is None else owner_uid), env=env,
            ),
        ),
        InstallStep(
            name="soul_tree_sync",
            description="Sync Soul Tree nodes into public.tags",
            do=lambda: runner(*soul_tree_sync_cmd(state=state), env=soul_tree_sync_env(env, root=root)),
        ),
    ]

    if profile == "omni":
        steps.append(
            InstallStep(
                name="omni_migrate",
                description="Run Omni OS database migrations",
                do=lambda: runner(state / "base/bin/omni", "migrate", env=env),
            )
        )

    if platform_name == "darwin":
        steps.append(
            InstallStep(
                name="install_apps",
                description=f"Build macOS apps: {', '.join(apps)}",
                do=lambda: install_apps_fn(root, state, apps),
            )
        )

    steps.append(
        InstallStep(
            name="classifier_schedule",
            description="Configure and install classifier schedule",
            do=lambda: schedule_fn(static_only),
        )
    )
    if not (platform_name == "darwin" and autostart):
        steps.append(
            InstallStep(
                name="bridge_service",
                description="Install the Atma HTTP bridge as a per-user service",
                do=service_fn,
            )
        )

    if platform_name == "darwin":
        steps.append(
            InstallStep(
                name="autostart",
                description="Install boot services (autostart on)" if autostart
                else "Leave Atma to be started by hand (autostart off)",
                do=_autostart,
            )
        )

    def _record_state() -> None:
        existing = None
        try:
            existing = read_install_state(root, state=state)
        except ValueError:
            existing = None
        installed_at = existing.installed_at if existing is not None else utc_now()
        upgraded_at = existing.upgraded_at if existing is not None else None
        write_install_state(
            root,
            InstallState.for_profile(profile, installed_at=installed_at, upgraded_at=upgraded_at,
                                     autostart=autostart),
            state=state,
        )
        if autostart_problems and autostart:
            raise SystemExit(
                f"\nOmni is installed, but start at boot is NOT on: {autostart_problems[0]}\n"
                "Until it is, start Atma by hand. To retry: ./install.sh autostart on\n"
                "To keep starting it by hand: ./install.sh autostart off"
            )
        if autostart_problems:
            raise SystemExit(
                f"\nOmni is installed, but its boot services are still there: {autostart_problems[0]}\n"
                "To retry: ./install.sh autostart off"
            )

    steps.append(
        InstallStep(
            name="write_install_state",
            description=f"Record profile '{profile}' in .omni-local/install.json",
            do=_record_state,
        )
    )
    return steps


def plan_upgrade(
    *,
    root: Path = ROOT,
    state: Path = STATE,
    uv: str,
    bindir: Path,
    env: dict[str, str],
    platform_name: str = sys.platform,
    runner: Callable = run,
    status_runner: Callable = subprocess.run,
    apps_installer: Optional[Callable[[Path, Path, Sequence[str]], None]] = None,
) -> list[InstallStep]:
    """Build the ordered step plan for upgrading an installation in-place to full Omni OS.

    Never touches the `atma` database or active Atma connections.
    """
    marker_exists = install_state_path(root, state=state).is_file()
    cluster_exists = (state / PG.name / "PG_VERSION").is_file()
    if not marker_exists and not cluster_exists:
        raise SystemExit("No existing installation found in .omni-local. Run ./install.sh first.")

    existing = None
    try:
        existing = read_install_state(root, state=state)
    except ValueError:
        existing = None
    current_profile = existing.profile if existing is not None else detect_install_profile(root, state=state)
    install_apps_fn = apps_installer or (lambda r, s, a: install_apps_for_profile(r, s, a, runner=runner))

    steps: list[InstallStep] = [
        InstallStep(
            name="dependencies",
            description="Install/update Omni OS base virtualenv",
            do=lambda: dependencies(uv, ("base",), root=root, state=state, runner=runner),
        ),
        InstallStep(
            name="cluster",
            description="Ensure PostgreSQL cluster is running and omni database exists",
            do=lambda: cluster(bindir, env, ("omni",), state=state, runner=runner, status_runner=status_runner),
        ),
        InstallStep(
            name="omni_migrate",
            description="Run Omni OS database migrations",
            do=lambda: runner(state / "base/bin/omni", "migrate", env=env),
        ),
    ]

    if platform_name == "darwin":
        steps.append(
            InstallStep(
                name="install_apps",
                description="Build macOS app: Omni.app",
                do=lambda: install_apps_fn(root, state, ("Omni.app",)),
            )
        )

    if current_profile == "atma":
        steps.append(
            InstallStep(
                name="migrate_plugins",
                description="Migrate standalone Atma plugins into Omni OS (no-op if none configured)",
                do=lambda: runner(state / "base/bin/omni", "plugin", "migrate-from-atma", env=env),
            )
        )

    def _record_upgrade() -> None:
        installed_at = existing.installed_at if existing is not None else utc_now()
        upgraded_at = utc_now() if current_profile == "atma" else (existing.upgraded_at if existing is not None else None)
        write_install_state(
            root,
            InstallState.for_profile("omni", installed_at=installed_at, upgraded_at=upgraded_at,
                                     autostart=existing.autostart if existing is not None else platform_name == "darwin"),
            state=state,
        )

    steps.append(
        InstallStep(
            name="write_install_state",
            description="Update .omni-local/install.json to profile 'omni'",
            do=_record_upgrade,
        )
    )
    return steps


def execute_steps(steps: Sequence[InstallStep]) -> None:
    for step in steps:
        step.do()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("build", "uninstall", "update"):
        # None of these needs uv or a running PostgreSQL. build packages the commit, uninstall
        # must work on a half-broken install, and update only rebuilds web/dist.
        module = __import__({"build": "release", "uninstall": "uninstall", "update": "web_build"}[argv[0]])
        return module.main(argv[1:])
    if argv and argv[0] == "autostart":
        import autostart
        return autostart.main(argv[1:])

    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    actions = ["install", "upgrade", "check", "test", "build", "uninstall"]
    parser.add_argument(
        "action",
        choices=actions,
        default="install",
        nargs="?",
        help="install (default), upgrade (atma -> omni), check, test, build, or uninstall",
    )
    parser.add_argument(
        "--profile",
        choices=PROFILES,
        default=DEFAULT_PROFILE,
        help=f"install profile: 'atma' (standalone Atma) or 'omni' (full Omni OS, default: {DEFAULT_PROFILE})",
    )
    parser.add_argument("--static-only", action="store_true", help="Skip the local NLP models")
    parser.add_argument(
        "--autostart",
        action=argparse.BooleanOptionalAction,
        help="start Atma when this Mac boots, as LaunchDaemons (needs sudo); default: keep the "
             "recorded setting, on for a new install",
    )
    args = parser.parse_args(argv)
    if args.autostart is not None and args.action != "install":
        parser.error("--autostart applies to install; later, use ./install.sh autostart on|off")
    if args.autostart and sys.platform != "darwin":
        parser.error("Autostart is only supported on macOS.")
    uv, bindir = preflight()
    if args.action == "check":
        run(uv, "python", "find", "3.12")
        if sys.platform == "darwin":
            run("xcrun", "--find", "swiftc")
        return
    if hasattr(os, "umask"):
        os.umask(0o077)
    STATE.mkdir(exist_ok=True)
    env = runtime_env()
    if not args.static_only and args.action != "upgrade":
        from nlp_assets import install as install_models
        install_models(STATE / "nlp")
        env["ATMA_TEST_NLP_DIR"] = str(STATE / "nlp")
    if args.action == "test":
        cluster(bindir, env)
        env["ATMA_TEST_SERVER_URL"] = "dbname=postgres"
        # Keep baseline unit tests deterministic; ONNX tests opt in via ATMA_TEST_NLP_DIR.
        env["ATMA_CLASSIFIER_NLP_DIR"] = ""
        # Test fixtures inherit this install's private socket and create disposable databases.
        for component, directory in (("api", "atma/api"),):
            cwd = ROOT / directory
            run(uv, "pip", "install", "--python", python(component), "-r", "requirements-dev.txt", cwd=cwd)
            run(python(component), "-m", "pytest", "-q", "tests", cwd=cwd, env=env)
        run(uv, "pip", "install", "--python", python("base"), "pytest==8.3.5", "-e", ROOT / "lib")
        run(python("base"), "-m", "pytest", "-q", "core/tests", "classify/tests", "lib/tests", "tests", cwd=ROOT, env=env)
        for suite in ("test_omni_branch.sh", "test_omni_merge_lane.sh"):
            run("bash", ROOT / "omni-sdlc/tests" / suite, cwd=ROOT,
                env={**env, "OMNI_PYTHON": str(python("base"))})
        return
    if args.action == "upgrade":
        steps = plan_upgrade(uv=uv, bindir=bindir, env=env)
        execute_steps(steps)
        return
    steps = plan_install(args.profile, uv=uv, bindir=bindir, env=env, static_only=args.static_only,
                         autostart=args.autostart)
    execute_steps(steps)


if __name__ == "__main__":
    main()
