## Why

An owner can lower "saving without asking" (`proactive_capture`: off, advisory or silent) for the whole vault and for each domain. A domain covers a field of life or work and a topic. Two gaps remain.

- **A project has no value of its own.** A project's declared domains join its pages' domains, so the owner can lower a project only by lowering those domains. That also lowers every other page in those domains.
- **A collection's own subject is not read.** A note's recurring items filed into Records follow the note's value. Every other unasked row write follows the vault-wide value alone: a field added to a collection, an import into an existing collection, and a collection created automatically. An owner who lowered `health` still gets fields added unasked to a collection about health, while the settings show `health` as quiet.

The owner wants unasked saving to follow their own setup wherever they set it up: a field of life, a domain, a topic, a project or a collection.

## What Changes

- **A project and a collection may carry their own value.** The values live in one new owner-only registry overlay, `capture-scopes`, keyed by kind (`project` or `collection`) and match (a project key or a collection's `evermatter_id`). `memory_settings` is its only writer, and only an unrestricted caller reads it. Each save keeps its reason and history. The registry's commit guard refuses every other writer, including an agent's registry save and a registry restore.
- **Values still only lower, and the lowest along every chain wins.** A page takes the lowest of the vault-wide value, its domains' chains and the value of each project it names. A row or plan item takes the lowest of the vault-wide value, its collection's value and the value its collection's manifest takes from the topics and projects it declares. A Records disposition takes the lower of the note's and the target collection's value.
- **Collection decisions read the collection.** An automatic field addition and an import draft for an existing collection take the collection's value. An automatic create, including the create that an import preview drafts, may now declare the topics (domain keys) and project of its collection. The server decides it under the value those declarations give. Every create or manifest revise that adds a topic or project key the registries do not hold is refused, at validation and at commit. The refusal names the route that registers a key, and names close keys only from a registry the caller may read. **An automatic create that declares no topic or project keeps the vault-wide value**: a collection about health that an agent creates without declaring `health` is created under the vault-wide value, even when `health` is lowered.
- **Agents learn the values without learning what they may not see.** Only an unrestricted caller learns which project or collection holds a value. A restricted caller learns only the level that binds its own save, and a refused declaration names no key from a registry it may not read. For an unrestricted caller, the `capture_scopes` activation block adds one sentence per lowered project (by key) and collection (by memory reference), under the same 600-character bound. No collection title appears in the block, the save line or any `memory_settings` reply. Row and plan-item saves carry the save line too.
- **An unreadable value asks first and is shown.** An overlay file that cannot be parsed counts as advisory everywhere it could reach. A single bad entry counts as advisory for its own scope alone. A value whose collection cannot be checked yet, or whose project cannot be checked because the project registry cannot be read, is shown as unknown, not as stranded.
- **Plain-words settings** show, change and reset a project's or collection's value. Each reply says what applies and who holds it, and refuses a value that could not take effect. The domain view's requirement now names the unreadable state, which the code already reports.
- **No stored form that an older release reads changes.** One release delivers it. An older release has no reader or writer for the new overlay, so it cannot drop a value. It also does not apply the values.
- A value per Records field is not added: no capture decision is made per field (see design D5).

Default-off and soft-fail: a new project or collection value changes nothing until the owner sets it. A value or overlay that cannot be read lowers to advisory and says so; it never raises capture and never fails a save.

Five behaviours change on release without a new setting:

- **An owner who already lowered a domain** sees rows lowered at once in every collection whose manifest declares a topic of that domain. Unasked field additions and imports into such a collection then ask first.
- **An automatic create that declares a lowered domain** now asks first.
- **An unreadable domain overlay** now lowers every row and plan item to advisory, as it already lowers every page. Until the owner repairs it, it also blocks automatic creates and automatic field additions.
- **A collection create or manifest revise that adds an unknown topic or project key** is now refused, where it was accepted before.
- **An unreadable project registry**, or a missing one while a project value exists, is now reported, where the server fell back to a built-in set without saying so.

The user note and the release note say each of them.

## Capabilities

### New Capabilities
None.

### Modified Capabilities
- `capture-scopes`: project and collection values, their store and writer, the resolver for rows and plan items, the save line, and the unreadable and unknown states.
- `context-activation`: the `capture_scopes` block names lowered projects and collections for an unrestricted caller, and its unreadable state covers the new overlay.
- `retrieve-inject-hook`: the hook's header describes the new names.
- `command-surface`: `memory_settings` takes a project or a collection; the domain view names the unreadable state.
- `delegation-envelope`: a project's or collection's value only lowers and is stored in the vault.
- `records`: an automatic create may declare its collection's topics and project, and every collection create and manifest revise checks the topics and projects it declares.

## Impact

- New registry: a `capture-scopes` spec and adapter beside `topic_carriers.py` and `homes.py`, its empty pack under `vocabulary/packs/core/`, a `commit_guard` on its `RegistrySpec` that admits only `memory_settings`' writer, and an owner-only read flag that `vocabulary.contract` enforces on read admission.
- `capture_scopes.py`: the resolver for pages, rows, workflow contexts and automatic creates; the block; the save line; the scope values view.
- Callers: `records_disposition.py`, `automatic_collection.py` (`require_bounds`, `require_field_bounds`, the minimal manifest and its key allowlist), `collection_store/import_draft.py` (the create draft and the extension draft), one declaration check shared by every collection create and manifest revise, workflow-contract capture, and the Records reply path for the row save line.
- `context_views` (a `scopes_admitted` flag and helper), `capture_carrier.py` (the outer gate and the cleared text), `structured_collections.CollectionManifest` (the declared `topics`, `project` and `projects`, kept raw), `table_calls.CAPTURE_SCOPES_YIELD`, `_hooks/evermatter_retrieve_nudge.py` (header), `memory_settings.py`, `project_keys.py` (an unreadable registry reported, not silently replaced).
- Tool schema budget: the `memory_settings` `project` and `collection` reset arguments, and the `topics` and `project` keys of `new_collection` and the import request.
- Depends on the active change `capture-structured-work-automatically`, which defines the automatic create's bounds (design D8).
- No manifest, project registry or domain registry format change. No upgrade barrier: a rollback leaves a file that the older release ignores.
