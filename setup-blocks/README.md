# Setup blocks

Shared typed setup paths, one folder per block: `<platform>/<package>/<name>/<revision>.json`. Save and read them with
the Scout MCP tools (`save_setup_block`, `list_setup_blocks`, `get_setup_block`, `draft_setup_block`), not by hand.
Commit and push a saved block so the team gets it. See "Setup blocks" in [docs/mcp.md](../docs/mcp.md).

## Twomi UAT (`com.torilab.twomi.uat`, Android)

Transcribed from the CA-5567 setup generator, whose typed setup ran in that ticket's cases. Not re-run on a device as blocks yet.
Each block starts where the one before it ends:

| Block | Params | Ends on |
| --- | --- | --- |
| `create_step1` | – | An empty Step 1 of 3; any old draft discarded. Needs `account_username` on the case. |
| `create_step2` | `name` (Mio), `style` (Realistic, Anime, Chibi, Animal, 3D Game) | Step 2 of 3 with the style picked and the description empty. |
| `create_faces` | `name` (Mio), `description` (required) | The 4 finished face previews, Face 1 selected. |
| `create_step3` | `name` (Mio) | Step 3 of 3 (Relationship). |
| `create_tell_more` | – | "Almost there" (Tell her more) with Friend and the story written by Twomi. |
| `open_story_sheet` | – | The open story sheet (Try again, Save). |
| `open_customize` | – | Customize (INFO, OUTFIT, VOICE) from Account > Edit. Needs `account_username`. Starts on its own. |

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
