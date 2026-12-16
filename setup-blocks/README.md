# Setup blocks

Shared typed setup paths. Each dashboard workspace (project) keeps its own: `workspaces/<workspace>/<platform>/<package>/<name>/<revision>.json`,
with `workspaces.json` naming each workspace's folder. Tools pick the workspace from `workspace_id` or the driver
session's cases; another project's blocks are never used. Save and read them with
the Scout MCP tools (`save_setup_block`, `list_setup_blocks`, `get_setup_block`, `run_setup_block`, `draft_setup_block`), not by hand.
Commit and push a saved block so the team gets it. See "Setup blocks" in [docs/mcp.md](../docs/mcp.md).

## Twomi UAT (`workspaces/twomi-uat`, `com.torilab.twomi.uat`, Android)

Transcribed from the CA-5567 setup generator, whose typed setup ran in that ticket's cases. Not re-run on a device as blocks yet.
The blocks, their params and what each ends on are in the generated [MAP.md](workspaces/twomi-uat/Android/com.torilab.twomi.uat/MAP.md).
`run_setup_block` runs any of them on a device with the blocks before it.

A case that starts on Step 3 with Anime lists, in order:

```json
[{"id": "step1", "operation": "USE_BLOCK", "package": "com.torilab.twomi.uat", "block": "create_step1"},
 {"id": "step2", "operation": "USE_BLOCK", "package": "com.torilab.twomi.uat", "block": "create_step2", "params": {"style": "Anime"}},
 {"id": "faces", "operation": "USE_BLOCK", "package": "com.torilab.twomi.uat", "block": "create_faces",
  "params": {"description": "Long silver hair, big blue eyes, school cardigan"}},
 {"id": "step3", "operation": "USE_BLOCK", "package": "com.torilab.twomi.uat", "block": "create_step3"}]
```

Pass the same `name` to every block if you change it from Mio. The case needs only `setup_blocks` in its
`required_capabilities`; what the blocks themselves need (`text_entry`, and `target_gestures` for Chibi) is added at run start.
