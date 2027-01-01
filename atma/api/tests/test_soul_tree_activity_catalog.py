"""OMNI-115: the pre-tagged activity catalog shipped with the Soul Tree."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from atma.cli import main as cli_main  # noqa: E402
from atma.soul_tree import load_tree, rename_node, save_tree, validate_catalog  # noqa: E402
from utils import governance, router, taxonomy  # noqa: E402

SOUL_TREE_DIR = REPO_ROOT / "atma" / "soul_tree"
CATALOG = SOUL_TREE_DIR / "activity_catalog.yaml"
TREE = SOUL_TREE_DIR / "omni_soul_tree.yaml"


@pytest.fixture(autouse=True)
def bundled_catalog(monkeypatch):
    for name in ("ATMA_ACTIVITY_CATALOG", "ATMA_SOUL_TREE_PACK", "ATMA_SOUL_TREE_PATH"):
        monkeypatch.delenv(name, raising=False)
    taxonomy.reset()
    yield
    taxonomy.reset()


def node_of(title, description="", hint=None, **kw):
    hit = taxonomy.match(title, description, hint, **kw)
    if hit is None:
        return None
    return "errand" if hit.is_errand else hit.paths[0].node_id


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("title, node", [
    ("Leg day", "physical/strength-training"),
    ("leg day.", "physical/strength-training"),
    ("Go for a run", "physical/endurance/running"),
    ("run 5k", "physical/endurance/running"),
    ("Run a 10k this morning", "physical/endurance/running"),   # tokens: numbers and filler
    ("read 20 pages", "mental/reading-and-research"),
    ("Read 35 pages tonight", "mental/reading-and-research"),
    ("meditate 10 min", "mental/mindfulness-and-focus/meditation-and-reflection"),
    ("Meditate for 15 minutes", "mental/mindfulness-and-focus/meditation-and-reflection"),
    ("PUSH-UPS", "physical/strength-training/push-ups"),
    ("Practice ひらがな", "mental/languages/japanese/hiragana"),
    ("Pay the electric bill", "financial/bills-and-obligations"),
    ("do the dishes", "errand"),
    ("Pick up dry cleaning before 6pm", "errand"),
    ("Do the dishes by 18:30", "errand"),
    ("Go for a run at 7:15 AM", "physical/endurance/running"),
    ("Leg day after 09:00.", "physical/strength-training"),
])
def test_catalog_matches_everyday_activities(title, node):
    assert node_of(title) == node


@pytest.mark.parametrize("title, description", [
    ("no run today", ""),                     # negation
    ("don't go for a run", ""),
    ("Skip leg day", ""),
    ("Pay rent?", ""),                        # a question states no intention yet
    ("Leg day", "actually just stretching"),  # a description can change the intent
    ("read", ""),                             # one generic word is too broad for a token match
    ("read emails", ""),                      # extra content words: not the same activity
    ("watch my friend run", ""),
    ("run the deploy script", ""),
    ("Pick up dry cleaning before 6pm?", ""),
    ("Pick up dry cleaning before 6pm", "for the theatre production"),
    ("Pick up dry cleaning before 6pm and call home", ""),
    ("Pick up dry cleaning before 25:00", ""),
    ("Pick up dry cleaning by 13pm", ""),
    ("Pick up dry cleaning at 6:82", ""),
    ("Pick up dry cleaning before dinner", ""),
    ("Skip leg day at 6pm", ""),
])
def test_catalog_is_conservative(title, description):
    assert taxonomy.match(title, description) is None


def test_hint_and_owner_kind_constrain_catalog_hits():
    assert node_of("Leg day", hint="physical") == "physical/strength-training"
    assert node_of("Leg day", hint="mental") is None
    # A root hint says "this is growth", and so does turning errands off: no catalog errand.
    assert node_of("do the dishes", hint="physical") is None
    assert node_of("do the dishes", errands=False) is None


def test_clock_suffix_respects_owner_override_and_exact_catalog_phrase():
    assert node_of("Pick up dry cleaning before 6pm", errands=False) is None
    assert node_of("Pick up dry cleaning before 6pm", hint="physical") is None
    exact = taxonomy.Activity("Walk at 6pm", kind="errand")
    catalog = taxonomy.Catalog(entries=(taxonomy.Activity("Walk", kind="errand"), exact))
    assert catalog.match("Walk at 6pm").activity == exact


def test_every_entry_matches_itself_to_its_own_nodes():
    catalog = taxonomy.load()
    assert catalog.revision >= 4 and len(catalog.entries) >= 80 and not catalog.skipped
    for entry in catalog.entries:
        for text in entry.phrases():
            hit = catalog.match(text)
            assert hit is not None, text
            if entry.is_errand:
                assert hit.is_errand, text
            else:
                # A node's second home comes after the entry's own nodes, marked as such.
                assert [p.node_id for p in hit.paths if p.source is None] == list(entry.nodes), text
                assert hit.how in ("phrase", "alias", "tokens")


def test_catalog_paths_are_v2_tree_paths_with_ancestors():
    paths = taxonomy.catalog_paths()
    assert ("Languages", "Japanese", "Hiragana") in paths["mental"]
    assert ("Languages", "Japanese") in paths["mental"]  # ancestors anchor moved tags
    assert "Practice hiragana" in paths["mental"][("Languages", "Japanese", "Hiragana")]
    assert set(paths) <= set(taxonomy.roots())
    assert taxonomy.catalog_paths("social").keys() == {"social"}


def test_lookup_keeps_its_contract():
    assert taxonomy.lookup("Practice piano") == ("mental", ["Music", "Piano"], "catalog")
    assert taxonomy.lookup("Something unknown", "", "physical") == ("physical", [], "pending")
    assert taxonomy.lookup("do the dishes") == ("unclassified", [], "pending")  # errands aren't paths
    with pytest.raises(ValueError):
        taxonomy.lookup("   ")


# ---------------------------------------------------------------------------
# No model: ATMA_CLASSIFIER=catalog
# ---------------------------------------------------------------------------

def test_preview_tags_catalog_hits_without_loading_any_model(monkeypatch):
    monkeypatch.setenv("ATMA_CLASSIFIER", "catalog")
    monkeypatch.setenv("ATMA_CLASSIFIER_NLP_DIR", "")
    router.reset()
    hit = governance.preview("Leg day", resolve_tags=False)
    assert hit["method"] == "catalog" and hit["source"] == "catalog" and hit["auto"] is True
    assert hit["suggestions"][0]["confidence"] == 1.0
    assert hit["suggestions"][0]["path"] == ["Strength Training"]
    assert hit["catalog"]["phrase"] == "Leg day" and hit["catalog"]["cadence"] == "once a week"
    # A schedule is read off the title first; the activity still comes from the catalog.
    routine = governance.preview("Meditate for 10 minutes every day", resolve_tags=False)
    assert routine["method"] == "catalog" and routine["kind"] == "routine"
    errand = governance.preview("do the laundry", resolve_tags=False)
    assert errand["kind"] == "errand" and errand["auto"] is False and errand["suggestions"] == []
    miss = governance.preview("Prepare slides about the quarterly roadmap", resolve_tags=False)
    assert miss["method"] == "pending" and miss["auto"] is False and miss["suggestions"] == []
    assert router._cache == {}, "no classifier may load while routing is off"


def test_catalog_off_switch(monkeypatch):
    monkeypatch.setenv("ATMA_ACTIVITY_CATALOG", "")
    taxonomy.reset()
    assert taxonomy.match("Leg day") is None
    assert taxonomy.revision() == 0


def test_stale_entry_is_skipped_at_runtime_not_fatal(tmp_path, monkeypatch, capsys):
    doc = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))
    doc["entries"].append({"phrase": "Juggle torches", "nodes": ["physical/juggling"], "kind": "task"})
    path = tmp_path / "catalog.yaml"
    path.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    monkeypatch.setenv("ATMA_ACTIVITY_CATALOG", str(path))
    taxonomy.reset()
    assert taxonomy.match("Juggle torches") is None
    assert node_of("Leg day") == "physical/strength-training"
    assert "Juggle torches" in taxonomy.load().skipped
    assert "missing Soul Tree nodes" in capsys.readouterr().out


def test_capture_links_catalog_tags_with_no_model(clean_db, monkeypatch):
    from utils.data import TaskCreate

    monkeypatch.setenv("ATMA_CLASSIFIER", "catalog")
    router.reset()
    row = governance.create(TaskCreate(title="run 5k"), 1, 1)
    decision = row["classification"]
    assert row["category"] == "physical"
    assert decision["method"] == "catalog" and decision["source"] == "catalog"
    assert decision["confidence"] == 1.0 and decision["path"] == ["Endurance", "Running"]
    assert decision["catalog_revision"] == taxonomy.revision()
    assert decision["catalog"]["match"] == "alias"
    assert governance.decision_tags(decision)
    errand = governance.create(TaskCreate(title="Take out the trash"), 1, 1)
    assert errand["category"] == governance.ERRAND and errand["classification"]["kind"] == "errand"
    assert not governance.decision_tags(errand["classification"])
    # The owner saying "task" overrides a catalog errand.
    owned = governance.create(TaskCreate(title="Take out the trash", kind="task"), 1, 1)
    assert owned["category"] != governance.ERRAND
    assert router._cache == {}


# ---------------------------------------------------------------------------
# Validation: `atma soul-tree validate`
# ---------------------------------------------------------------------------

def test_shipped_catalog_validates_against_shipped_tree():
    report = validate_catalog(load_tree(TREE), CATALOG)
    assert report["errors"] == []
    assert report["entries"] >= 80


def test_validate_fails_on_dangling_node(tmp_path, capsys):
    doc = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))
    doc["entries"].append({"phrase": "Juggle torches", "nodes": ["physical/juggling"], "kind": "task"})
    bad = tmp_path / "catalog.yaml"
    bad.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    code = cli_main(["tree", "validate", "--file", str(TREE), "--catalog", str(bad), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 1 and payload["valid"] is False
    assert any("physical/juggling" in err and err.startswith("catalog:") for err in payload["errors"])


def test_renaming_a_node_breaks_the_sibling_catalog(tmp_path, capsys):
    """A tree edit that leaves the catalog pointing at an old node id must fail validation."""
    tree = rename_node(load_tree(TREE), "physical/endurance/running", "Jogging")
    tree_path = tmp_path / "omni_soul_tree.yaml"
    save_tree(tree, tree_path)
    shutil.copy(CATALOG, tmp_path / "activity_catalog.yaml")
    code = cli_main(["tree", "validate", "--file", str(tree_path), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 1
    assert payload["catalog"]["file"] == str(tmp_path / "activity_catalog.yaml")
    assert any("physical/endurance/running" in err for err in payload["errors"])
    assert cli_main(["tree", "validate", "--file", str(tree_path), "--no-catalog"]) == 0


@pytest.mark.parametrize("entry, message", [
    ({"phrase": "Errand with a node", "nodes": ["physical/endurance"], "kind": "errand"}, "lists no nodes"),
    ({"phrase": "No nodes", "kind": "task"}, "1 to 2 Soul Tree node ids"),
    ({"phrase": "Bad kind", "nodes": ["physical/endurance"], "kind": "chore"}, "kind must be one of"),
    ({"phrase": "Bad cadence", "nodes": ["physical/endurance"], "cadence": "now and then"}, "cadence"),
    ({"phrase": "Go running", "nodes": ["physical/endurance/cycling"]}, "already listed"),
    ({"phrase": "Running go", "nodes": ["physical/endurance/cycling"]}, "same content words"),
    ({"phrase": "Typo", "nodes": ["physical/endurance"], "alias": ["x"]}, "unknown field"),
])
def test_validate_catches_bad_entries(entry, message):
    doc = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))
    doc["entries"].append(entry)
    errors = taxonomy.validate(doc, (n.id for n in load_tree(TREE).nodes))
    assert any(message in err for err in errors), errors


def test_pack_ships_its_own_catalog(tmp_path, monkeypatch):
    from atma.soul_tree.schema import save_tree

    pack = tmp_path / "pack"
    pack.mkdir()
    save_tree(load_tree(TREE), pack / "tree.yaml", sharded=False)
    doc = {"version": 1, "revision": 1, "entries": [
        {"phrase": "Climb the stairs", "nodes": ["physical/endurance"], "kind": "routine"}]}
    (pack / "my_catalog.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    (pack / "soul-tree-pack.json").write_text(json.dumps({"name": "p", "catalog_file": "my_catalog.yaml"}))
    assert taxonomy.catalog_path(pack) == pack / "my_catalog.yaml"
    monkeypatch.setenv("ATMA_SOUL_TREE_PACK", str(pack))
    taxonomy.reset()
    assert node_of("Climb the stairs") == "physical/endurance"
    assert taxonomy.match("Leg day") is None  # only this pack's catalog applies
    assert cli_main(["tree", "validate", "--file", str(pack)]) == 0


def test_japanese_dokim_and_dharma_catalog_phrases():
    assert node_of("Study for JLPT N5") == "mental/languages/japanese"
    assert node_of("Take a JLPT N5 practice test") == "mental/languages/japanese"
    assert node_of("Study for JLPT N5 practice test") == "mental/languages/japanese"
    assert node_of("Take a hiragana quiz") == "mental/languages/japanese/hiragana"
    assert node_of("Practice hiragana vowels") == "mental/languages/japanese/hiragana"
    assert node_of("Japanese audio immersion") == "mental/languages/japanese/listening"
