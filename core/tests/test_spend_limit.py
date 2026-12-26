"""Core monthly spend caps: atomic reservation, reconciliation, rollover, ledger down.

Budgeted tests use a brand-new database on OMNI_TEST_SERVER_URL (local only) and stub
harness billing so costs are deterministic. Skips without a local Postgres.
"""
from __future__ import annotations

import io
import os
import sys
import textwrap
import threading
import uuid

import psycopg2
import pytest
from psycopg2.extensions import make_dsn, parse_dsn

from omni_core import adapters, runner
from omni_core.adapters import Usage
from omni_core.ledger import Ledger
from omni_core.registry import Job, load

SERVER = os.environ.get("OMNI_TEST_SERVER_URL")


@pytest.fixture(scope="module")
def omni_db_url():
    if not SERVER:
        pytest.skip("OMNI_TEST_SERVER_URL is not set: no local Postgres to test against")
    parts = parse_dsn(SERVER)
    host = parts.get("host", "")
    if host and not (host.startswith("/") or host in ("localhost", "127.0.0.1", "::1")):
        raise pytest.UsageError("OMNI_TEST_SERVER_URL must be a local server")
    name = f"omni_spend_test_{uuid.uuid4().hex[:10]}"
    admin = psycopg2.connect(SERVER)
    admin.autocommit = True
    with admin.cursor() as cur:
        cur.execute(f'create database "{name}"')
    dsn = make_dsn(**{**parts, "dbname": name})
    applied = Ledger(dsn).migrate()
    assert "006_spend_reservations.sql" in applied
    assert "006_spend_reservations.sql" in Ledger(dsn).migrate()
    yield dsn
    with admin.cursor() as cur:
        cur.execute(f'drop database if exists "{name}" with (force)')
    admin.close()


def _connect(url):
    conn = psycopg2.connect(url)
    conn.autocommit = True
    return conn


def _seed_spend(url, job, cost, *, months_ago=0, status="ok", reserved=None):
    conn = _connect(url)
    try:
        with conn.cursor() as cur:
            if reserved is None:
                cur.execute(
                    "insert into core.runs (job, domain, harness, status, cost_usd, cost_source, "
                    "registry_sha, host, started_at, ended_at) values "
                    "(%s, 'omni', 'script', %s, %s, 'test', 'sha', 'test', "
                    "date_trunc('month', now()) - (%s * interval '1 month') + interval '1 day', now())",
                    (job, status, cost, months_ago))
            else:
                cur.execute(
                    "insert into core.runs (job, domain, harness, status, reserved_usd, "
                    "registry_sha, host, started_at) values "
                    "(%s, 'omni', 'script', 'running', %s, 'sha', 'test', now())",
                    (job, reserved))
    finally:
        conn.close()


def _rows(url, job):
    conn = _connect(url)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "select status, cost_usd, reserved_usd, reason from core.runs "
                "where job=%s order by id", (job,))
            return cur.fetchall()
    finally:
        conn.close()


@pytest.fixture
def harness(tmp_path):
    stub = tmp_path / "stub-harness"
    stub.write_text(f"#!{sys.executable}\nimport sys, time\ntime.sleep(float(sys.argv[-1]) if sys.argv[-1].replace('.', '', 1).isdigit() else 0)\nprint('ok')\n")
    stub.chmod(0o755)
    rules = tmp_path / "GLOBAL.md"
    rules.write_text("RULE")
    return tmp_path, stub, rules


def _registry(tmp_path, stub, jobs: str):
    path = tmp_path / "registry.yaml"
    body = textwrap.indent(textwrap.dedent(jobs).strip() + "\n", "  ")
    path.write_text(
        "version: 1\n"
        "harnesses:\n"
        "  script: {kind: script}\n"
        f"  opencode: {{kind: opencode, bin: {stub}}}\n"
        "domains:\n"
        f"  omni: {{workdir: {tmp_path}}}\n"
        "jobs:\n"
        f"{body}"
    )
    return load(path)


def _run(registry, job, ledger, tmp_path, rules):
    return runner.run(registry, job, ledger, state_dir=tmp_path / "state",
                      rules_path=rules, out=io.StringIO(), err=io.StringIO())


def _stub_cost(monkeypatch, cost):
    def usage(harness, inv, stdout):
        return Usage(cost_usd=cost, cost_source="test")
    monkeypatch.setattr(adapters, "usage", usage)


def test_budget_enforced_only_for_explicit_omni_jobs():
    assert runner.budget_enforced(Job(name="a", domain="omni", harness="script", monthly_usd=10))
    assert not runner.budget_enforced(Job(name="b", domain="omni", harness="script"))
    assert not runner.budget_enforced(
        Job(name="c", domain="omni", harness="hermes", monthly_usd=10, hermes_cron="1"))


def test_concurrent_starts_cannot_share_the_remaining_budget(omni_db_url, harness, monkeypatch):
    tmp_path, stub, rules = harness
    job = f"cap-{uuid.uuid4().hex[:8]}"
    registry = _registry(tmp_path, stub, f"""
        {job}:
          domain: omni
          harness: script
          command: [/bin/sleep, "1"]
          monthly_usd: 10
          timeout_s: 5
    """)
    _seed_spend(omni_db_url, job, 9.0)
    _stub_cost(monkeypatch, 1.0)
    ledger = Ledger(omni_db_url)
    results = [None, None]

    def go(i):
        results[i] = _run(registry, job, ledger, tmp_path, rules)

    threads = [threading.Thread(target=go, args=(i,)) for i in (0, 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    statuses = sorted(r.status for r in results)
    assert statuses == ["ok", "refused"]
    refused = next(r for r in results if r.status == "refused")
    assert "monthly budget reached" in refused.reason
    spent = Ledger(omni_db_url).month_spend(job)
    assert spent == pytest.approx(10.0)
    assert Ledger(omni_db_url).month_reserved(job) == 0.0


def test_single_run_overshoot_is_recorded_and_blocks_the_next_start(omni_db_url, harness, monkeypatch):
    tmp_path, stub, rules = harness
    job = f"over-{uuid.uuid4().hex[:8]}"
    registry = _registry(tmp_path, stub, f"""
        {job}: {{domain: omni, harness: script, command: [/bin/echo, hi], monthly_usd: 10}}
    """)
    _stub_cost(monkeypatch, 13.0)
    ledger = Ledger(omni_db_url)
    first = _run(registry, job, ledger, tmp_path, rules)
    assert first.status == "ok" and first.cost_usd == 13.0
    assert ledger.month_spend(job) == pytest.approx(13.0)
    second = _run(registry, job, ledger, tmp_path, rules)
    assert second.status == "refused" and "monthly budget reached" in second.reason


def test_unknown_cost_refuses_later_starts(omni_db_url, harness, monkeypatch):
    tmp_path, stub, rules = harness
    job = f"unk-{uuid.uuid4().hex[:8]}"
    registry = _registry(tmp_path, stub, f"""
        {job}: {{domain: omni, harness: opencode, prompt: "0", monthly_usd: 10}}
    """)
    _stub_cost(monkeypatch, None)
    ledger = Ledger(omni_db_url)
    first = _run(registry, job, ledger, tmp_path, rules)
    assert first.status == "ok" and first.cost_usd is None
    second = _run(registry, job, ledger, tmp_path, rules)
    assert second.status == "refused" and "unknown cost" in second.reason


def test_failure_reconciles_reserved_against_actual_cost(omni_db_url, harness, monkeypatch):
    tmp_path, stub, rules = harness
    job = f"fail-{uuid.uuid4().hex[:8]}"
    registry = _registry(tmp_path, stub, f"""
        {job}: {{domain: omni, harness: script, command: [/bin/sh, -c, "exit 3"], monthly_usd: 10}}
    """)
    _stub_cost(monkeypatch, 2.5)
    ledger = Ledger(omni_db_url)
    result = _run(registry, job, ledger, tmp_path, rules)
    assert result.status == "failed"
    rows = _rows(omni_db_url, job)
    finished = [r for r in rows if r[0] == "failed"]
    assert len(finished) == 1
    assert float(finished[0][1]) == pytest.approx(2.5)
    assert finished[0][2] is None
    assert ledger.month_spend(job) == pytest.approx(2.5)
    assert ledger.month_reserved(job) == 0.0
    again = _run(registry, job, ledger, tmp_path, rules)
    assert again.status == "failed"


def test_timeout_reconciles_reserved_against_actual_cost(omni_db_url, harness, monkeypatch):
    tmp_path, stub, rules = harness
    job = f"slow-{uuid.uuid4().hex[:8]}"
    registry = _registry(tmp_path, stub, f"""
        {job}:
          domain: omni
          harness: script
          command: [/bin/sleep, "5"]
          timeout_s: 1
          monthly_usd: 10
    """)
    _stub_cost(monkeypatch, 0.4)
    ledger = Ledger(omni_db_url)
    result = _run(registry, job, ledger, tmp_path, rules)
    assert result.status == "timeout"
    rows = _rows(omni_db_url, job)
    timed = [r for r in rows if r[0] == "timeout"]
    assert len(timed) == 1
    assert float(timed[0][1]) == pytest.approx(0.4)
    assert timed[0][2] is None
    assert ledger.month_reserved(job) == 0.0
    follow = _run(registry, job, ledger, tmp_path, rules)
    assert follow.status == "timeout"


def test_month_rollover_ignores_last_months_spend(omni_db_url, harness, monkeypatch):
    tmp_path, stub, rules = harness
    job = f"roll-{uuid.uuid4().hex[:8]}"
    registry = _registry(tmp_path, stub, f"""
        {job}: {{domain: omni, harness: script, command: [/bin/echo, hi], monthly_usd: 10}}
    """)
    _seed_spend(omni_db_url, job, 10.0, months_ago=1)
    _stub_cost(monkeypatch, 1.0)
    ledger = Ledger(omni_db_url)
    assert ledger.month_spend(job) == 0.0
    result = _run(registry, job, ledger, tmp_path, rules)
    assert result.status == "ok"
    assert ledger.month_spend(job) == pytest.approx(1.0)


def test_unbudgeted_job_is_not_capped(omni_db_url, harness, monkeypatch):
    tmp_path, stub, rules = harness
    job = f"free-{uuid.uuid4().hex[:8]}"
    registry = _registry(tmp_path, stub, f"""
        {job}: {{domain: omni, harness: script, command: [/bin/echo, hi]}}
    """)
    _seed_spend(omni_db_url, job, 99.0)
    _stub_cost(monkeypatch, 5.0)
    result = _run(registry, job, Ledger(omni_db_url), tmp_path, rules)
    assert result.status == "ok"


def test_ledger_unavailable_refuses_a_budgeted_job(harness, monkeypatch):
    tmp_path, stub, rules = harness
    registry = _registry(tmp_path, stub, """
        paid: {domain: omni, harness: script, command: [/bin/echo, hi], monthly_usd: 10}
        agent: {domain: omni, harness: opencode, prompt: "0", monthly_usd: 10}
        feed: {domain: omni, harness: script, command: [/bin/echo, hi]}
    """)
    _stub_cost(monkeypatch, 1.0)
    down = Ledger("postgresql://omni@127.0.0.1:1/omni")
    paid = _run(registry, "paid", down, tmp_path, rules)
    agent = _run(registry, "agent", down, tmp_path, rules)
    assert paid.status == "refused" and paid.exit_code == runner.EXIT_NO_LEDGER
    assert agent.status == "refused" and agent.exit_code == runner.EXIT_NO_LEDGER
    assert "ledger unavailable" in paid.reason
    feed = _run(registry, "feed", down, tmp_path, rules)
    assert feed.status == "ok"


def test_admit_is_atomic_under_row_lock(omni_db_url):
    ledger = Ledger(omni_db_url)
    job = f"lock-{uuid.uuid4().hex[:8]}"
    _seed_spend(omni_db_url, job, 9.0)
    common = dict(job=job, domain="omni", harness="script", model=None,
                  registry_sha="sha", log_path=None, monthly_usd=10.0)
    first_id, first_reason = ledger.admit(**common)
    second_id, second_reason = ledger.admit(**common)
    assert first_id and first_reason is None
    assert second_id is None and "monthly budget reached" in second_reason
    assert ledger.month_reserved(job) == pytest.approx(1.0)
    ledger.finish(first_id, status="ok", exit_code=0, reason=None, cost_usd=0.25,
                  cost_source="test", tokens_in=None, tokens_out=None, model=None)
    assert ledger.month_reserved(job) == 0.0
    assert ledger.month_spend(job) == pytest.approx(9.25)
