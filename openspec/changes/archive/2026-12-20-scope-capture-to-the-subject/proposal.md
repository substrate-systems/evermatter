## Why

The owner sets one "saving without asking" value (`proactive_capture`: off, advisory or silent) for the whole vault. The owner cannot say "save everything unasked, but ask first about health". An owner wants capture to follow what they have set up, configurable per field of life, domain or topic. A field of life or work, and a topic, are domains here: `vocabulary_resolution.resolve_topics` treats a topic as a domain key.

Today `envelope.active()` resolves one value, the `capture_policy` block that every client receives carries it, and server paths that decide capture authority read it or the level. Domain registry entries already carry `attributes`, but none holds a capture value.

## What Changes

- **A domain may carry its own value.** `attributes.proactive_capture` on a domain entry, written through the hash-guarded registry save that keeps history. Only the owner's settings path writes it.
- **Domain values only lower** the vault-wide value. A domain takes the lowest value along its parent chain and the vault-wide value, so a child never overrides its parent. Lowering only keeps a domain from overriding a deliberate vault-wide `off`.
- **A deprecated entry keeps the owner's value.** The value applies to pages still tagged with the entry and passes to its replacement. The deprecate and remove receipt says which domain now carries it.
- **One resolver** gives a value for domains, and for a page through its domains; every server path that decides capture authority for something with domains calls it. An overlay or a value the resolver cannot read counts as unreadable, never as empty: it answers advisory and says so.
- **Every client learns the lowered domains.** Beside the unchanged `capture_policy` block, activation attaches `capture_scopes`, which says it outranks the capture policy and every keep-unasked rule for the subjects it names. The agent judges which domain a save is about; hooks render the block.
- **A save into a lowered domain says so** in its compact reply, as a short line that names the domain holding the value and the next step: tell the person, and offer to undo.
- **Plain-words settings** show and change each domain's value, refuse a value above the vault-wide one or on a deprecated domain, and reset a value on a key the registry no longer resolves.
- **Records disposition honours the vault-wide value.** It held or asked by the involvement level alone. It now also takes the resolved value: an explicit vault-wide `off` holds it and `advisory` caps it at ask. This modifies one delegation-envelope requirement.
- Values per collection and per project are follow-up changes: each needs its own writer and parser work.

## Capabilities

### New Capabilities
- `capture-scopes`: per-domain capture values, their resolver and its callers.

### Modified Capabilities
- `context-activation`: adds the `capture_scopes` block.
- `retrieve-inject-hook`: adds the hook's rendering of `capture_scopes` within its bound and the hook's total cap.
- `delegation-envelope`: adds that a domain's value is stored with the domain and only lowers; modifies "The envelope derives from prominence with explicit overrides" so that the Records disposition and the workflow-contract ceiling follow the resolved value.
- `command-surface`: adds that `memory_settings` takes a domain.

## Impact

- New `src/evermatter/capture_scopes.py`; callers in `capture_sweep.py`, `records_disposition.py`, `semantic_writes.py`, `working_set_learning.py` and workflow-contract resolution in `commands.py`; the domain adapter in `source_taxonomy.py` and the receipt in `vocabulary/contract.py`.
- `source_taxonomy.DOMAIN_SPEC` attributes, `vocabulary_topics` (the page-domain rule becomes a module function), `capture_carrier.py`, `mutation_terminal.py` (the compact reply field), `table_calls.py` (the keep rule yields to capture scopes), `_hooks/evermatter_retrieve_nudge.py`, `memory_settings.py`.
- Tool schema budget: the `memory_settings` domain argument.
- No manifest or parser change. An older release reading a synced vault ignores the attribute, because its overlay reader ignores unknown attribute keys. An older release that re-renders a domain row drops the value (see the design's mixed-release window).
