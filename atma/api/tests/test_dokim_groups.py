"""Dokim groups (OMNI-317): one proof per cluster of Soul Tree nodes, confirming check-ins only."""
from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone

import pytest

from utils.dharma import complete_task_record
from utils import dokim, dokim_groups, dokim_rules, dokim_runner, taxonomy
from utils.data import CompletionData

NOON = datetime(2026, 7, 29, 12, 0, tzinfo=timezone.utc)
STRENGTH = ("Strength Training", "Bench Press", "Barbell Bench Press")
RUNNING = ("Endurance", "Running", "Road and Distance Running")


@pytest.fixture(autouse=True)
def shipped_groups(monkeypatch):
    for name in ("ATMA_DOKIM_GROUPS", "ATMA_SOUL_TREE_PACK", "ATMA_SOUL_TREE_PATH"):
        monkeypatch.delenv(name, raising=False)


def _document():
    return taxonomy.load_document(taxonomy._SOUL_TREE_DIR / dokim_groups.GROUPS_FILENAME)


def _nodes():
    from atma.soul_tree.schema import load_tree

    return [node.to_dict() for node in load_tree(taxonomy.DEFAULT_TREE_PATH).nodes]


def _enable_whoop(db, signals=("workout", "daily_hr", "recovery")):
    db.query(
        """INSERT INTO public.plugin_configs (owner_id, plugin_id, enabled, managed_by, dokim_registered, atma_compat, streams)
           VALUES (1, 'whoop', true, 'atma', true, %s::jsonb, ARRAY['workouts'])""",
        (json.dumps({"compatible": True, "signal_types": list(signals)}),),
    )


def _workout(db, sport, *, at=NOON - timedelta(hours=1), minutes=45, strain=11.0, ext=None):
    ext = ext or f"workout:{sport}:{at.isoformat()}"
    db.query(
        """INSERT INTO public.plugin_records
               (owner_id, plugin_id, stream, external_id, record_type, observed_at, ended_at, normalized, raw, content_hash)
           VALUES (1, 'whoop', 'workouts', %s, 'workout', %s, %s, %s::jsonb, '{}'::jsonb, %s)""",
        (ext, at, at + timedelta(minutes=minutes),
         json.dumps({"duration_min": minutes, "strain": strain, "sport": sport}), f"sha256:{ext}"),
    )


def _task(db, *paths, category="physical", verification=None):
    tid = db.query(
        "INSERT INTO public.tasks (title, category, assigned_to, verification) VALUES ('t', %s, 1, %s::jsonb) RETURNING id",
        (category, json.dumps(verification) if verification else None))[0]["id"]
    for path in paths:
        parent = None
        for name in path:
            found = db.query(
                "SELECT id FROM public.tags WHERE category=%s AND name=%s AND parent_tag_id IS NOT DISTINCT FROM %s",
                (category, name, parent))
            parent = (found or db.query(
                "INSERT INTO public.tags (name, category, parent_tag_id) VALUES (%s,%s,%s) RETURNING id",
                (name, category, parent)))[0]["id"]
        db.query("INSERT INTO public.task_tags (task_id, tag_id) VALUES (%s,%s)", (tid, parent))
    return tid


def _check_in(tid, at=NOON):
    return complete_task_record(tid, CompletionData(notes=""), source="self_report", at=at)["completion_id"]


def _credit(db, cid):
    return db.query("SELECT credit_state FROM public.task_completions WHERE id=%s", (cid,))[0]["credit_state"]


def _sweep(db, **kwargs):
    return dokim_runner.run_dokim_checks(db, owner_id=1, now=NOON + timedelta(minutes=5), force_due=True, **kwargs)


# ---------------------------------------------------------------- the shipped file

def test_the_shipped_groups_fit_the_shipped_tree():
    assert dokim_groups.validate(_document(), [n["id"] for n in _nodes()]) == []


def test_every_node_resolves_the_same_from_its_id_and_from_its_tag_names():
    """Tasks carry tag names, groups carry node ids; a node where they differ would lose its rule."""
    nodes = {n["id"]: n for n in _nodes()}

    def by_name(node):
        head = by_name(nodes[node["parent"]]) if node.get("parent") else node["category"]
        return f"{head}/{dokim_rules._slugify(node['name'])}"

    assert [i for i, node in nodes.items() if by_name(node) != i] == []


def test_every_strength_endurance_and_japanese_node_has_its_cluster_group():
    groups = dokim_groups.load()
    ids = [n["id"] for n in _nodes()]
    cardio = {"cardio", "running", "cycling", "swimming", "rowing", "walking"}
    for node in ids:
        group = groups.for_node(node)
        if node.startswith("physical/strength-training"):
            assert group.id == "strength", node
        elif node.startswith("physical/endurance"):
            assert group.id in cardio, node
        elif node.startswith("mental/languages/japanese"):
            assert group.id.startswith("japanese") and group.proof in ("study", "self_report"), node
            assert (group.rule is None) == node.endswith(("/speaking", "/writing")), node
        elif node.startswith("mental/languages/hindi"):
            assert group.id.startswith("hindi") and group.proof in ("study", "self_report"), node
            assert (group.rule is None) == node.endswith(("/speaking", "/writing", "/listening")), node
        elif node.startswith("mental/languages"):
            assert (group.id, group.rule) == ("languages", None), node
        elif not node.startswith("physical/"):
            assert group is None or group.id.startswith(("cfa-", "music-")) or group.id in ("money-actions", "beyond-cfa"), node


def test_no_shipped_rule_names_a_provider_or_checks_a_task_in():
    for group in dokim_groups.load().groups:
        if group.rule:
            assert group.rule["auto_complete"] is False
            assert dokim_rules.rule_providers(group.rule) is None


@pytest.mark.parametrize("change, message", [
    (lambda g: g[0]["rule"].update(auto_complete=True), "auto_complete is not allowed"),
    (lambda g: g[0].update(nodes=["physical/nowhere"]), "the tree has no node physical/nowhere"),
    (lambda g: g[1].update(nodes=list(g[0]["nodes"])), "already belongs to group strength"),
    (lambda g: g[0].update(id=g[1]["id"]), "id must be a unique"),
    (lambda g: g[0].update(proof="vibes"), "proof must be one of"),
    (lambda g: g[0].update(rules={}), "unknown key(s) rules"),
    (lambda g: g[0]["rule"].update(clauses=[]), "non-empty list"),
])
def test_a_bad_group_is_reported(change, message):
    doc = copy.deepcopy(_document())
    change(doc["groups"])
    assert any(message in err for err in dokim_groups.validate(doc, [n["id"] for n in _nodes()]))


def test_a_broken_or_switched_off_file_never_raises(tmp_path, monkeypatch):
    bad = tmp_path / "groups.yaml"
    bad.write_text("groups: [")
    monkeypatch.setenv("ATMA_DOKIM_GROUPS", str(bad))
    assert dokim_groups.load().groups == ()
    monkeypatch.setenv("ATMA_DOKIM_GROUPS", "")
    assert dokim_groups.load().groups == ()


# ---------------------------------------------------------------- check-ins

def test_a_bench_press_check_in_is_verified_and_cites_its_group(clean_db):
    _enable_whoop(clean_db)
    cid = _check_in(_task(clean_db, STRENGTH))
    assert _credit(clean_db, cid) == "unverified"
    points = clean_db.query("SELECT points FROM public.task_completions WHERE id=%s", (cid,))[0]["points"]

    _workout(clean_db, "weightlifting")
    assert _sweep(clean_db)["verified"] == 1

    row = clean_db.query("SELECT credit_state, points FROM public.task_completions WHERE id=%s", (cid,))[0]
    assert (row["credit_state"], row["points"]) == ("verified", points)
    policy = dokim.list_assessments(cid, owner_id=1)[0]["policy"]
    assert policy["source"] == "group"
    assert policy["group"] == {"id": "strength", "revision": dokim_groups.load().revision}
    assert policy["rule"]["clauses"]


@pytest.mark.parametrize("path, sport, minutes, strain, verified", [
    (STRENGTH, "running", 45, 11, False),          # a run doesn't prove a bench press
    (RUNNING, "weightlifting", 45, 11, False),
    (RUNNING, "running", 12, 5, True),
    (STRENGTH, "weightlifting", 10, 11, False),    # too short
    (STRENGTH, "activity", 45, 11, True),          # no sport named, but hard work
    (STRENGTH, "activity", 45, 3, False),          # no sport named, and easy
    (("Movement", "Walking"), "activity", 45, 11, False),
    (("Sports and Athletics", "Martial Arts and Climbing", "Judo"), "martial-arts", 60, 9, True),
    (("Sports and Athletics", "Martial Arts and Climbing", "Judo"), "Martial_Arts", 60, 9, True),
    (("Sports and Athletics", "Martial Arts and Climbing", "Bouldering"), "boxing", 60, 9, False),
    (("Sports and Athletics", "Martial Arts and Climbing"), "rock_climbing", 60, 9, True),
    (("Sports and Athletics", "Team and Racket Sports"), "tennis", 60, 9, True),
    (("Sports and Athletics", "Team and Racket Sports", "Soccer"), "tennis", 60, 9, False),
    (("Movement",), "weightlifting", 45, 11, True),   # "Go to the gym"
    (("Movement",), "walking", 45, 11, False),
    (("Movement",), "sauna", 45, 11, False),
    (("Movement", "Breathwork Conditioning"), "weightlifting", 45, 11, False),
])
def test_the_sport_has_to_fit_the_node(clean_db, path, sport, minutes, strain, verified):
    _enable_whoop(clean_db)
    cid = _check_in(_task(clean_db, path))
    _workout(clean_db, sport, minutes=minutes, strain=strain)
    _sweep(clean_db)
    assert (_credit(clean_db, cid) == "verified") is verified


def test_an_evening_workout_counts_across_midnight_utc_and_an_old_one_does_not(clean_db):
    _enable_whoop(clean_db)
    after_midnight = datetime(2026, 7, 30, 1, 0, tzinfo=timezone.utc)
    cid = _check_in(_task(clean_db, STRENGTH), at=after_midnight)
    _workout(clean_db, "weightlifting", at=after_midnight - timedelta(hours=13), ext="workout:old")
    dokim_runner.run_dokim_checks(clean_db, owner_id=1, now=after_midnight, force_due=True)
    assert _credit(clean_db, cid) == "unverified"
    _workout(clean_db, "weightlifting", at=after_midnight - timedelta(hours=3), ext="workout:new")
    dokim_runner.run_dokim_checks(clean_db, owner_id=1, now=after_midnight, force_due=True)
    assert _credit(clean_db, cid) == "verified"


def test_a_group_never_checks_a_task_in(clean_db):
    _enable_whoop(clean_db)
    _task(clean_db, STRENGTH)
    _workout(clean_db, "weightlifting")
    # Another subtree's rule makes the proactive sweep run; the group must still not complete anything.
    dokim.upsert_subtree_rule(1, subtree_slug="mental", name="x", rule=dokim_rules.GYM_VERIFICATION_RULE)
    assert _sweep(clean_db, proactive=True)["proactive_completed"] == 0
    assert clean_db.query("SELECT 1 FROM public.task_completions") == []


def test_no_check_is_queued_when_nothing_could_prove_it(clean_db):
    _check_in(_task(clean_db, STRENGTH))                                                    # no plugin
    _enable_whoop(clean_db, signals=("daily_hr",))
    _check_in(_task(clean_db, STRENGTH))                                                    # wrong signal
    clean_db.query("UPDATE public.plugin_configs SET atma_compat = '{\"signal_types\": [\"workout\"]}'::jsonb")
    _check_in(_task(clean_db, ("Nutrition", "Weight Management")))                          # self-report
    _check_in(_task(clean_db, ("Languages", "Spanish"), category="mental"))                 # no exam yet
    _check_in(_task(clean_db, STRENGTH, verification={"verifier": "manual"}))               # opted out
    assert dokim.list_checks(owner_id=1) == []
    _check_in(_task(clean_db, STRENGTH))
    assert len(dokim.list_checks(owner_id=1)) == 1


def _resolved(db, tid):
    with db.cursor() as cur:
        cur.execute("SELECT * FROM public.tasks WHERE id=%s", (tid,))
        return dokim_rules.resolve_task_rule(cur, dict(cur.fetchone()), 1)


def test_the_task_rule_then_the_owner_rule_win_over_a_group(clean_db):
    _enable_whoop(clean_db)
    plain = _task(clean_db, STRENGTH)
    own = _task(clean_db, STRENGTH, verification={"automated": dokim_rules.GYM_VERIFICATION_RULE})
    assert _resolved(clean_db, plain).source == "group"
    dokim.upsert_subtree_rule(1, subtree_slug="physical", name="mine", rule=dokim_rules.GYM_VERIFICATION_RULE)
    assert _resolved(clean_db, plain).source == "subtree"
    assert _resolved(clean_db, own).source == "task"


def test_a_task_in_two_clusters_uses_the_one_that_can_be_proven(clean_db):
    _enable_whoop(clean_db)
    both = _resolved(clean_db, _task(clean_db, ("Nutrition", "Weight Management"), STRENGTH))
    assert both.group["id"] == "strength"
    assert dokim_rules.ResolvedRule.from_snapshot(both.snapshot()) == both


@pytest.mark.parametrize("title, sport", [
    ("Go to the gym", "weightlifting"), ("Workout", "functional-fitness"), ("Bench press 3x8", "weightlifting"),
    ("Run 5k", "running"), ("Bike ride", "cycling"), ("Swim laps", "swimming"), ("Walk 10000 steps", "walking"),
    ("Yoga class", "yoga"), ("Boxing class", "boxing"), ("Play tennis", "tennis"),
])
def test_everyday_titles_land_on_a_node_their_own_sport_proves(title, sport):
    path = taxonomy.match(title).paths[0]
    slug = "/".join(["physical", *(dokim_rules._slugify(p) for p in path.path)])
    signal = dokim_rules.SignalRecord("whoop", "workout", "w1", NOON, metrics={"sport": sport, "duration_min": 45, "strain": 5})
    group = dokim_groups.load().for_node(slug)
    assert dokim_rules.evaluate_rule(group.rule, [signal]).matched, (slug, group.id)
