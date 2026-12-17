## Context

Skills are vault pages in the Agent Skills format. The `make-skills-dynamic` change assumed that agents create skills through `files.create` and change them through `edit_note`. It specified neither creation, invocation keys, revert nor deletion. Real-client runs show that agents asked for a skill call `create_note` first, most often with the `procedure` type.

## Goals / Non-Goals

**Goals:**

- The route that agents try first saves a recognised skill, and a mistaken call names that route.
- Every skill page can be reverted after its first recorded edit.
- An owner controls how a skill is offered with the keys that Agent Skills clients already read.
- A recall that starts after a skill write commits lists the write, or says that its listing may be behind.

**Non-Goals:**

- The release acceptance journey and its gate.
- Glob-path activation (`paths`) and per-project skill scope.

## Decisions

### A note type declares that its pages are skills

The core pack's `skill` type declares `skill_folder: Skills`. `note_types.agent_skill` reads that attribute, and the note writer branches on it, never on the type key. The attribute is pack-only. The registry refuses it on a type that also has a note-type role, because a role places a page in a note area. The type's guidance tells a writer how a skill differs from a `procedure`: a skill is offered to every assistant, and a procedure keeps its approval mechanics.

The note writer hands such a call to `skill_notes.create`, which writes through `create_file`. A skill therefore gets the same id, key check and creation review as a `files.create` call. The existing `summary` field carries the description, so the wire contract gains no field. A call without a summary is refused and names the field. Arguments that shape a compiled note (projects, sources, a type's own fields) are refused rather than dropped.

The refusal route is built from the same registry entry: `vault_skills.create_route` finds the type that declares `skill_folder` and spells both calls for the serving surface.

### Ids for skill pages

`vault_skills.tracked_page` decides which files take an id: a recognised `SKILL.md` and markdown in a skill's folder. `create_file` adds frontmatter to a plain reference so that it can carry the id. A governed edit of a tracked page without an id derives one from the path and the prior content hash. That first edit records no history, because history needs an id before the write; revert covers every later edit.

### Invocation modes

`vault_skills.keys_mode` reads the two keys into a mode, and `vault_skills.mode` folds in the status class. The catalogue stores the key mode and `when_to_use` per row, so no serving path re-reads the page.

| Mode | Keys | Recall listing and method selection | Skills extension | Read by path |
|---|---|---|---|---|
| default | none | offered | served | follow text |
| explicit-only | `disable-model-invocation: true` | left out | served with its keys | follow text and an explicit-only line |
| agent-only | `user-invocable: false` | offered | served with its keys | follow text |
| disabled | both keys, or a status class other than `live` | left out | left out | the switched-off block and no text; `for_edit` serves the text |

The extension passes the keys through, so a client that enforces them natively stays the hard gate. Over MCP the server cannot tell the person's request from the model's, so for an explicit-only skill a client without native skills gets an instruction line, not a gate.

A read of a disabled skill leaves out every field that carries its text: the body, the raw file, its units, its embeds and the prior sources of its revisions. Its block says that the skill is switched off and must not be followed, even when the person names it, and names the read option `for_edit`. A read with `for_edit: true` serves the text for showing, editing or reverting the skill, and its block still says that the skill is switched off. An instruction line alone did not hold: a model that held the text could follow a disabled skill when the person named it. The gate sits in the agent's read (`op_read_memory`), so the edit and revert paths, which read the page internally, keep the text. The tool description does not list the option, because only the block of a disabled skill needs it.

### Revert restores the page before a revision

`edit_note` `revert` takes a version from `read_page` history and restores that entry's prior page source, which is the page before that change. `updated` is stamped again. The write goes through the governed edit path, so it records its own history entry, and it can be reverted in turn. A revert that changes nothing is refused. Fold revisions are not revertable.

### A skill write reaches the next recall, or the recall says it may be behind

In a managed runtime a recall serves the context catalogue's stored rows and leaves each fold to a background pass, so a skill written a moment earlier was missing from a listing that said `ready`. The store's derivation already folds the skill pages of each batch (`context_catalogue.fold_paths`). A file-mode write now does the same after it commits: `context_catalogue.fold_written_skills` takes the paths that `vault._batch_atomic_write_locked` replaced or that `reserved_paths.move_generic_path` moved, keeps the `SKILL.md` pages and folds them. Inside a governed command the fold runs once the terminal record is durable and before the reply, through `writer_lease.defer_housekeeping_until_terminal_persisted`; a recall never folds on its own thread. These two primitives carry every file-mode create, edit, move, delete and recovery of a page. The fold reads the vault as it now stands, so a path that a later step rolled back folds to its current state.

A fold that fails never fails the write. The write marks its skill pages in the process before it folds, and a fold that covers them clears the mark: the named fold itself, or a later whole fold that started after the mark. While any mark stands, and while a store-mode request has stopped waiting for the derivation of earlier writes (`vault_store.read.request_held_back`), the skills block is served in state `behind`. It lists the stored rows, carries a `note` that names the read call for a skill's current text, and is never `unchanged`, so a caller holds none of it. A marked vault also schedules the background whole fold, so the mark cannot outlive a fold that never ran. A recall that abstains because the index or the catalogue is still warming carries a `behind` block with no items. The compact reply keeps `note`, because it drops the block's state; the hook renders a `behind` listing with its note.

The mark lives in the serving process. A skill page that another process or an outside editor changes reaches the listing through the background fold, as before, without the flag.

## Risks / Trade-offs

- A model can still read a disabled skill with `for_edit` and follow it. The block says that the option is only for showing, editing or reverting the skill, and the acceptance journey measures it.
- A search hit's excerpt and an exact unit read still serve parts of a disabled skill's text. They serve a fragment that the agent asked for, not the skill as a method.
- The derived id of a page's first governed edit depends on its prior content hash. Two vault copies that diverge before that edit give the page two ids.
