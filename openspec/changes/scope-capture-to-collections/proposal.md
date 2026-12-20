## Why

An owner can lower "saving without asking" (`proactive_capture`: off, advisory or silent) for the whole vault and for each domain. A domain covers a field of life or work and a topic. Records rows ignore both domain values and the collection they land in.

A note's recurring items filed into Records follow the note's value. Every other unasked row write follows the vault-wide value alone: a row added to a collection and a field added to a collection. An import draft for an existing collection also reports the vault-wide value. An owner who lowered `health` still gets fields added unasked to a collection about health, while the settings show `health` as quiet. An owner also has no way to quiet one collection without quieting a whole domain.

The owner wants unasked saving to follow their own setup wherever they set it up. This change covers collections. Values on projects follow in a later change (see design Non-Goals).

## What Changes

- **A collection may carry its own value.** The values live in one new owner-only registry overlay, `capture-scopes`, one entry per collection, matched by the collection's `evermatter_id`. `memory_settings` is its only writer, and only an unrestricted caller reads it. An unrestricted caller is an owner with unrestricted content access. The registry's commit guard refuses every other writer, including an agent's registry save and a registry restore. Each save keeps its reason and history.
- **Values still only lower, and the lowest along every chain wins.** A row or plan item takes the lower of its collection's value and the value that the page rule gives its collection's manifest. The page rule reads the manifest's `topics` and the domains that its projects declare or carry, as for any page. A Records disposition takes the lower of the note's value and the target collection's row value.
- **Collection decisions read the collection.** An automatic field addition is decided under the collection's row value. For an unrestricted caller, its refusal names the holder and the `memory_settings` call that changes it. An import draft for an existing collection reports the row value in its advisory `proactive_capture` field, and nothing else in the draft changes.
- **Agents learn the values without learning what they may not see.** Only an unrestricted caller learns which collection holds a value. A restricted caller learns only the level that binds its own save. For an unrestricted caller, the `capture_scopes` activation block adds one sentence per collection value below the vault-wide value. It names the collection by its memory reference and stays within the same 600-character bound. The block reads only the overlay, never the context catalogue. No collection title appears in the block, the save line or any `memory_settings` reply. Row and plan-item saves carry the save line too.
- **An unreadable value asks first, is shown, and can be repaired.** An overlay file that cannot be read counts as advisory for every row. The `memory_settings` repair restores its newest kept version that reads, or clears it, and names each change it cannot recover. A single bad entry counts as advisory for its own collection alone. The settings view shows a value whose collection it cannot check yet as unknown, not as stranded.
- **Plain-words settings** show, change, reset and repair the collection values. The owner names a collection by memory reference, `evermatter_id` or exact title, and the tool finds it in the collections themselves. Each call is checked whole before anything is written. Each reply says what applies and who holds it, and refuses a value that could not take effect. The domain view's requirement now names the unreadable state, which the code already reports.
- **No stored form that an older release reads changes.** One release delivers it. An older release has no reader or writer for the new overlay, so it cannot drop a value. It also does not apply the values.
- A value per Records field is not added: no capture decision is made per field (see design D5).

**Limit:** every collection create is decided under the vault-wide value, because no collection value exists before the collection does. An automatic create cannot declare topics or a project. A lowered domain reaches its rows only when the owner sets the collection's value or a later revise declares its topics.

Default-off and soft-fail: a new collection value changes nothing until the owner sets it. A value or overlay that cannot be read lowers to advisory and says so; it never raises capture and never fails a save.

Two behaviours change on release without a new setting:

- **An owner who already lowered a domain** sees rows lowered at once in every collection whose manifest reaches that domain, through its `topics` or its project. Automatic field additions to such a collection are then refused, and its import drafts report the lower value.
- **An unreadable domain overlay** now lowers every row and plan item to advisory, as it already lowers every page. Until the owner repairs it, automatic field additions are refused under a silent vault-wide value too.

The user note and the release note say both.

## Capabilities

### New Capabilities
None.

### Modified Capabilities
- `capture-scopes`: collection values, their store and writer, the resolver for rows and plan items, the save line, and the unreadable and unknown states.
- `records`: a decision about an existing collection uses its row value, and the field-addition refusal names the holder only for an unrestricted caller.
- `context-activation`: the `capture_scopes` block names lowered collections for an unrestricted caller, and its unreadable state covers the new overlay.
- `retrieve-inject-hook`: the hook's header describes the new names.
- `command-surface`: `memory_settings` takes a collection and repairs the overlay; the domain view names the unreadable state.
- `delegation-envelope`: a collection's value only lowers and is stored in the vault.

## Impact

- New registry: a `capture-scopes` spec and adapter beside `topic_carriers.py` and `homes.py`, and its empty pack under `vocabulary/packs/core/`. Its `RegistrySpec` sets a `commit_guard` that admits only `memory_settings`' writer, `page_input=False`, `summarize_keys=False` and an owner-only read flag that `vocabulary.contract` enforces.
- `capture_scopes.py`: the row resolver over `value_for_page`; the block; the save line; the collection repair sentence; the collection values view; the one test for an unrestricted caller.
- Callers: `records_disposition.py`, `automatic_collection.require_field_bounds` and its refusal, `collection_store/import_draft.py` (the extension draft's `proactive_capture` field), and the Records reply path for the row save line.
- `capture_carrier.py` (the outer gate and the cleared text), `structured_collections.CollectionManifest` (its raw front matter, kept), `table_calls.CAPTURE_SCOPES_YIELD`, `_hooks/evermatter_retrieve_nudge.py` (header).
- `memory_settings.py`: the `collection` and `repair` arguments, the whole-call check and the stale-change fingerprint.
- Tool schema budget: the `memory_settings` `collection` and `repair` arguments.
- Reads with the active change `capture-structured-work-automatically`: its field-addition bound decides under "the effective `proactive_capture`", which this change's `records` delta makes the collection's row value.
- No manifest or domain registry format change. No upgrade barrier: a rollback leaves a file that the older release ignores.
