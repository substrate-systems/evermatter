## Why

The owner sets one "saving without asking" value (`proactive_capture`: off, advisory or silent) for the whole vault. The owner cannot say "save everything unasked, but ask first about health" or "never save unasked into this collection". An owner wants capture to follow what they have set up, configurable per project, domain or topic. A field of life or work, and a topic, are domains here: `vocabulary_resolution.resolve_topics` treats a topic as a domain key.

Today `envelope.active()` resolves one value; the `capture_policy` block that every client receives carries it; and seven server paths that decide capture authority read it. The vault already keeps per-subject data on domain registry entries (`attributes`) and in collection manifests (a `capture` block), but neither holds a capture value.

## What Changes

- **Values live on the subject.** A domain entry or a Records or Planning collection manifest may carry `proactive_capture`, written through the hash-guarded registry and manifest saves that keep history.
- **Subject values only lower** the vault-wide value.
- **One resolver** gives a target's value; the seven server paths that decide capture authority call it.
- **Every client learns the lowered subjects.** Beside the unchanged `capture_policy` block, activation attaches `capture_scopes`, filtered per caller, built from cached registry and catalogue data. The agent judges which subject a save is about; hooks render the block.
- **A save into a lowered subject says so** in its reply's diagnostics, not in the outcome.
- **Plain-words settings** show and change each subject's value.
- A per-project value waits for a guarded project-key writer (follow-up change); a project's domains can be lowered now.

## Capabilities

### New Capabilities
- `capture-scopes`: per-subject capture values, their resolver and its callers.

### Modified Capabilities
Each adds a requirement and changes none:
- `context-activation`: the `capture_scopes` block.
- `retrieve-inject-hook`: the hook renders `capture_scopes` within its bound and the hook's total cap.
- `delegation-envelope`: a subject's value is stored with the subject and only lowers.
- `command-surface`: `memory_settings` takes a subject.

## Impact

- New `src/evermatter/capture_scopes.py`; callers in `automatic_collection.py`, `capture_sweep.py`, `table_calls.py`, `import_draft.py`, `semantic_writes.py`, workflow-contract resolution in `commands.py`.
- `capture_carrier.py` (a second block under the same delivery), `_hooks/evermatter_retrieve_nudge.py`, `memory_settings.py`, `source_taxonomy.DOMAIN_SPEC`, `structured_collections._CAPTURE_KEYS` and `parse_capture`.
- Tool schema budget: the `memory_settings` subject argument.
- A release older than this one cannot read a manifest that carries the new key; the release note says to reset it before downgrading.
