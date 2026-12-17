## Why

The owner sets one "saving without asking" value (`proactive_capture`: off, advisory or silent) for the whole vault. The owner cannot say "save everything unasked, but ask first about health". An owner wants capture to follow what they have set up, configurable per field of life, domain or topic. A field of life or work, and a topic, are domains here: `vocabulary_resolution.resolve_topics` treats a topic as a domain key.

Today `envelope.active()` resolves one value, the `capture_policy` block that every client receives carries it, and server paths that decide capture authority read it or the level. Domain registry entries already carry `attributes`, but none holds a capture value.

## What Changes

- **A domain may carry its own value.** `attributes.proactive_capture` on a domain entry, written through the hash-guarded registry save that keeps history. Only the owner's settings path writes it.
- **Domain values only lower** the vault-wide value; the nearest ancestor with a value decides for a domain, and the lowest across a page's domains wins.
- **One resolver** gives a value for domains, and for a page through its domains; the three server paths that decide capture authority for something with domains call it.
- **Every client learns the lowered domains.** Beside the unchanged `capture_policy` block, activation attaches `capture_scopes`. The agent judges which domain a save is about; hooks render the block.
- **A save into a lowered domain says so** in its reply's diagnostics.
- **Plain-words settings** show and change each domain's value.
- Values per collection and per project are follow-up changes: each needs its own writer and parser work.

## Capabilities

### New Capabilities
- `capture-scopes`: per-domain capture values, their resolver and its callers.

### Modified Capabilities
Each adds a requirement and changes none:
- `context-activation`: the `capture_scopes` block.
- `retrieve-inject-hook`: the hook renders `capture_scopes` within its bound and the hook's total cap.
- `delegation-envelope`: a domain's value is stored with the domain and only lowers.
- `command-surface`: `memory_settings` takes a domain.

## Impact

- New `src/evermatter/capture_scopes.py`; callers in `capture_sweep.py`, `records_disposition` (`semantic_writes.py`) and workflow-contract resolution in `commands.py`; the domain adapter in `source_taxonomy.py`.
- `source_taxonomy.DOMAIN_SPEC` attributes, `vocabulary_topics` (the page-domain rule becomes a module function), `capture_carrier.py`, `_hooks/evermatter_retrieve_nudge.py`, `memory_settings.py`.
- Tool schema budget: the `memory_settings` domain argument.
- No manifest or parser change: an older release reading a synced vault ignores the attribute, because the domain overlay reader ignores unknown attribute keys.
