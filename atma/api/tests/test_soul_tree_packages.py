"""Soul Tree packages (pack format 2) and the instance registry (OMNI-215).

Packages here are built from copies of the reference tree, so they pass the same strict gates CI
holds the reference tree to. Every registry lives in tmp_path.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from atma.cli import main as cli_main  # noqa: E402
from atma.soul_tree import load_tree, registry, resolve_soul_tree_pack  # noqa: E402

SOUL_TREE = REPO_ROOT / "atma" / "soul_tree"


def make_pack(root: Path, tree_id="language-learning", version="1.0.0", *, tweak=None, **manifest):
    """A format 2 package folder holding a copy of the reference tree, catalog and drift policy."""
    root.mkdir(parents=True, exist_ok=True)
    tree = load_tree(SOUL_TREE / "omni_soul_tree.yaml").to_dict()
    if tweak:
        tweak(tree)
    (root / "tree.yaml").write_text(yaml.safe_dump(tree, sort_keys=False, allow_unicode=True), encoding="utf-8")
    shutil.copyfile(SOUL_TREE / "activity_catalog.yaml", root / "activity_catalog.yaml")
    shutil.copyfile(SOUL_TREE / "drift_policy.yaml", root / "drift_policy.yaml")
    body = {"pack_version": 2, "tree_id": tree_id, "version": version, "name": "Language learning",
            "owner": "a-community-group", "schema_version": 2, "license": "CC-BY-4.0",
            "governance": {"forked_from": {"tree_id": "omni-soul-tree", "version": "1.0.0"}}, **manifest}
    (root / "soul-tree-pack.json").write_text(json.dumps(body), encoding="utf-8")
    return root


def sharpen_one_example(tree):
    node = tree["nodes"][0]
    node["examples"][0] = node["examples"][0] + " with a timer"


def starve_one_node(tree):
    tree["nodes"][-1]["examples"] = tree["nodes"][-1]["examples"][:2]


# ---------------------------------------------------------------- the format

def test_format_two_carries_an_identity(tmp_path):
    pack = resolve_soul_tree_pack(make_pack(tmp_path / "p"))
    assert (pack.tree_id, pack.version, pack.owner, pack.schema_version) == (
        "language-learning", "1.0.0", "a-community-group", 2)
    assert pack.ref == "language-learning@1.0.0" and pack.license == "CC-BY-4.0"
    assert pack.governance["forked_from"]["tree_id"] == "omni-soul-tree"
    assert pack.to_dict()["tree_id"] == "language-learning"


@pytest.mark.parametrize("change, message", [
    ({"tree_id": None}, "tree_id must be"),
    ({"tree_id": "Language Learning"}, "lowercase slug"),
    ({"version": "1.0"}, "semantic"),
    ({"owner": ""}, "owner must be"),
    ({"schema_version": 7}, "schema_version must be"),
    ({"governance": ["x"]}, "governance must be"),
    ({"governance": {"forked_from": {"tree_id": "Nope"}}}, "forked_from"),
    ({"pack_version": 3}, "not supported"),
])
def test_format_two_rejects_a_bad_identity(tmp_path, change, message):
    folder = make_pack(tmp_path / "p")
    manifest = json.loads((folder / "soul-tree-pack.json").read_text())
    manifest.update(change)
    manifest = {k: v for k, v in manifest.items() if v is not None}
    (folder / "soul-tree-pack.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match=message):
        resolve_soul_tree_pack(folder)


def test_the_reference_tree_is_a_package_that_passes_its_own_gates():
    pack = registry.reference_pack()
    assert pack.ref.startswith("omni-soul-tree@") and pack.tree_path.name == "omni_soul_tree.yaml"
    report = registry.check_pack(pack)
    assert report["ok"], report["errors"]
    members = [rel for rel, _ in registry.package_members(pack)]
    assert {"soul-tree-pack.json", "omni_soul_tree.yaml", "activity_catalog.yaml", "drift_policy.yaml"} <= set(members)
    assert all(rel.startswith("snapshots/") for rel in members if rel.endswith(".json") and "/" in rel)
    assert not [rel for rel in members if rel.endswith(".py") or rel.endswith(".md")]


def test_check_names_what_fails(tmp_path):
    starved = registry.check_pack(make_pack(tmp_path / "starved", tweak=starve_one_node))
    assert not starved["ok"] and any(e.startswith("audit:") for e in starved["errors"])

    legacy = make_pack(tmp_path / "legacy")
    (legacy / "soul-tree-pack.json").write_text(json.dumps({"pack_version": 1, "name": "legacy"}))
    assert any("no identity" in e for e in registry.check_pack(legacy)["errors"])

    mismatch = make_pack(tmp_path / "mismatch", schema_version=1)
    assert any("schema 2, the manifest says 1" in e for e in registry.check_pack(mismatch)["errors"])

    assert registry.check_pack(tmp_path / "missing")["errors"]


# ---------------------------------------------------------------- the registry

def test_install_copies_only_the_named_files_and_is_idempotent(tmp_path):
    reg = tmp_path / "registry"
    source = make_pack(tmp_path / "src")
    (source / "notes.txt").write_text("not part of the package")
    (source / "run_me.py").write_text("raise SystemExit")

    first = registry.install(source, registry=reg)
    assert first["installed"] is True
    entry = first["package"]
    assert entry["ref"] == "language-learning@1.0.0" and entry["active"] is False and entry["drift"] is None
    installed = reg / "packages" / "language-learning" / "1.0.0"
    assert sorted(p.name for p in installed.iterdir()) == [
        "activity_catalog.yaml", "drift_policy.yaml", "soul-tree-pack.json", "tree.yaml"]
    assert registry.check_pack(installed)["ok"]
    assert registry.package_digest(resolve_soul_tree_pack(installed)) == entry["package_digest"]

    again = registry.install(source, registry=reg)
    assert again["installed"] is False and again["package"]["package_digest"] == entry["package_digest"]
    state = json.loads((reg / "registry.json").read_text())
    assert [p["version"] for p in state["packages"]] == ["1.0.0"] and state["active"] is None


def test_a_release_never_changes_and_a_new_version_reports_its_drift(tmp_path):
    reg = tmp_path / "registry"
    registry.install(make_pack(tmp_path / "v1"), registry=reg)
    with pytest.raises(registry.RegistryError, match="different content"):
        registry.install(make_pack(tmp_path / "v1-edited", tweak=sharpen_one_example), registry=reg)

    newer = registry.install(make_pack(tmp_path / "v11", version="1.1.0", tweak=sharpen_one_example), registry=reg)
    assert newer["package"]["drift"] == {"from": "language-learning@1.0.0", "tier": 0, "action": "reembed_only"}
    listed = registry.list_packages(reg)
    assert [e.ref for e in listed][1:] == ["language-learning@1.0.0", "language-learning@1.1.0"]
    assert listed[0].builtin and listed[0].active
    assert registry.find_package("language-learning", registry=reg).version == "1.1.0"
    assert registry.find_package("language-learning", "1.0.0", registry=reg).version == "1.0.0"


def test_install_refuses_a_failing_package_and_the_reference_id(tmp_path):
    reg = tmp_path / "registry"
    with pytest.raises(registry.RegistryError) as failed:
        registry.install(make_pack(tmp_path / "starved", tweak=starve_one_node), registry=reg)
    assert any(d.startswith("audit:") for d in failed.value.details)
    with pytest.raises(registry.RegistryError, match="reference tree"):
        registry.install(make_pack(tmp_path / "impostor", tree_id="omni-soul-tree"), registry=reg)
    assert not list(reg.glob("packages/*/*")) and not list(reg.glob("packages/*"))


def test_use_accepts_valid_community_trees_and_blocks_incompatible(tmp_path):
    reg = tmp_path / "registry"
    registry.install(make_pack(tmp_path / "src"), registry=reg)
    activated = registry.use("language-learning", registry=reg)
    assert activated.ref == "language-learning@1.0.0" and activated.active is True
    assert registry.active_package(reg).ref == "language-learning@1.0.0"
    assert registry.use("omni-soul-tree", registry=reg).active is True
    assert json.loads((reg / "registry.json").read_text())["active"] is None
    with pytest.raises(registry.RegistryError, match="No Soul Tree package"):
        registry.use("nowhere", registry=reg)
    # Tampered schema_version in registry metadata is still blocked
    state_file = reg / "registry.json"
    state = json.loads(state_file.read_text())
    state["packages"][0]["schema_version"] = 99
    state_file.write_text(json.dumps(state))
    with pytest.raises(registry.SwitchBlocked, match="unsupported"):
        registry.use("language-learning", registry=reg)


def test_remove_keeps_the_reference_and_the_active_tree(tmp_path, monkeypatch):
    reg = tmp_path / "registry"
    registry.install(make_pack(tmp_path / "v1"), registry=reg)
    registry.install(make_pack(tmp_path / "v11", version="1.1.0", tweak=sharpen_one_example), registry=reg)
    reference = registry.reference_pack()
    with pytest.raises(registry.RegistryError, match="reference tree"):
        registry.remove(reference.tree_id, reference.version, registry=reg)
    with pytest.raises(registry.RegistryError, match="No Soul Tree package"):
        registry.remove("language-learning", "9.9.9", registry=reg)

    # Once the runtime accepts other trees (OMNI-214/216), the active one still can't be removed.
    monkeypatch.setattr(registry, "runtime_accepts", lambda entry: True)
    registry.use("language-learning", "1.1.0", registry=reg)
    assert registry.active_package(reg).ref == "language-learning@1.1.0"
    with pytest.raises(registry.RegistryError, match="is active"):
        registry.remove("language-learning", "1.1.0", registry=reg)

    removed = registry.remove("language-learning", "1.0.0", registry=reg)
    assert removed.ref == "language-learning@1.0.0"
    assert not (reg / "packages" / "language-learning" / "1.0.0").exists()
    assert [e.ref for e in registry.list_packages(reg)][1:] == ["language-learning@1.1.0"]


def test_the_registry_folder_comes_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv(registry.REGISTRY_ENV, str(tmp_path / "from-env"))
    assert registry.registry_dir() == tmp_path / "from-env"
    registry.install(make_pack(tmp_path / "src"))
    assert (tmp_path / "from-env" / "registry.json").is_file()
    monkeypatch.delenv(registry.REGISTRY_ENV)
    assert registry.registry_dir() == registry.DEFAULT_REGISTRY_DIR


def test_a_broken_registry_file_is_reported_not_overwritten(tmp_path):
    reg = tmp_path / "registry"
    reg.mkdir()
    (reg / "registry.json").write_text("{not json")
    with pytest.raises(registry.RegistryError, match="not valid JSON"):
        registry.install(make_pack(tmp_path / "src"), registry=reg)
    assert (reg / "registry.json").read_text() == "{not json"


def test_a_symlinked_member_is_refused_before_anything_is_installed(tmp_path):
    reg = tmp_path / "registry"
    source = make_pack(tmp_path / "src")
    (source / "tree.yaml").rename(source / "real.yaml")
    (source / "tree.yaml").symlink_to("real.yaml")
    assert any(e.startswith("files:") and "symlink" in e for e in registry.check_pack(source)["errors"])
    with pytest.raises(registry.RegistryError, match="symlink"):
        registry.install(source, registry=reg)
    assert not list(reg.glob("packages/*"))                                 # no release, no staging left


def test_versions_order_by_number_and_drift_uses_the_base_policy(tmp_path):
    reg = tmp_path / "registry"
    newest = make_pack(tmp_path / "v2", version="2.0.0")
    policy = yaml.safe_load((SOUL_TREE / "drift_policy.yaml").read_text())
    policy["tiers"]["tier_0_reembed"]["action"] = "package_says_free"
    (newest / "drift_policy.yaml").write_text(yaml.safe_dump(policy))
    registry.install(newest, registry=reg)
    older = registry.install(make_pack(tmp_path / "v15", version="1.5.0", tweak=sharpen_one_example), registry=reg)
    assert older["package"]["drift"]["from"] == "language-learning@2.0.0"
    assert older["package"]["drift"]["action"] == "reembed_only"            # omni-os's policy, not the package's
    assert registry.find_package("language-learning", registry=reg).version == "2.0.0"
    assert [e.version for e in registry.list_packages(reg)][1:] == ["1.5.0", "2.0.0"]


def test_remove_only_deletes_its_own_release_folder(tmp_path):
    reg = tmp_path / "registry"
    registry.install(make_pack(tmp_path / "a"), registry=reg)
    registry.install(make_pack(tmp_path / "b", tree_id="other-tree"), registry=reg)
    state = json.loads((reg / "registry.json").read_text())
    state["packages"][0]["path"] = "packages"                               # a hand-edited or damaged entry
    (reg / "registry.json").write_text(json.dumps(state))
    with pytest.raises(registry.RegistryError, match="expected packages/language-learning/1.0.0"):
        registry.remove("language-learning", "1.0.0", registry=reg)
    assert (reg / "packages" / "other-tree" / "1.0.0" / "tree.yaml").is_file()


@pytest.mark.parametrize("content, message", [
    (b"\xff\xfe not text", "not valid JSON"),
    (json.dumps({"format": 1, "active": None, "packages": ["x"]}).encode(), "lists a package"),
    (json.dumps({"format": 1, "active": "lang", "packages": []}).encode(), "active must be"),
])
def test_a_damaged_registry_is_a_clear_error(tmp_path, content, message):
    reg = tmp_path / "registry"
    reg.mkdir()
    (reg / "registry.json").write_bytes(content)
    with pytest.raises(registry.RegistryError, match=message):
        registry.list_packages(reg)
    assert (reg / "registry.json").read_bytes() == content


def test_a_dangling_active_tree_is_reported(tmp_path):
    reg = tmp_path / "registry"
    reg.mkdir()
    (reg / "registry.json").write_text(json.dumps(
        {"format": 1, "active": {"tree_id": "gone", "version": "1.0.0"}, "packages": []}))
    with pytest.raises(registry.RegistryError, match="isn't installed"):
        registry.active_package(reg)


def test_use_and_remove_never_create_a_registry(tmp_path):
    reg = tmp_path / "typo"
    assert registry.use("omni-soul-tree", registry=reg).active is True
    with pytest.raises(registry.RegistryError, match="No Soul Tree package"):
        registry.remove("language-learning", "1.0.0", registry=reg)
    assert not reg.exists()


# ---------------------------------------------------------------- the CLI

def test_cli_package_commands(tmp_path, capsys):
    reg = str(tmp_path / "registry")
    source = str(make_pack(tmp_path / "src"))

    assert cli_main(["soul-tree", "package", "check", source, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    starved = str(make_pack(tmp_path / "starved", tweak=starve_one_node))
    assert cli_main(["soul-tree", "package", "check", starved]) == 1
    capsys.readouterr()

    assert cli_main(["soul-tree", "package", "install", source, "--registry", reg, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["package"]["ref"] == "language-learning@1.0.0"
    assert cli_main(["soul-tree", "package", "install", source, "--registry", reg]) == 0
    assert "Already installed" in capsys.readouterr().out

    assert cli_main(["soul-tree", "packages", "list", "--registry", reg, "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [(e["ref"].split("@")[0], e["active"]) for e in listed] == [
        ("omni-soul-tree", True), ("language-learning", False)]

    assert cli_main(["soul-tree", "package", "show", "language-learning", "--registry", reg]) == 0
    assert "a-community-group" in capsys.readouterr().out

    assert cli_main(["soul-tree", "package", "use", "language-learning", "--registry", reg, "--json"]) == 0
    used = json.loads(capsys.readouterr().out)
    assert used["active"] is True and used["ref"] == "language-learning@1.0.0"
    assert cli_main(["soul-tree", "package", "use", "omni-soul-tree", "--registry", reg]) == 0
    assert "Active: omni-soul-tree@" in capsys.readouterr().out

    assert cli_main(["soul-tree", "package", "remove", "language-learning", "1.0.0", "--registry", reg]) == 0
    assert "Removed: language-learning@1.0.0" in capsys.readouterr().out


def test_sharded_pack_check_install_and_members(tmp_path):
    from atma.soul_tree.schema import save_tree

    reg = tmp_path / "registry"
    source = make_pack(tmp_path / "sharded_src")
    tree = load_tree(source / "tree.yaml")
    save_tree(tree, source / "tree.yaml", sharded=True)

    pack = resolve_soul_tree_pack(source)
    members = [rel for rel, _ in registry.package_members(pack)]
    assert any(rel.startswith("tree/physical/") and rel.endswith(".yaml") for rel in members)
    assert len([rel for rel in members if rel.startswith("tree/")]) == 63

    report = registry.check_pack(pack)
    assert report["ok"], report["errors"]

    installed = registry.install(source, registry=reg)
    assert installed["installed"] is True
    inst_path = Path(installed["package"]["path"])
    assert (inst_path / "tree" / "physical" / "endurance.yaml").is_file()
    assert len(load_tree(inst_path).nodes) == len(tree.nodes)
