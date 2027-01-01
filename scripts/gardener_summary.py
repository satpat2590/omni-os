"""Return only the Soul Tree fields Gardener uses for status and inspection."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from atma.soul_tree.schema import load_tree


def second_home(node, by_id):
    """The node's second home, or the one it inherits from its nearest ancestor that has one."""
    while node is not None and not node.also_in:
        node = by_id.get(node.parent) if node.parent else None
    return node.also_in[0] if node is not None else None


def summary(path):
    nodes = load_tree(path).nodes
    by_id = {node.id: node for node in nodes}
    return [
        {
            "id": node.id,
            "name": node.name,
            "category": node.category,
            "parent": node.parent or "",
            "description": node.description,
            "exampleCount": len(node.examples),
            "hasDependencies": bool(node.tag_dependencies),
            "secondHome": second_home(node, by_id),
            "detail": {
                "outcome": node.outcome,
                "includes": list(node.includes),
                "excludes": list(node.excludes),
                "examples": list(node.examples),
                "tag_dependencies": list(node.tag_dependencies),
            },
        }
        for node in nodes
    ]


if __name__ == "__main__":
    print(json.dumps(summary(sys.argv[1]), ensure_ascii=False))
