## Why

A skill in the vault has a lifecycle that the agent interface does not support end to end.

- An agent that is asked to save a skill calls `create_note`. The note writer refuses the skill's own keys and names no working route, or it saves a `procedure` note that no turn offers. The agent then reports that the skill exists.
- A skill page written through `files.create` gets no stable id, so its edits keep no history and cannot be undone.
- No code reads the invocation keys that Agent Skills clients use (`disable-model-invocation`, `user-invocable`, `when_to_use`). An owner cannot keep a skill for explicit use, hide it from a person's menu, or switch it off without changing its status.
- No tool restores a page to an earlier recorded revision. An agent that breaks a skill has to rewrite the old text by hand.
- In a file-mode vault served by the managed runtime, a skill that an agent has just created, changed or removed is missing from the next recall's listing, and that listing still says `ready`. The agent tells the person that the skill does not exist.
- A skill page whose `status` holds a label that the status registry does not know reads as live. An agent that writes such a label reports the skill switched off while the vault still offers it.
- A skill page's file is always named `SKILL.md` and declares no `type`. A search by the skill type found none, and a search hit titled each skill "SKILL".

## What Changes

- `create_note` with a note type that declares a `skill_folder` saves an Agent Skills page at `<managed root>/<skill_folder>/<name>/SKILL.md`. The core pack ships such a type, `skill`. The summary field becomes the skill's description, the content is kept as written, and the reply says that a skill was created and how to add reference files.
- A note-writer refusal that carries the Agent Skills format's own keys (`name`, `description`) names the two calls that save a skill. The refusal names them only when both keys arrive, because a `description` alone is a common slip for a note's summary.
- `files.create` gives a stable id to every `SKILL.md` page and to every markdown file in a skill's folder. A governed edit of such a page without an id gives it one.
- The invocation keys set one of four modes: default, explicit-only, agent-only and disabled. The recall listing, the method selection, the MCP skills extension and the skill block read the mode. The listing serves `when_to_use` as `when` and counts it in its bound. A write that sets or changes a key to the wrong type is refused and names the fix. A write that leaves a key untouched checks nothing, so a page that already holds a wrong value can still be edited.
- A write that sets or changes a skill page's `status` to a label that the status registry does not know, or to a value that is not text, is refused. The refusal names the registered on and off labels and says to register a label of one's own first. A null status is allowed and leaves the skill live. A page that already holds an unknown label keeps reading as live.
- A read of a switched-off skill returns a switched-off block without its text unless the read passes `for_edit: true`.
- A skill page is titled by its frontmatter `title`, then its `name`, then its first heading, then its file name. A link by the skill's `name` and a read by it find the page. A link by a skill page's first heading no longer resolves when the page sets a `name` that differs from it.
- A `SKILL.md` page that declares no `type` counts as the skill type in search and listing filters.
- A revoke or a quarantine of a skill page carries the skill's settings and says that approval does not switch a skill on or off.
- A file-mode write that creates, changes, moves or removes a `SKILL.md` page folds it into the context catalogue after it commits. A recall whose skill rows may not show a committed skill write serves the skills block in state `behind` with a note that names the read call. Three signals mark it: a process mark between a skill write's commit and its fold, any skill page on the catalogue's pending list, and, in store mode, a request that stopped waiting for derivation while a `SKILL.md` page's derivation is still queued. A cold start also serves `behind`. Lag on other pages does not mark the listing, because a `behind` block is never `unchanged` and would resend the whole listing on every recall.
- `edit_note` gains the `revert` action. It restores a page's body and frontmatter to the version before a revision that `read_page` history lists, through the governed write path, with a preview.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `vault-skills`: skill creation through the note writer, ids for skill pages, invocation modes, refusals of a wrong invocation key or an unregistered status, page revert, titles by name, the skill type in filters, and a skill write that reaches the next recall or a recall that says it may be behind. The change also modifies "Status switches a skill off", for the read gate.

## Impact

- Code: `vault_skills`, `skill_notes` (new), `note_types` and the core pack's note types, `create_file`, `semantic_writes`, `context_catalogue` (two columns), `skills_context`, `skills_extension`, `skill_block`, `context_task`, `edit`, `edit_operations`, `compiled_history`, `commands`, `public_tools`, `public_surface`, `wire_refusal`, `mutation_terminal`, `vault`, `reserved_paths`, `context_views`, `vault_store.read`, `vault_store.derivation`, `lexstore`, `find_types`, `structured_filters`, `procedure_approval_operation`, `recall_summary`, `read_next_action` and the retrieve hook.
- Tool surface: `edit_note` gains `revert` and `revision`. The `create_note` and `manage_memory` descriptions name skills. The tool-surface contract and the schema budget change.
- Stored data, two changes:
  - The parser version moves to 16. The first start after the upgrade derives every page again once. Search and recall answer during that pass in store mode, with a notice. A project-filtered search can return a retryable error until the pass ends. A rollback derives every page again too, and refuses store-mode searches until its pass ends. The pass derives the skill type and the name-based title for every skill page.
  - The context catalogue gains the columns `skill_mode` and `skill_when`. The migration puts every existing skill row on the catalogue's pending list, and an upgrade that also raises the catalogue's schema version rebuilds the catalogue instead. The listing reads `behind` until the skills are covered.
  - No vault-wide id backfill runs; a skill gets its id on its next governed write.

## Limits and costs

- **Propagation is per process.** The process mark covers the window between a skill write's commit and its fold. A file-mode change made outside Evermatter, such as an editor save, that no fold has seen and that is not on the pending list is served `ready` until the freshness reconcile folds it.
- **Explicit-only enforcement.** The client is the hard gate only where the client reads the keys natively. That holds for Claude Code's own local skills. It is not verified for skills that the MCP skills extension serves. A search by `types: ['skill']` also finds explicit-only skills, and only the instruction line on a read guards them.
- **Read gate.** A search excerpt, an exact unit read (`unit_ref`), a graph context read (`inspect_memory` operation `connections.context`) and a skill's reference files still serve a disabled skill's text.
- **First edit.** The first governed edit of a skill page that has no id records no history, so that edit cannot be reverted. Every skill that `files.create` made before this change lacks an id. Deferred, see the design.
- **Upgrade window.** The recall listing reads `behind` until the catalogue covers the skills again. The MCP skills extension has no `behind` state, so it lists no skill until then.
- **Acceptance journey scope.** The journey omits concurrent edits by two live sessions and isolation between accounts and between vaults, which one unit with one owner and one vault cannot play. Both stay open.
- **Adherence.** Skill text does not enforce that an agent follows a loaded skill. The register cases measure adherence and do not gate a release.
