## Why

An owner can lower "saving without asking" (`proactive_capture`: off, advisory or silent) for the whole vault and for each domain. A domain covers a field of life or work and a topic. Two gaps remain.

- **A project has no value of its own.** A project's declared domains join its pages' domains, so the owner can lower a project only by lowering those domains. That also lowers every other page in those domains.
- **A row takes only the vault-wide value.** Records rows and plan items have no domains, so every unasked row write (a note's recurring items filed into Records, a field added to a collection, an import into an existing collection) follows the vault-wide value. An owner who lowered `health` still gets rows saved unasked into a collection about health, while the settings show `health` as quiet.

The owner wants unasked saving to follow their own setup wherever they set it up: a field of life, a domain, a topic, a project or a collection.

## What Changes

- **A project and a collection may carry their own value.** The values live in one new owner-only registry overlay, `capture-scopes`, keyed by kind (`project` or `collection`) and match (a project key or a collection's `evermatter_id`). `memory_settings` is its only writer. Each save goes through the hash-guarded registry save, which keeps the reason and history. An agent's own registry save to it is refused.
- **Values still only lower, and the lowest along every chain wins.** A page takes the lowest of the vault-wide value, its domains' chains and the value of each project it names. A row or plan item takes the lowest of the vault-wide value, its collection's value and the value its collection's manifest takes from the topics and projects it declares. A Records disposition takes the lower of the note's and the target collection's value.
- **Collection decisions read the collection.** An automatic field addition and an import draft for an existing collection take the collection's resolved value. An automatic create, the table keep rule and a create draft act before any collection exists and keep the vault-wide value.
- **Agents learn the values without learning what they may not see.** The `capture_scopes` activation block adds one sentence per lowered project and collection, only for a caller with full release, under the same 600-character bound and digest. A collection is named by its record reference and its title, which is shown as quoted data on one line. The save line names the project or the collection as far as the caller's view admits; otherwise it stays neutral. Row and plan-item saves carry the line too.
- **An unreadable value asks first and is shown.** An overlay that cannot be read counts as advisory for every row and plan item and for every page that names a project. A single unreadable value counts as advisory for its scope alone. An unreadable domain overlay now also counts as advisory for every row, because rows now reach domain values.
- **Plain-words settings** show, change and reset a project's or collection's value. Each reply says what applies and who holds it, and refuses a value that could not take effect. The domain view's requirement now names the unreadable state, which the code already reports.
- **No stored form that an older release reads changes.** One release delivers it. An older release has no reader or writer for the new overlay, so it cannot drop a value. It also does not apply the values.
- A value per Records field is not added: no capture decision is made per field (see design D5).

Default-off and soft-fail: nothing changes until the owner sets a value. A value or overlay that cannot be read lowers to advisory and says so; it never raises capture and never fails a save.

## Capabilities

### New Capabilities
None.

### Modified Capabilities
- `capture-scopes`: project and collection values, their store and writer, the resolver for rows and plan items, the save line for projects and collections, and the unreadable overlay.
- `context-activation`: the `capture_scopes` block names lowered projects and collections, and its unreadable state covers the new overlay.
- `retrieve-inject-hook`: the hook's header describes the new names.
- `command-surface`: `memory_settings` takes a project or a collection; the domain view names the unreadable state.
- `delegation-envelope`: a project's or collection's value only lowers and is stored in the vault.

## Impact

- New registry: a `capture-scopes` spec and adapter beside `topic_carriers.py` and `homes.py`, its empty pack under `vocabulary/packs/core/`, and an owner-only flag on `vocabulary.registry.RegistrySpec` that `vocabulary.contract` enforces.
- `capture_scopes.py`: the resolver for pages, rows and workflow contexts, the block, the save line, the scope values view and the restore note.
- Callers: `records_disposition.py`, `automatic_collection.require_field_bounds`, `collection_store/import_draft.py` (the extension draft), workflow-contract capture (`capture_scopes.cap_effective_capture`), and the Records reply path for the row save line.
- `context_views.CallerView` (a `scopes_admitted` flag), `structured_collections.CollectionManifest` (the manifest's declared `topics`, `project` and `projects`, kept raw), `table_calls.CAPTURE_SCOPES_YIELD`, `_hooks/evermatter_retrieve_nudge.py` (header), `memory_settings.py`.
- Tool schema budget: the `memory_settings` `project` and `collection` reset arguments.
- No manifest, project registry or domain registry change. No upgrade barrier: a rollback leaves a file that the older release ignores.
