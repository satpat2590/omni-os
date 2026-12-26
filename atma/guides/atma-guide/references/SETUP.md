# Set up a portable Atma guide

This package contains no profile or credentials. Keep your existing agent's name and
teaching preferences in its private settings. Use a dedicated Atma connection. Start
with `read`, add `manage` for planning and exams or `check_in` for requested activity
logs. Never give a guide `confirm`. Only connect a host you trust with personal records.

## Load the folder

Unzip into a new directory. Open the folder containing `guides/` and `mcp/`.
Use one of these options, then reload skills or start a fresh session.

- Hermes — add the absolute path of `guides` to `skills.external_dirs` in the selected
  profile's `config.yaml`.
- Pi — add the absolute path of `guides/atma-guide` to the `skills` array in `settings.json`.
- Other hosts — use `guides/atma-guide/SKILL.md` as instructions, keeping its scripts
  and references beside it. Make Atma MCP tools or a Python 3 shell available.

## Pair once if needed

Already connected over MCP? Ask the agent to call `atma_whoami` and check the permissions.
Otherwise, on the Omni host, run this in the installed checkout with the bridge online,
substituting the bridge address reachable from the agent.

```sh
./.omni-local/api/bin/python scripts/atma_agent.py invite "Study guide" --allow read --url https://bridge.example.test
```

On the agent's machine, run the pairing command printed by the host, using the packaged
`mcp/atma_pair.py` and `--client env`. Keep the fingerprint argument for a private CA.
Use a private terminal and keep the one-time code out of chat. For example, with a
publicly trusted certificate and the code in `PAIRING_CODE`, run from the unzipped folder.

```sh
python3 mcp/atma_pair.py https://bridge.example.test "$PAIRING_CODE" --client env
```

Set the returned `ATMA_REST_BASE`, `ATMA_CONNECTION_FILE` and optional `ATMA_CA_FILE`
in the private profile's environment. Leave the credential in its private file outside
the package. Check access from the unzipped folder.

```sh
python3 guides/atma-guide/scripts/atma.py atma_whoami
```

Ask for a short lesson based on a current goal. The guide can teach with read access
alone. To update, unpack the next release alongside this one and switch the skill path.
Keep the same connection. To disconnect, remove the skill and revoke that connection
on the host with `scripts/atma_agent.py revoke CONNECTION_UUID`.
