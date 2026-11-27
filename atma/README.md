# Atma

Atma is the personal growth domain included in Omni OS. It ships with a **CLI-first backend** (`atma/bin/atma`), a decoupled declarative **Soul Tree** (`atma/soul_tree/omni_soul_tree.yaml`), a swappable two-stage **hierarchical classifier** (`api/utils/classifiers/`), an MCP bridge (`mcp/`), and a native Mac application.

## CLI quickstart

```bash
atma/bin/atma install-cli          # install `atma` onto ~/.local/bin
atma migrate                       # apply pending Atma SQL migrations
atma add-task                      # interactive task menu (or pass a title + --json)
atma list-tasks
atma complete-task                 # interactive picker (or pass task ID)
atma tree show                     # inspect the Soul Tree
atma tree validate                 # validate Soul Tree YAML
atma tree sync                     # sync Soul Tree nodes into public.tags
scripts/atma-classify eval         # evaluate hierarchical root -> leaf classification
```

## Native app & routines

Choose **New task** to set the activity, outcome, tag and schedule together. Automatic tagging considers the activity and outcome. Choosing a tree path yourself takes precedence over classification. In **Edit task**, keep the current tags, select a replacement or switch back to automatic classification.

For a daily gym goal choose **Daily**. For gym every third day choose three. For three flexible gym days choose **Days per week** and three. The task list shows the current count and target. Each accepted routine check-in earns 10 points. Once today's check-in or the period target is recorded, the check-in control is disabled. **History** retains each recorded completion and optional note after edits or archival. **World Tree** uses the current tree for rollups.

## Structure

* `soul_tree/` — version-controlled Soul Tree YAML (`omni_soul_tree.yaml`) and pure schema/validation/diff/sync operations (`schema.py`), kept separate from user tasks so Soul Trees are swappable and PR-editable (see `.agents/skills/atma-soul-tree/SKILL.md`).
* `cli.py` & `bin/atma` — CLI-first task, migration, and Soul Tree interface (interactive terminal menus for humans, `--json` for agents and dashboards).
* `api/` — domain logic, append-only SQL migrations (`000`–`006`), governed classification, swappable hierarchical classifiers (`api/utils/classifiers/`), routines, and optional FastAPI interface.
* `mcp/` — scoped local MCP bridge and Telegram phone pilot. See [Atma MCP setup](mcp/README.md) and [Omni's data model](../docs/DATA-MODEL.md).
