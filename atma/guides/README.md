# Atma Guiding Agent

The [Guiding Agent](../../docs/ATMA-ARCHITECTURE.md) is an optional teacher.
Dharma keeps your tasks, Odin maps them, Gardener curates the tree and Dokim
evaluates evidence. The guide works through a scoped connection and cannot
confirm a check-in for you or grant itself credit.

Give an agent you already use a view of your Soul Tree. Ask “What can I learn in ten minutes
that gets me closer to my goal?” It can choose a topic from Dharma, teach one step, review
your attempt and offer an exam in Atma. You can use every Atma feature and sit exams
without installing a guide.

The portable [`atma-guide`](atma-guide/SKILL.md) folder is the plugin. It includes the
curriculum, exam-writing instructions and a Python client for hosts without MCP. It needs
no separate service, model subscription or private repository. Your agent's name, voice,
language, pace, memory, channels, schedules and connections belong in its private profile.

## Load the skill

Use a trusted, stable checkout or a versioned copy. Choose one location per profile.

- **[Hermes](https://hermesagent.com/docs/user-guide/features/skills)** — Add the absolute
  path to this `atma/guides` directory to `skills.external_dirs` in the chosen profile's
  `config.yaml`. Merge it into the existing list. Use a read-only mount if the agent can edit
  skills. Alternatively, put the complete `atma-guide` folder in that profile's `skills/`.
- **[Pi](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/skills.md)** —
  Add the absolute path of `atma/guides/atma-guide` to the `skills` array in the agent's
  `settings.json`, or put the folder in `.pi/skills/` for one trusted project. Run `/reload`
  and try `/skill:atma-guide`.
- **Custom host** — Load `SKILL.md` as instructions. Resolve its references relative to
  the skill folder. Provide MCP tools or a way to execute the bundled script and pass JSON
  on stdin. A prompt-only host can teach from material you supply but cannot read Atma.

To hand another host the committed skill and the existing one-time pairing tool,
run this at the root of Omni OS. Send the zip and follow the included
[portable setup instructions](atma-guide/references/SETUP.md).

```sh
git archive --format=zip --output=atma-guide.zip HEAD:atma guides/atma-guide mcp/atma_pair.py
```

## Connect once

If this profile already has its own scoped Atma connection, keep it and check
`atma_whoami`. The connection name appears on exam offers. Never use an owner's app
credential or grant `confirm`. The bridge enforces the grant. A skill's instructions
alone cannot restrict a host that has broader access.

| Grant | What the guide can do |
|---|---|
| `read` (start here) | Read tasks, notes, tags, progress, exam results and (over MCP) Bhasa error diagnostics. Teach and draft a plan in chat. |
| Add `manage` | Save an agreed plan, edit a lesson link or filing, pin Bhasa focus drills (over MCP), write and offer exams. This grants broader task management too. |
| Add `check_in` independently | Log an activity you explicitly report and ask to record. |

Only use a host and model you trust with the information they receive. Grant each
profile its own connection. Choose one of these paths.

### On the Omni host

From the installed checkout, as its owner, with Omni running, choose a display name
and an unused private file outside the repository. Add optional permissions after `read`
only if you want them.

```sh
export ATMA_CONNECTION_FILE="$HOME/.atma-guide"
./.omni-local/api/bin/python scripts/atma_agent.py grant "Study guide" --allow read --file "$ATMA_CONNECTION_FILE"
```

For local MCP, use [the stdio configuration](../mcp/client.example.json) with the
absolute launcher and credential paths. For a shell host, use the running HTTP bridge
as below. Set the variables in that profile's environment so its tools inherit them.

```sh
export ATMA_REST_BASE=http://127.0.0.1:8765/api
python3 atma/guides/atma-guide/scripts/atma.py atma_whoami
```

Use the actual bridge port. If the HTTP bridge is off, see [bridge setup](../mcp/README.md).
Keep credentials out of prompts, skill files and version control.

### On another device

Use [one-time pairing](../mcp/README.md#pair-a-client-with-a-one-time-code) with the selected
permissions. Use `--client env` with `atma_pair.py` for the Python client. Give the profile
the resulting `ATMA_REST_BASE`, `ATMA_CONNECTION_FILE` and, for a private CA, `ATMA_CA_FILE`.
The helper uses the Python 3 standard library, requires HTTPS off loopback and refuses
redirects. For remote MCP, use the paired MCP URL and the host's private credential store.

## First lesson and updates

Start a fresh session. Try “Show me the Atma permissions you have, then suggest one
practice exercise from my current goals. Don't save anything.” Expect a permission
list and either a grounded suggestion or a question if your record is empty.
For a read-only connection the guide should leave any plan in chat.

A directory reference picks up changes on reload after you update the checkout. For a
copy, compare it first, move local preferences into the profile and replace only the
skill folder with the reviewed release. When migrating an older named guide, keep the
private profile and connection, disable its duplicate teaching instructions and load
`atma-guide` once. No gateway or schedule changes are required by the package.
Remove the skill path and [revoke its connection](../mcp/README.md#give-a-client-access)
to disconnect it.

## Who decides credit

The guide offers a test. Your Atma app checks for offers every ten seconds while visible
on a device paired with `confirm`. If you are filling in a form, sitting an exam or press
Escape, the offer waits as a button. Accept to answer in the app, where Atma grades the
exam. Declining suppresses offers in that subject for twelve hours. You can always open
**Exams** yourself.

A shipped exam can verify a check-in
through Dokim. An unreviewed guide exam can only self-verify the eligible mental study
task on its offer, including a retake within a day of acceptance. A routine's check-in
must be on the same day as the exam. Conversation, submitted work, Bhasa practice sessions
and agent output never grant verified credit by themselves. A guide cannot replace a shipped
exam or use a quiz to prove speaking, physical practice or work already covered by a Dokim
rule. To share a personal pack, submit it for review as a [shipped exam](../exams/README.md).

## Where to change it

| Responsibility | Public source |
|---|---|
| Teaching, planning and reviewing work | [Skill](atma-guide/SKILL.md) and [curriculum](atma-guide/references/CURRICULUM.md) |
| Authoring a pack | [Exam format](atma-guide/references/WRITING-EXAMS.md) and [shipped exams](../exams/README.md) |
| Calling Atma without MCP | [Portable client](atma-guide/scripts/atma.py) and [bridge contract tests](../api/tests/test_guide_skill.py) |
| Bhasa diagnostics and focus pins | [Bhasa routes](../mcp/bhasa_routes.py) and [Bhasa guide](../../docs/BHASA.md) |
| Offering an exam and determining eligibility | [Bridge routes](../mcp/exam_routes.py) and [guide rules](../api/utils/guide_exams.py) |
| Asking and grading questions | [Exam engine](../api/utils/exams.py) |
