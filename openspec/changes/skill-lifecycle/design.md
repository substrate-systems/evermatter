## Context

Skills are vault pages in the Agent Skills format. The `make-skills-dynamic` change assumed that agents create skills through `files.create` and change them through `edit_note`. It specified neither creation, invocation keys, revert nor deletion. Real-client runs show that agents asked for a skill call `create_note` first, most often with the `procedure` type.

## Goals / Non-Goals

**Goals:**

- The route that agents try first saves a recognised skill, and a mistaken call names that route.
- Every skill page can be reverted after its first recorded edit.
- An owner controls how a skill is offered with the keys that Agent Skills clients already read.
- A recall that starts after a skill write that Evermatter committed in this process lists the write, or says that its listing may be behind, when the caller may see the page and its folder is not `excluded`. A change made outside Evermatter is listed once a fold sees it.
- A write cannot leave a skill that reads as on while the agent reports it off.

**Non-Goals:**

- The release acceptance journey and its gate.
- Glob-path activation (`paths`) and per-project skill scope.
- A guarantee that an agent follows a skill that it has loaded. Skill text cannot enforce adherence. The register cases measure it and do not gate a release.

## Decisions

### A note type declares that its pages are skills

The core pack's `skill` type declares `skill_folder: Skills`. `note_types.agent_skill` reads that attribute, and the note writer branches on it, never on the type key. The registry accepts the attribute on any entry, so a vault overlay can declare it too, and the registry refuses it on a type that also has a note-type role, because a role places a page in a note area. Two readers see only the shipped types: `vault_skills.create_route`, which builds the refusal's route, and `vault_skills.implied_type`, which gives a typeless `SKILL.md` page its type. A skill type that only an overlay declares therefore saves through `create_note`, but the refusal route and the typeless-page type name the shipped `skill` type. The type's guidance tells a writer how a skill differs from a `procedure`: a skill is offered to every assistant, and a procedure keeps its approval mechanics.

The note writer hands such a call to `skill_notes.create`, which writes through `create_file`. A skill therefore gets the same id, key check and creation review as a `files.create` call. The existing `summary` field carries the description, so the wire contract gains no field. A call without a summary is refused and names the field. Arguments that shape a compiled note (projects, sources, a type's own fields) are refused rather than dropped.

The refusal route is built from the same registry entry: `vault_skills.create_route` finds the type that declares `skill_folder` and spells both calls for the serving surface.

### Ids for skill pages

`vault_skills.tracked_page` decides which files take an id: a recognised `SKILL.md` and markdown in a skill's folder. `create_file` adds frontmatter to a plain reference so that it can carry the id. A governed edit of a tracked page without an id derives one from the path and the prior content hash. That first edit records no history, because history needs an id before the write; revert covers every later edit.

This is a known limit. The first governed edit of a skill page that has no id cannot be reverted, and every skill that `files.create` made before this change lacks an id. The write derives the id deterministically before it commits (`semantic_writes._skill_page_source`), so a later change could key that first history entry. This change defers it.

### Invocation modes

`vault_skills.keys_mode` reads the two keys into a mode, and `vault_skills.mode` folds in the status class. The catalogue stores the key mode and `when_to_use` per row, so no serving path re-reads the page.

| Mode | Keys | Recall listing and method selection | Skills extension | Read by path |
|---|---|---|---|---|
| default | none | offered | served | follow text |
| explicit-only | `disable-model-invocation: true` | left out | served with its keys | follow text and an explicit-only line |
| agent-only | `user-invocable: false` | offered | served with its keys | follow text |
| disabled | both keys, or a status class other than `live` | left out | left out | the switched-off block and no text; `for_edit` serves the text |

The extension passes the keys through, so a client that enforces them natively can be the hard gate. That is verified only for Claude Code's own local skills. It is unverified for skills that the MCP skills extension serves, and this change does not claim that the extension path is enforced. Over MCP the server cannot tell the person's request from the model's, so for an explicit-only skill a client without native skills gets an instruction line, not a gate. A search by `types: ['skill']` also finds explicit-only skills, and only that instruction line on the read guards them.

A read of a disabled skill leaves out every field that carries its text: the body, the raw file, its units, its embeds and the prior sources of its revisions. Its block says that the skill is switched off and must not be followed, even when the person names it, and names the read option `for_edit`. A read with `for_edit: true` serves the text for showing, editing or reverting the skill, and its block still says that the skill is switched off. An instruction line alone did not hold: a model that held the text could follow a disabled skill when the person named it. The gate sits in the agent's read (`op_read_memory`), so the edit and revert paths, which read the page internally, keep the text. The tool description does not list the option, because only the block of a disabled skill needs it.

The gate covers the agent's read of the page. Four paths still serve a disabled skill's text: a search hit's excerpt, an exact unit read (`unit_ref`), a graph context read (`inspect_memory` operation `connections.context`) and a skill's reference files. Each serves a fragment or a separate page that the agent asked for, not the skill as a method.

### A write cannot leave a skill that reads as on while the agent reports it off

Two refusals protect the switch. Each checks only what the write sets or changes, so a page that already holds a bad value stays editable and keeps reading as it did.

- `vault_skills.policy_refusal` (code `INVALID_SKILL_KEYS`) refuses a write that sets or changes `disable-model-invocation`, `user-invocable` or `when_to_use` to the wrong type. It does not check a key that the write leaves untouched.
- `vault_skills.status_refusal` (code `INVALID_SKILL_STATUS`) refuses a write that sets or changes a skill page's `status` to a label that the status registry does not know, or to a value that is not text, such as a list, a number or a boolean. A null status is allowed and leaves the skill live. An unknown label classifies as live, so an agent that wrote one reported the skill off while the vault still offered it. The refusal names the registered on and off labels and says to register a label of one's own first. A write that cannot classify the label, because the registry or an overlay is unreadable to the caller, is left to the readers' own rule.

The cost of the status refusal falls on an owner who uses a status label of their own: that owner registers the label before writing it on a skill. A page that already holds an unknown label keeps reading as live, as the canonical "Unclassified skills stay live" requirement says.

### A skill page is titled and typed by what it is

Every skill page is a file named `SKILL.md` that declares no `type`. `vault.resolve_display_title` orders a frontmatter `title`, then the skill's `name`, then the first heading, then the file stem, so a search no longer lists each skill as "SKILL" and a link or read by the skill's `name` finds the page. A link by a skill page's first heading no longer resolves when that heading differs from the `name`. `vault_skills.implied_type` gives a `SKILL.md` page that declares no `type` the shipped skill type, so a search or listing filter on that type finds it. Both derive from the page at index time, so the parser version moves to 16 and every page derives again once (see Migration).

### Approval leaves a skill's mode alone

Approval is the procedure mechanism, and a skill page has none. A revoke or a quarantine of a skill page therefore carries the skill's settings and says that approval does not switch a skill on or off and points to the `skill.mode_change` field, which names the keys and status labels that do (`procedure_approval_operation._with_skill_settings`). The refusal of an approve on a skill page names the invocation keys and the status labels beside the pack route.

### Revert restores the page before a revision

`edit_note` `revert` takes a version from `read_page` history and restores that entry's prior page source, which is the page before that change. The write goes through the governed edit path, so it records its own history entry, and it can be reverted in turn. The revert stamps `updated` again, so it refuses only when the restored page, with `updated` set to today, equals the current page. A revert to the same content on a later day still writes. Fold revisions are not revertable.

### A skill write reaches the next recall, or the recall says it may be behind

In a managed runtime a recall that holds a map serves the context catalogue's stored rows and leaves the fold to a background pass, so a skill written a moment earlier was missing from a listing that said `ready`. The store's derivation already folds the skill pages of each batch (`context_catalogue.fold_paths`). A file-mode write now does the same after it commits: `context_catalogue.fold_written_skills` takes the paths that `vault._batch_atomic_write_locked` replaced or that `reserved_paths.move_generic_path` moved, keeps the `SKILL.md` pages and folds them. Inside a governed command the fold runs once the terminal record is durable and before the reply, through `writer_lease.defer_housekeeping_until_terminal_persisted`; the write's own fold never waits for, or relies on, a recall. This change does not alter when a recall itself folds. These two primitives carry every file-mode create, edit, move, delete and recovery of a page. The fold reads the vault as it now stands, so a path that a later step rolled back folds to its current state.

A fold that fails never fails the write. The recall serves the skills block in state `behind` on any of three signals. Each counts only a page that the caller may see, outside the `excluded` folders (`skills_context.waits_on_skill`):

1. The process mark. A write marks its skill pages in the process before it folds, and a fold that covers them clears the mark: the named fold itself, or a later whole fold that started after the mark (`context_catalogue.skill_rows_unconfirmed`). It covers the window between a skill write's commit and its fold.
2. The pending list. Such a skill page on the context catalogue's pending list marks the listing: an upgrade's migration, a deferred fold, or a page that changed during a fold (`skills_context.compile_listing`). The listing leaves such a page out until a fold covers it.
3. A store-mode request that stopped waiting for derivation while the derivation queue still holds a `SKILL.md` page at or below the request's revision, pending or failed (`vault_store.read.request_held_back_files`, `derivation.held_back_files`).

Lag on other pages marks nothing. A `behind` block is never `unchanged`, so marking on every lagging page would resend the whole listing on every recall. A `behind` block lists the stored rows, carries a `note` that names the read call for a skill's current text, and is never `unchanged`, so a caller holds none of it. A marked vault also schedules the background whole fold, so the mark cannot outlive a fold that never ran. A recall that abstains because the index or the catalogue is still warming carries a `behind` block with no items. The compact reply keeps `note`, because it drops the block's state; the hook renders a `behind` listing with its note.

The guarantee has a scope. The process mark is per process. A file-mode change made outside Evermatter, such as an editor save, that no fold has seen and that is not on the pending list is served `ready` until the freshness reconcile folds it. A skill page that another process changes reaches the listing through the background fold, as before, without the flag.

### Migration and stored data

- **Page rows.** `semantic_index.PARSER_VERSION` moves to 16. The first start after the upgrade derives every page again from canonical pages once. Search and recall answer during that pass in store mode, with the parser-pass notice; a skill that the pass has not reached keeps its old title and type until then. A search that filters by project is the exception: from a build older than the last change to the admission rows, it returns a retryable error until the pass ends. A rollback derives every page again too, and refuses store-mode searches until its pass ends, because an older build never reads a newer parser's rows. The lexical `SCHEMA_VERSION` stays at 23. An upgrade that finds both versions behind refuses every search until its pass ends, and a release can carry other parser changes.
- **Context catalogue.** The catalogue gains the columns `skill_mode` and `skill_when`. Its migration puts every existing skill row on the pending list, and an upgrade that also raises the catalogue's schema version rebuilds the catalogue instead. Until the next fold or that rebuild covers the skills, the listing reads `behind` and the MCP skills extension, which reads the same rows through `skills_context.live_skills` (`skills_extension.py`) and has no `behind` state, lists no skill. This is a known limit.
- **Store-mode retry window.** A store-mode `SKILL.md` derivation that failed and waits for its retry marks the listing `behind` only for a request that stopped waiting for other derivation work. A request that waited for nothing reads `ready` without that skill until the retry folds it. This is a known limit.
- **Archive order.** This change and `skills-work-like-native-skills` MODIFY the requirement "The catalogue is session context with vault-owned bounds" with identical wording, so the canonical spec holds the five-value state list, including `behind`, whichever change archives first.
- **Ids.** No vault-wide id backfill runs. A skill gets its id on its next governed write.

## Scale

A file-mode write folds its skill pages before the save's reply. A save's reply therefore waits for that fold. The listing scans the pending list's paths on each recall, and the list is empty once folds have caught up. The derivation-queue scan of the store-mode signal runs only after a request has stopped waiting. Unverified: the fold at the 20,000-page load target, and with a cold activation-index anchor cache. The fold reads every anchor when the index token has changed (`context_catalogue.py`, the fold's setup; `working_set_index.WorkingSetIndex.anchors`), so its cost at that scale is not known. Not measured: the one-time lexical store rebuild on upgrade.

## Risks / Trade-offs

- A model can still read a disabled skill with `for_edit` and follow it. The block says that the option is only for showing, editing or reverting the skill, and the acceptance journey measures it.
- The four read paths named above still serve a disabled skill's text. They serve a fragment or a page that the agent asked for, not the skill as a method.
- Instruction text does not enforce that an agent follows a loaded skill. The register cases measure adherence and gate nothing.
- The derived id of a page's first governed edit depends on its prior content hash. Two vault copies that diverge before that edit give the page two ids.
