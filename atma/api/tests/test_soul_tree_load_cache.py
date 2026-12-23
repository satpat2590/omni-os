"""Loading a large Soul Tree is cached and uses libyaml; neither may change what is loaded."""
import yaml

from atma.soul_tree.drift import compute_content_hash, render_canonical_yaml
from atma.soul_tree.schema import DEFAULT_TREE_PATH, SAFE_LOADER, load_tree
from utils.classifiers.base import SoulTreeView


def test_the_fast_loader_reads_the_same_tree():
    raw = DEFAULT_TREE_PATH.read_text(encoding="utf-8")
    assert yaml.load(raw, Loader=SAFE_LOADER) == yaml.safe_load(raw)


def test_a_view_is_reused_until_the_file_changes(tmp_path):
    path = tmp_path / "tree.yaml"
    raw = DEFAULT_TREE_PATH.read_text(encoding="utf-8")
    path.write_text(raw, encoding="utf-8")
    first = SoulTreeView.from_yaml(path)
    assert SoulTreeView.from_yaml(path) is first

    node = first.nodes[0]
    path.write_text(raw.replace(f"name: {node.name}\n", "name: Renamed Here\n", 1), encoding="utf-8")
    assert SoulTreeView.from_yaml(path).get_node(node.id).name == "Renamed Here"


def test_the_content_hash_follows_edits_to_a_loaded_tree():
    tree = load_tree(DEFAULT_TREE_PATH)
    before = compute_content_hash(tree)
    assert compute_content_hash(tree) == before
    text = tree.nodes[0].description
    tree.nodes[0].description = text + " Edited."
    assert compute_content_hash(tree) != before
    tree.nodes[0].description = text
    assert compute_content_hash(tree) == before
    assert render_canonical_yaml(tree) == render_canonical_yaml(load_tree(DEFAULT_TREE_PATH))
