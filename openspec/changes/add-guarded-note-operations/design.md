# Design

## Context

See proposal.md for the need. Paths are relative to `src/evermatter/` unless they start with `tests/`, `infra/` or `openspec/`. Line numbers are at `26e1ce0b3e`.

The pieces exist as agent-facing leaves:

- `read_memory_stored` returns a page's text and `content_hash`, and one page of revision history (`commands.py:9236`, history at `:9396-9401, 9426-9430`). `compiled_history.read` pages its history with a continuation and reports `retained`, `incomplete` or `unavailable` (`compiled_history.py:590-609`).
- `op_remember` and `op_replace_memory` take `validate_only`, a draft identity and three relation-review fields (`commands.py:9674, 9705-9710, 10065`). A governed note with no qualifying relation commits only with a reviewed-none decision (`relation_review.py:265-272, 3694`; `semantic_contract.py:7848`).
- `op_edit_memory` takes a `patch_frontmatter` operation with `expected_hash` and the same review fields (`edit_operations.py:31-40, 102-106`). A restore can need a review (`semantic_contract.py:7782-7787`; `set_frontmatter_field.py:260-273`). A hash mismatch refuses with `STALE_EDIT` (`edit.py:740-751`), and the status map answers 409 (`cli_ops.py:253, 624-632`).
- The leaves reply with path and ref, and no hash (`note.py:252`; `replace.py:144-148`). A note that needs a vocabulary decision returns a `VocabularyPreparation`; it does not refuse (`note.py:2103-2105`; `replace.py:688-689`).
- Only a create checks the note type's declared statuses (`note.py:1134-1137`).
- An explicit idempotency key replays the first result for 24 hours (`writer_lease.py:177, 6224-6252`). A key reused for other arguments refuses with `IDEMPOTENCY_KEY_REUSED`.
- A service command has the `service` surface. It stays callable through its door and no agent listing names it (`command_surface.py:361-364, 487-493`). Its `mcp_meta` declares its features, and discovery reads them (`cell_identity.py:45-59`). Discovery registers only in Cloud composition (`server.py:1441-1443`).
- Door operations are named `<area>.<action>` (`public_surface.py:1-11, 62-77`). The Source operations are the model: `sources.inventory`, `sources.reserve_capture`, `sources.erase` (`operation_entries.py:920-929`).

The change `owner-memory-read-view` declares the read view on these four operations (its design D1, D5, D6 and D10). This change makes the declaration and applies those rules.

## Goals / Non-Goals

**Goals:**

- A service caller reads a note and changes it only if the note still holds the version it read.
- A retry after a lost reply never makes a second note and never reports a conflict for the caller's own landed write.
- Each write reply gives the caller the hash for its next write.
- A caller learns which upgrade barriers the running release is past.

**Non-Goals:**

- A listing of many notes in one call.
- A list of other writers' pending writes. D8 states how a caller learns of them.
- A status transition replay after the idempotency key expires.
- Rendering on the HTTP service profile of `add-service-cell-contract`.
- A change to typed tools, their generated schemas, agent listings or the kept-save rules of `keep-every-write-attempt`.

## Decisions

### D1. Four service commands with closed fields

Each operation is one service command with the `service` surface and no aliases, as `reserve_source_capture` is. Its leaf checks its own arguments, then calls the existing code. No operation adds a second write path.

| Operation | Door | Command | Code it calls |
|---|---|---|---|
| `notes.read` | `inspect_memory` | `read_guarded_note` | `op_get`, then `compiled_history.read` |
| `notes.create` | `manage_memory` | `create_guarded_note` | `op_remember` |
| `notes.supersede` | `manage_memory` | `supersede_guarded_note` | `_replacement_predecessor_hash`, then `replace.replace` |
| `notes.set_status` | `manage_memory` | `set_guarded_note_status` | `op_edit_memory`, `patch_frontmatter` on `status` |

`notes.supersede` first runs the typed supersede's predecessor check, `_replacement_predecessor_hash` (`commands.py:5596-5612`). It admits the predecessor as a write target and withholds a page that the caller may not see, before any read. `replace.replace` alone returns a store-mode page before its own write-target admission (`replace.py:353-357`).

`notes.read` calls `op_get` for the page and `compiled_history.read` for one history page, not `read_memory_stored`. The egress coverage check reads the `op_*` calls in a command's source, so the command declares the route `get`, as `read_memory` does. It is a direct read by path, so a restricted caller's refusal takes the restricted direct-read refusal floor of `read_memory` (`get-payload-shape`). A page that the release gate serves below the whole page carries no hash to bind a write to, so the read refuses it as a missing page.

The area `notes` matches the typed tools `create_note` and `supersede_note`. This section is the one place that names the operations and their fields; the spec and tasks use these names.

Three field groups recur:

- Note fields: `title`, `slug`, `note_type`, `text`, `project`, `projects`, `sources`, `tags`, `status`, `severity`, `pattern_type`, `domain`, `started`, `duration`, `hypothesis`, `n`, `concluded`, `outcome`, `medium`, `recorded`, `published`, `host`, `editor`, `bridge_of`, `bridge_scope`, `bridge_review`, `project_category`. `text` is the note's body; the command passes it to the leaf's `content`.
- Draft fields: `draft_id`, `draft_hash`, `draft_token`.
- Review fields: `relation_disposition`, `relation_review_hash`, `relation_review_reason`.

| Operation | Request fields | Reply fields |
|---|---|---|
| `notes.read` | `path`; `history_limit` (1 to 50, default 10); `history_continuation` | `path`, `ref`, `frontmatter`, `text`, `content_hash`, `status`, `status_class`, `supersedes`, `superseded_by`, `revision_history` |
| `notes.create` | note fields; `summary`, `topics`, `sensitivity`; `validate_only`; draft fields; review fields | Preview: draft fields, `path`, `relation_disposition`, `reviewed_none_required`, `relation_review_hash`, `relation_candidates`, `candidates_truncated`. Commit: `path`, `ref`, `content_hash`, `already_committed`, `warnings`; a replay adds `current_content_hash` |
| `notes.supersede` | `path` (the predecessor); `expected_hash`; `reason`; note fields; `validate_only`; draft fields; review fields | Preview: as for `notes.create`. Commit: `path`, `ref`, `content_hash` of the successor; `old_path`, `old_ref` of the predecessor; `already_committed`, `warnings`; a replay adds `current_content_hash` |
| `notes.set_status` | `path`; `expected_hash`; `status`; `why`; review fields | `path`, `ref`, `content_hash`, `status`, `warnings` |

A request field outside its list refuses with the command's existing invalid-argument refusal. In `notes.read`, `supersedes` and `superseded_by` give each linked note's path and ref; a link that does not resolve keeps its path with a null ref. `revision_history` is absent when the note has no stable ref. The egress filter returns a history only under a ref that binds to the page's current bytes, as for `read_memory`.

Each write reply is exactly its fields in the table, on MCP, REST and CLI. The three write commands declare `Command.leaf_reply`: the reply is the leaf's own fields, and the command publishes no `response_detail`. The writer keeps its derived-graph and advice state in the stored terminal and does not add it to the reply.

Rejected: declaring the feature on `remember`, `edit_memory` and `replace_memory`. Their arguments change for agents, so the service contract would change with them. The read-view change also refuses a view on the typed note writes.

### D2. One feature, `guarded_notes`

All four commands declare the service feature `guarded_notes` in `mcp_meta`. Discovery lists it from the declarations, with no second list (`cell_identity.py:45-49`). Each also declares `read_views` (D10). A caller that needs the operations checks for `guarded_notes`.

Rejected: one feature per operation. A caller needs all four together, and a cell never serves a subset.

### D3. One stale-hash refusal: `STALE_EDIT`

`notes.supersede` and `notes.set_status` require `expected_hash`. Its value is the `content_hash` that a read or an earlier write reply returned: the SHA-256 of the stored file. The comparison uses `page_ids.guard_matches`, as the guarded edit does (`edit.py:740-742`). A mismatch refuses with `STALE_EDIT` and writes nothing.

`notes.set_status` passes `expected_hash` to the edit leaf, which already refuses with this code. `replace.replace` gains an optional `expected_hash` (`replace.py:495`). `op_replace_memory` does not take it, so its generated schema stays the same (`command_surface.py:950-958`). When the hash is set, it replaces the hash read at call time (`replace.py:585`) as the predecessor guard. A mismatch, at the check or at the batch write, refuses with `STALE_EDIT`. Without it, `replace_memory` keeps `STALE_SUPERSEDE` (`replace.py:298-308`).

`notes.create` takes no hash, because it has no predecessor.

Rejected: a new code such as `STALE_CONTENT_HASH`. It would give one condition a third name beside `STALE_EDIT` and `STALE_SUPERSEDE`. Rejected: `STALE_SUPERSEDE` for both writes. A status transition is an edit, and its leaf already answers `STALE_EDIT`.

### D4. Preview, then commit the previewed draft

`notes.create` and `notes.supersede` take `validate_only`. A preview runs every check of the commit: fields, note type and status, relation review, vocabulary, both read-view write checks and, for a supersede, the hash guard. It writes nothing to the vault or the idempotency store. Its reply carries the draft fields and the review state of D1.

A commit requires the draft fields of its preview. A commit without all three refuses with `INVALID_DRAFT_TOKEN` before the leaf runs. The leaves already bind a draft token to its destination and predecessor (`relation_review.py:3995-4015`). A required identity gives every commit an exact replay (D5).

A governed note with no qualifying relation needs a reviewed-none decision. The caller sends the review fields with the commit, as the preview's `reviewed_none_required` and `relation_review_hash` say. The leaf's rule decides (`relation_review.py:265-272`). The semantic contract refuses a missing or stale decision as `SEMANTIC_CONTRACT_BLOCKED`. When those are its only findings, the service command answers `INVALID_RELATION_REVIEW`, which tells the caller to send the review fields.

Neither operation takes `vocabulary_decision` or `suggestions`. A service caller does not change the owner's vocabulary. When the leaf returns a `VocabularyPreparation`, the service command refuses with `VOCABULARY_DECISION_REQUIRED`. The refusal carries the preparation in its `diagnostics`, so the owner can decide through an agent and the caller can retry. The agent refusal reply keeps a producer's own `diagnostics`.

Rejected: an optional draft identity. A commit without one has no replay after the key expires, so a lost reply can make a second note.

### D5. Replay by key, then by draft identity

Two replays apply:

1. A call with the same idempotency key and the same arguments within 24 hours returns the first result. This is the existing replay (`writer_lease.py:6224-6252`).
2. A `notes.create` or `notes.supersede` sent with a committed draft identity returns the note that the draft made. The reply carries `already_committed: true` and the D1 commit fields. This holds with no key, another key or an expired key.

`notes.create` catches `DRAFT_ALREADY_COMMITTED` and returns the note, as `replace.py:680-688` does for a supersede. The existing exact-backlink check stays the supersede's test (`replace.py:604-625`). `already_committed` is the field name that `replace_memory` already returns.

`notes.set_status` replays by key only. After the key expires, a resend with the old hash refuses with `STALE_EDIT`. The caller reads the status, which shows whether its write landed.

Rejected: a replay record per status transition. The cell cannot prove that a matching status came from this caller, and the read answers the question.

### D6. A status transition sets a declared status

The service command checks the target status before it calls the edit leaf. The status must be one of the statuses that the note's type declares, as a create checks (`note.py:1134-1137`). Otherwise it refuses with `INVALID_NOTE` and names `status`. The edit leaf does not change, so `edit_note` keeps its behaviour.

It refuses a status whose lifecycle class is `superseded` (`lifecycle_statuses.py:18`) with `INVALID_NOTE`. Supersession needs links on both notes, which only `notes.supersede` writes. A note that is already superseded refuses with `ALREADY_SUPERSEDED` (`edit.py:706-719`).

A restore moves a retired or draft note back to a live status. It can need a relation review, as a create can. The caller sends the review fields with the transition, and the leaf's rule decides (`set_frontmatter_field.py:260-273`). A transition has no preview, so it sends `relation_disposition` and `relation_review_reason` without `relation_review_hash`. The leaf accepts that pair in one call (`semantic_writes.py:2496-2511`).

### D7. Check order

A write runs its checks in this order:

1. Fields and the text bound (D12).
2. Target admission: for `notes.supersede`, the predecessor check of D1; under a view, view admission (D10). Under a view, an outside target answers as a missing one: `NOT_FOUND` for `notes.set_status`, and `OLD_NOT_FOUND` for `notes.supersede`. A `notes.create` or `notes.supersede` resend whose committed note lies outside the view refuses with `WRITE_REFUSED`.
3. Replay: the idempotency key, then the draft identity (D5).
4. The stale-hash check (D3).
5. For `notes.set_status`, the equal-status no-op: a status equal to the current one writes nothing and returns the current `content_hash`.
6. The leaf's own checks and the write.

Target admission comes before replay, so a replay never returns a result about a note that the caller may not write or see. A key replay runs in the dispatcher, before the leaf (`writer_lease.py:6224-6252`). A command can therefore declare `Command.admit_before_replay`, a hook that the dispatcher runs before its key replay. The hook admits the call's target and refuses by raising; it writes nothing. The three write commands declare it:

- `notes.supersede` runs its predecessor check, and `notes.set_status` runs the edit's target admission.
- Under a view, `notes.create` and `notes.supersede` also admit the note that the draft token names, by the rules of `owner-memory-read-view` D6. The token is unsigned, so the hook treats the call as a resend only when the draft's receipt proves the commit (`relation_review.receipt_proves_commit`). It then decides the committed note's view membership from its path and bytes (`connector_boundary.require_in_view`), and runs the caller's own write admission without the view. A note that fails either check refuses with `WRITE_REFUSED`. Without that proof, the token's destination must carry its draft's view name tag, or the call refuses with `INVALID_DRAFT_TOKEN`; the leaf's view check then decides the proposed page.

The dispatcher's own key replay then runs unchanged.

### D8. Each write reply carries the hash for the next write

A commit reply and a draft replay reply of `notes.create` or `notes.supersede` carry `content_hash`: the hash of the draft's own output. A commit of one draft always writes the same bytes (`semantic_writes.py:819-823`), so the hash equals that of the file that the commit wrote. The receipt schema is closed, so the commit records no hash in the receipt.

A resend of a committed draft proves the hash from the receipt instead. The relation review refuses the resend with `DRAFT_ALREADY_COMMITTED` or `DRAFT_ID_IN_USE`. When the draft's receipt carries this draft's token hash, operation, destination, predecessor and content fingerprint, the review adds the hash of the draft source to that refusal. The fingerprint covers the whole draft source, so that hash is the hash of the bytes the commit wrote, whatever the page holds now. `relation_review.committed_output` reads it through the writer's cause chain, and the service command returns it. A refusal that no receipt proves carries no hash, and the resend refuses as before.

The writer can lose a commit's reply after the commit, and then keep only the commit's portable receipt, which holds no leaf content. A resend under the same key then rebuilds the reply through `Command.recover_reply`, which writes nothing. The draft replay of D5 cannot serve that resend: it runs in the leaf, and the dispatcher's key replay answers a same-key resend before the leaf runs. Without `recover_reply`, that resend would answer `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN`, although the refusal's own recovery step is a resend with the same key:

- `notes.create` and `notes.supersede` preview the committed draft with its token. The relation review proves the hash as for a resend, so the reply is a resend's reply. Both rebuild it from `DRAFT_ALREADY_COMMITTED`, and from `DRAFT_ID_IN_USE` when another writer edited the note after the commit.
- `notes.set_status` takes the hash from the one history entry that the semantic writer kept for the edit from `expected_hash`. It reads only the newest history page of D12. It rebuilds nothing when that page is truncated, or when the page holds no entry or more than one from `expected_hash`. What this prevents: a note can return to an earlier hash, so an entry past the page can also start from `expected_hash`, and the rebuilt reply would name another edit's hash. What it costs: on a note with more than 50 retained revisions, or whose read meets the history scan bound, a lost status reply always answers `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN`.

`MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN` says that the save is stored and only its reply was lost. It has two meanings:

1. On the first call, the commit landed and the writer then failed to store the reply. The caller resends once with the same key and arguments, and the resend rebuilds the reply.
2. On a resend, the vault no longer proves the reply. The caller reads the note with `notes.read` and does not resend again.

A replay also carries `current_content_hash` when the note's current hash differs. A caller that binds its next write to `content_hash` meets another writer's edit as `STALE_EDIT`, and never adopts that edit as its own.

A supersede reply carries the successor's hash only. A superseded note refuses every later write with `ALREADY_SUPERSEDED`, so a caller never needs the predecessor's hash. `notes.set_status` returns the hash of the bytes that its edit wrote, as the edit reports it, not a read after the edit. A later writer's change is therefore never reported as this edit's. Its key replay returns the first reply.

A caller binds its next write to the hash in the reply, not to a read-back. Under `owner_memory` in store mode, a just-written note is absent from searches under the view until its derivation runs (`owner-memory-read-view` design D4). The four note operations name one note and admit it from its path and bytes, not from its derived rows. During that window, they therefore answer for an in-scope note at once, and a `notes.create` or `notes.supersede` resend replays it. A refusal in the window means what it means outside it, so the caller acts on the code and does not wait for the derivation:

- `NOT_FOUND` from `notes.read` or `notes.set_status`, and `OLD_NOT_FOUND` from `notes.supersede`: the note is gone, or lies outside the view. The caller drops its record of the note.
- `WRITE_REFUSED` from a `notes.create` or `notes.supersede` resend: the committed note lies outside the view. The caller drops its record of the note.

A service caller learns of a concurrent write through the stale-hash refusal. Another writer's queued or kept write that lands later changes the hash, so the caller's next write refuses with `STALE_EDIT`. A target key for every queued agent write is the concern of `keep-every-write-attempt` (its requirement "Covered operations declare custody, effect and targets as data").

Rejected: a list of pending writes in the read. An agent edit can be keyed by title, not by path (`write_intake_target.py:55-64`; `public_tools.py:566, 642`). Such a list could report a complete state while it misses a row, and the hash guard already covers the case.

### D9. Service writes never queue and keep no input

The three write commands are not busy-intake commands (`commands.py:17373-17376`) and declare no custody (`operation_entries.py:1105-1117`). A busy cell refuses with `MUTATION_BUSY` or `MUTATION_WARMING`, the busy refusals of the intake (`write_intake.py:93-95`). The caller retries with the same idempotency key. An unknown outcome answers `MUTATION_OUTCOME_UNKNOWN`, and the caller reads the note.

Rejected: the custody of the leaf commands. A kept service write has two owners: the caller's retry and the owner's redeem. The caller already holds its input until it confirms the write.

### D10. Each operation declares the read view

Each command declares `read_views` beside `guarded_notes`. Each one adds its sample to the read-view differential run (`owner-memory-read-view` D10). The rules are that change's:

- `notes.read` refuses an outside note as a missing note. Its history page passes `compiled_history._admitted_entry` (that change's D5).
- Each write passes both checks of that change's D6. The caller could make the write without the view, and the resulting note lies in the view scope. A preview runs the same two checks.

### D11. Discovery reports the upgrade barriers the release is past

The cell package carries a byte copy of `infra/contracts/upgrade-barriers-v1.json` at `src/evermatter/_contracts/upgrade-barriers-v1.json`. `tests/test_upgrade_barriers.py` keeps it equal to the source, as the chart test keeps the chart copy (`infra/cellctl/tests/test_platform_chart_headers.py:2663-2664`).

At composition, discovery reads the copy once and compares each entry with `software.version`. It reports one field:

```json
"upgrade_barrier": {"state": "observed",
                    "entries": [{"id": "example-1.4.0", "version": "1.4.0", "scope": "cell", "kind": "one-way"}]}
```

- `entries` holds every entry at or below the running release, in the file's order, each with its id, version, scope and kind. The caller chooses which scopes matter to it.
- `observed` with no entries means that no entry lies at or below the running release.
- `unknown` with null `entries` means that the copy is missing or invalid, or the running version does not parse.

Versions compare as numeric `MAJOR.MINOR.PATCH`, the pattern that the barrier schema fixes. `cellctl` has the same parse (`infra/cellctl/src/cellctl/barriers.py:20-38`), but the cell does not install `cellctl`.

The report covers the entries that the running release's own file lists. An entry added later for an older version does not appear on a cell that runs that older release.

Rejected: mounting the file into the cell. A mount can come from another release than the image.

### D12. Each operation has a fixed bound

| Operation | Work per call |
|---|---|
| `notes.read` | Two bounded reads of the page: `op_get`, then the history reader's own read. One history page of at most 50 entries, from a scan of at most 102 entries. |
| `notes.create` | One note through one semantic creation batch. The note's text is at most 262,144 bytes. |
| `notes.supersede` | One new note and one predecessor update in one batch. The same text bound. |
| `notes.set_status` | One frontmatter edit of one page. |
| Discovery | One read of the barrier copy at composition. No read per request. |

A text over the bound refuses with `CONTENT_TOO_LARGE`. Discovery publishes the bounds as the limits `guarded_note_text_bytes` and `guarded_note_history_page`.

Rejected: no text bound. A service caller retries in a loop, and nothing else bounds the cost of one create.

## Risks / Trade-offs

- [A caller that skips the preview cannot commit] → The commit refuses with `INVALID_DRAFT_TOKEN`, which names the missing fields. A write costs two calls, and the second carries the replay.
- [A busy cell refuses more often than an agent write] → An agent write can queue; a service write refuses. The caller already retries with its key.
- [A just-written note is absent from searches under a view until derived] → The note operations admit the note from its path and bytes, so the caller reads and writes it at once. The caller binds its next write to the reply's hash.
- [The text bound refuses a long note] → The bound is a limit in discovery, so a caller can check before it sends.

## Migration Plan

1. Ship the operations and the barrier copy in one release.
2. A service caller requires `guarded_notes` in discovery before it calls the operations. A release without it advertises nothing, so the caller does not call.
3. To roll back, the caller stops calling the operations. Nothing in the vault depends on them.

The change needs no upgrade barrier entry. It changes no stored data, so a rollback works.

## Open Questions

None.
