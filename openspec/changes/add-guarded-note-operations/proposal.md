## Why

A service caller keeps its own record of notes it wrote in a vault. It must read a note, then change that note only if nobody changed it since the read. It must also retry a write after a lost reply without making a second note. No service operation does this today.

- `remember`, `edit_memory` and `replace_memory` declare no service feature, so discovery does not advertise them (`cell_identity.py:45-59`). The service operations today serve Sources and passages only (`commands.py:18207-18225, 18374-18387`).
- `replace_memory` takes no predecessor content hash. It reads the predecessor at call time (`replace.py:585`), so a caller cannot bind a supersede to the version it read.
- The typed `supersede_note` fills its own draft fields, so a resent supersede is a new draft. A replay of a landed supersede can refuse with `ALREADY_SUPERSEDED` (`replace.py:604-625`).
- A replayed create refuses with `DRAFT_ALREADY_COMMITTED` (`relation_review.py:4045`). Only `replace_memory` turns that refusal into a result (`replace.py:680-688`).
- The write leaves reply with a path and a ref, and no hash (`note.py:252`; `replace.py:144-148`). A caller must read the note again before its next guarded write.
- A caller cannot learn which upgrade barriers the running release is past. The barrier file reaches only the platform chart (`infra/helm/platform/files/upgrade-barriers-v1.json`).

## What Changes

- **Four service operations behind one feature.** `notes.read`, `notes.create`, `notes.supersede` and `notes.set_status` are door operations of four service commands. Each has a closed list of request and reply fields. Each declares the service feature `guarded_notes`, so discovery lists it.
- **A content hash guard on every change to an existing note.** `notes.supersede` and `notes.set_status` take `expected_hash`. A mismatch refuses with `STALE_EDIT`, the code that a guarded edit already uses. This refusal is also how a caller learns of another writer's write.
- **Preview, then commit.** `notes.create` and `notes.supersede` take `validate_only`. A preview runs every check of the commit, writes nothing and returns the draft identity. The commit takes that draft identity and the relation-review fields.
- **Each write reply carries the next hash.** Commit and replay replies carry the hash of the draft's own output. A replay also carries the note's current hash when it differs.
- **Replays return the first result.** A retry with the same idempotency key returns the first result. A create or supersede resent with its committed draft identity returns the note it made, with `already_committed: true`.
- **One read for the note.** `notes.read` returns the text, `content_hash`, status, supersession links and one page of revision history.
- **Service writes never queue and keep nothing.** A busy cell refuses the write. The caller retries with the same key.
- **Read views.** Each of the four operations declares `read_views` and applies the rules of `owner-memory-read-view`.
- **The upgrade barriers in discovery.** The cell package carries a copy of the barrier file. Discovery lists every barrier at or below the running release.

Not in this change:

- A listing of many notes in one call. A later change owns it.
- A list of other writers' pending writes on a note. The hash guard covers the case.
- A status transition replay after the idempotency key expires. The caller reads the status first.
- Rendering these operations on the HTTP service profile of `add-service-cell-contract`. A later profile version can add them, because versions change only by addition (that change's D3).
- Any change to the typed tools `create_note`, `supersede_note` and `edit_note`, or to their generated schemas.

## Capabilities

### New Capabilities

- `guarded-note-operations`: the four service operations, their fields, guards, previews, replays, check order, read views and bounds.

### Modified Capabilities

- `cell-service-identity`: discovery lists the upgrade barriers at or below the running release.

## Impact

- `guarded_notes.py`, registered in `commands.py`: four service commands. They call `op_get` with `compiled_history.read`, `op_remember`, the typed supersede's predecessor check, `replace.replace` and `op_edit_memory`. They check the declared statuses, compute each reply's hash and answer an exact draft replay with the note that the draft made.
- `command_surface.py` and `writer_lease.py`: a command can admit its target before the dispatcher's key replay (`Command.admit_before_replay`), can reply with exactly its leaf's fields (`Command.leaf_reply`), and can rebuild that reply when only the commit's portable receipt survived (`Command.recover_reply`).
- `relation_review.py`: a resend of a committed draft carries the hash of the bytes that the draft wrote, proved from its receipt.
- `replace.py`: an optional predecessor `expected_hash` on `replace.replace`. `op_replace_memory` and its schema do not change.
- `public_surface.py` and `operation_entries.py`: the `notes` area and its four door operations.
- `cell_identity.py`: the feature limits and the `upgrade_barrier` field. A package copy of the barrier file, which the barrier test keeps equal to the source.
- `CONTRIBUTING.md`: the barrier section names the package copy.
- Tests: one scenario test per requirement through the MCP door, and a sample for each operation in the read-view differential run.
- No stored data changes. Typed tools, their schemas and agent listings do not change.
