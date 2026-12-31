"""Return only the Soul Tree fields Gardener uses for status and inspection."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from atma.soul_tree.schema import load_tree


def summary(path):
    return [
        {
            "id": node.id,
            "name": node.name,
            "category": node.category,
            "parent": node.parent or "",
            "description": node.description,
            "exampleCount": len(node.examples),
            "hasDependencies": bool(node.tag_dependencies),
        }
        for node in load_tree(path).nodes
    ]


if __name__ == "__main__":
    print(json.dumps(summary(sys.argv[1]), ensure_ascii=False))
