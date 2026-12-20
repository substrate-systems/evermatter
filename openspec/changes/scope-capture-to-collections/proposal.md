## Why

An owner can lower "saving without asking" (`proactive_capture`: off, advisory or silent) for the whole vault and for each domain. A domain covers a field of life or work and a topic. Records rows ignore both domain values and the collection they land in.

A note's recurring items filed into Records follow the note's value. Every other unasked row write follows the vault-wide value alone: a row added to a collection, a field added to a collection, and an import into an existing collection. An owner who lowered `health` still gets fields added unasked to a collection about health, while the settings show `health` as quiet. An owner also has no way to quiet one collection without quieting a whole domain.

The owner wants unasked saving to follow their own setup wherever they set it up. This change covers collections. Projects follow in a later change (see design Non-Goals).

## What Changes

- **A collection may carry its own value.** The values live in one new owner-only registry overlay, `capture-scopes`, one entry per collection, matched by the collection's `evermatter_id`. `memory_settings` is its only writer, and only an unrestricted caller reads it. The registry's commit guard refuses every other writer, including an agent's registry save and a registry restore. Each save keeps its reason and history.
- **Values still only lower, and the lowest along every chain wins.** A row or plan item takes the lowest of three values. They are the vault-wide value, its collection's value, and the domain values of the topics that its manifest already declares. A Records disposition takes the lower of the note's value and the target collection's row value.
- **Collection decisions read the collection.** An automatic field addition and an import into an existing collection take the collection's row value.
- **Agents learn the values without learning what they may not see.** Only an unrestricted caller learns which collection holds a value. A restricted caller learns only the level that binds its own save. For an unrestricted caller, the `capture_scopes` activation block adds one sentence per lowered collection, named by its memory reference, under the same 600-character bound. No collection title appears in the block, the save line or any `memory_settings` reply. Row and plan-item saves carry the save line too.
- **An unreadable value asks first and is shown.** An overlay file that cannot be parsed counts as advisory for every row. A single bad entry counts as advisory for its own collection alone. A value whose collection cannot be checked yet is shown as unknown, not as stranded.
- **Plain-words settings** show, change and reset a collection's value. The owner names a collection by memory reference, `evermatter_id` or exact title. Each reply says what applies and who holds it, and refuses a value that could not take effect. The domain view's requirement now names the unreadable state, which the code already reports.
- **No stored form that an older release reads changes.** One release delivers it. An older release has no reader or writer for the new overlay, so it cannot drop a value. It also does not apply the values.
- A value per Records field is not added: no capture decision is made per field (see design D5).

**Limit:** a new collection starts under the vault-wide value. An automatic create, a create from an import and a create from a connected source keep the vault-wide value until the owner sets the collection's value. A domain value reaches a collection's rows only through topics that its manifest declares; this change adds no new way to declare them.

Default-off and soft-fail: a new collection value changes nothing until the owner sets it. A value or overlay that cannot be read lowers to advisory and says so; it never raises capture and never fails a save.

Two behaviours change on release without a new setting:

- **An owner who already lowered a domain** sees rows lowered at once in every collection whose manifest declares a topic of that domain. Unasked field additions and imports into such a collection then ask first.
- **An unreadable domain overlay** now lowers every row and plan item to advisory, as it already lowers every page. Until the owner repairs it, automatic field additions are refused under a silent vault-wide value too.

The user note and the release note say both.

## Capabilities

### New Capabilities
None.

### Modified Capabilities
- `capture-scopes`: collection values, their store and writer, the resolver for rows and plan items, the save line, and the unreadable and unknown states.
- `context-activation`: the `capture_scopes` block names lowered collections for an unrestricted caller, and its unreadable state covers the new overlay.
- `retrieve-inject-hook`: the hook's header describes the new names.
- `command-surface`: `memory_settings` takes a collection; the domain view names the unreadable state.
- `delegation-envelope`: a collection's value only lowers and is stored in the vault.

## Impact

- New registry: a `capture-scopes` spec and adapter beside `topic_carriers.py` and `homes.py`, its empty pack under `vocabulary/packs/core/`, a `commit_guard` on its `RegistrySpec` that admits only `memory_settings`' writer, and an owner-only read flag that `vocabulary.contract` enforces on read admission.
- `capture_scopes.py`: the row resolver; the block; the save line; the collection values view.
- Callers: `records_disposition.py`, `automatic_collection.require_field_bounds`, `collection_store/import_draft.py` (the extension draft for an existing collection), and the Records reply path for the row save line.
- `context_views` (a `scopes_admitted` flag and helper), `capture_carrier.py` (the outer gate and the cleared text), `structured_collections.CollectionManifest` (the declared `topics`, kept raw), `table_calls.CAPTURE_SCOPES_YIELD`, `_hooks/evermatter_retrieve_nudge.py` (header), `memory_settings.py`.
- Tool schema budget: the `memory_settings` `collection` argument.
- Reads with the active change `capture-structured-work-automatically`: its field-addition bound decides under "the effective disposition", which this change makes the collection's row value.
- No manifest or domain registry format change. No upgrade barrier: a rollback leaves a file that the older release ignores.
