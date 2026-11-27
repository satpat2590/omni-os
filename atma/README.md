# Atma

Atma is the personal growth domain included in Omni OS. Its native Mac application manages tasks and shows the World Tree. Install from the repository root and open Atma from your user Applications folder.

Choose **New task** to set the activity, outcome, tag and schedule together. Automatic tagging considers the activity and outcome. Choosing a tree path yourself takes precedence over classification. In **Edit task**, keep the current tags, select a replacement or switch back to automatic classification.

For a daily gym goal choose **Daily**. For gym every third day choose three. For three flexible gym days choose **Days per week** and three. The task list shows the current count and target. Each accepted routine check-in earns 10 points. Once today's check-in or the period target is recorded, the check-in control is disabled. **History** retains each recorded completion and optional note after edits or archival. **World Tree** uses the current tree for rollups.

The `api` directory contains the domain logic, database migrations and optional REST interface. The `mcp` directory contains an optional adapter for external tools. The desktop installation uses the domain logic directly over its private database socket. See [Omni's data model](../docs/DATA-MODEL.md).

Atma refreshes its open task list, World Tree and history on committed changes. Connect a script, external agent or the Telegram phone pilot using the [Atma MCP setup](mcp/README.md).
