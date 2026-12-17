## Why

A skill in the vault has a lifecycle that the agent interface does not support end to end.

- An agent that is asked to save a skill calls `create_note`. The note writer refuses the skill's own keys and names no working route, or it saves a `procedure` note that no turn offers. The agent then reports that the skill exists.
- A skill page written through `files.create` gets no stable id, so its edits keep no history and cannot be undone.
- No code reads the invocation keys that Agent Skills clients use (`disable-model-invocation`, `user-invocable`, `when_to_use`). An owner cannot keep a skill for explicit use, hide it from a person's menu, or switch it off without changing its status.
- No tool restores a page to an earlier recorded revision. An agent that breaks a skill has to rewrite the old text by hand.
- In a file-mode vault served by the managed runtime, a skill that an agent has just created, changed or removed is missing from the next recall's listing, and that listing still says `ready`. The agent tells the person that the skill does not exist.

## What Changes

- `create_note` with a note type that declares a `skill_folder` saves an Agent Skills page at `<managed root>/<skill_folder>/<name>/SKILL.md`. The core pack ships such a type, `skill`. The summary field becomes the skill's description, the content is kept as written, and the reply says that a skill was created and how to add reference files.
- A note-writer refusal that carries the Agent Skills format's own keys (`name`, `description`) names the two calls that save a skill.
- `files.create` gives a stable id to every `SKILL.md` page and to every markdown file in a skill's folder. A governed edit of such a page without an id gives it one.
- The invocation keys set one of four modes: default, explicit-only, agent-only and disabled. The recall listing, the method selection, the MCP skills extension and the skill block read the mode. The listing serves `when_to_use` as `when` and counts it in its bound. A write refuses a key of the wrong type and names the fix.
- A file-mode write that creates, changes, moves or removes a `SKILL.md` page folds it into the context catalogue after it commits. A recall whose skill rows may not show a committed skill write (a fold that failed or waits, a store-mode request that stopped waiting for derivation, or a cold start) serves the skills block in state `behind` with a note that names the read call.
- `edit_note` gains the `revert` action. It restores a page's body and frontmatter to the version before a revision that `read_page` history lists, through the governed write path, with a preview.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `vault-skills`: skill creation through the note writer, ids for skill pages, invocation modes, page revert, and a skill write that reaches the next recall or a recall that says it may be behind.

## Impact

- Code: `vault_skills`, `skill_notes` (new), `note_types` and the core pack's note types, `create_file`, `semantic_writes`, `context_catalogue` (two columns), `skills_context`, `skills_extension`, `skill_block`, `context_task`, `edit`, `edit_operations`, `compiled_history`, `commands`, `public_tools`, `public_surface`, `wire_refusal`, `mutation_terminal`, `vault`, `reserved_paths`, `context_views`, `vault_store.read`, `recall_summary`, `read_next_action` and the retrieve hook.
- Tool surface: `edit_note` gains `revert` and `revision`. The `create_note` and `manage_memory` descriptions name skills. The tool-surface contract and the schema budget change.
- Stored data: the context catalogue gains `skill_mode` and `skill_when`. Existing skill rows are re-read on the next refresh. No vault-wide id backfill runs; a skill gets its id on its next governed write.
