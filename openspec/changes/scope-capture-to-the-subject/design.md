## Context

`proactive_capture` has one value per request (`envelope.active()`). `capture_carrier.block()` builds the `capture_policy` block before the activation body runs (`commands.py` ~8008); its requirement keeps it independent of the turn and free of vault content. Seven server paths decide capture authority from that one value: `automatic_collection.require_bounds` and `require_field_bounds`, `capture_sweep`, `table_calls.keep_rule`, `import_draft`, `semantic_writes.records_disposition`, and workflow-contract resolution's `effective_capture` (`commands.py` ~16488).

## Goals / Non-Goals

**Goals:** the owner gives a domain its own lower capture value; every client learns those values; every server path that decides capture authority for a known page uses them.

**Non-Goals:**
- The server choosing the turn's subject. The agent judges which domain a save is about.
- A server refusal of saves by domain. The server cannot tell a save the person asked for from one they did not, and an agent gains nothing by declaring a save unasked, so a flag would not be set reliably.
- Values per collection or per project. A collection value needs a manifest key, a parser that is strict at write and tolerant at read one release ahead, and a catalogue index; a project value needs a guarded writer for `project-keys.yaml`, which only appends keys today. Each is a follow-up change. A project's declared domains already join a page's domains, so lowering those domains reaches the project's pages.
- An involvement level per domain; raising capture above the vault-wide value.

## Decisions

### D1. The value lives on the domain entry

`DOMAIN_SPEC.attributes` (`source_taxonomy.py` ~1450) gains `proactive_capture`, a closed range taken from `envelope.RANGES`. A shipped domain takes the value through the vault overlay. Writes go through `vocabulary.contract.save` (hash guard, reason, history). The overlay reader ignores unknown attribute keys, so an older release sharing a synced vault reads the domain and ignores the value.

The domain registry is `auto-register`, so an agent's own vocabulary save can write entries. That save is refused when it sets `attributes.proactive_capture`: a value the owner did not set would change the owner's setting unasked. The owner's settings path (D6) is the one writer.

Rejected: a list of scopes in the owner's preference record. It is machine-local state like the config file, and it keys a domain by name, so a deprecation leaves it dangling.

### D2. Domain values only lower

The value in force is the lowest of the vault-wide value and the page's domain values (off < advisory < silent). A domain value above the vault-wide one is stored as written and shown as "not in force".

### D3. One resolver

`capture_scopes.value_for(page)`:

1. The page's domains come from the existing page-domain rule, `vocabulary_topics` `_domains`: its topics, plus each of its projects' declared and topic-carrier domains. That rule moves to a module function that the resolver and `PageTieSelection` both call; nothing copies it.
2. For each domain, a deprecated key resolves to its replacement (`vocabulary_resolution.resolve_topics`), then the nearest ancestor that carries a value gives it.
3. The lowest of those and the vault-wide value. At involvement `off` no domain value applies.

The resolver reads at owner level: a capture value is the owner's setting, and a caller that cannot read the project registry must not get a higher value than the owner set. It reads the registry snapshots the save path already holds; no query per save.

A row or plan item has no domains, so its value is the vault-wide one. All seven paths call the resolver for the page they hold; a path that holds no page gets the vault-wide value. Workflow contracts read the value through their two-valued gate: `silent` permits proactive capture; `advisory` and `off` do not, and under `advisory` the agent offers instead.

### D4. A separate block lists the lowered domains

`capture_policy` stays as its requirement fixes it. Beside it, activation attaches `capture_scopes`: one sentence per domain whose value is below the vault-wide one ("Health: ask first."), built from the domain registry snapshot, never from the turn, and filtered by the caller's admitted domains. It has its own digest under the same once-per-change delivery, and its own bound of 600 characters; past it, a count and the `memory_settings` call.

The inject hook renders `capture_scopes` right after the policy, within its bound, and counts it inside the hook's total context cap (`HOOK_CONTEXT_MAX_CHARS`) as it counts the policy. A hook older than this release drops the block; the server paths in D3 still apply the values.

### D5. Save replies name a lowered domain in diagnostics

A committed save whose page resolves below the vault-wide value carries one line in its reply's diagnostics part: the domain and its value. The outcome the agent repeats to the person is unchanged. An agent that saved unasked can notice, tell the person and offer to undo; it costs nothing when the person asked.

### D6. Settings

`memory_settings` lists the vault-wide value and each domain with a value, marking a key that no longer resolves and a value above the vault-wide one. `change` takes `{"saving_without_asking": {"value": ..., "domain": ...}}`, validates the domain against the registry (naming the closest keys on a miss), and writes through D1's save. `reset` with a domain removes its value. The vault-wide value keeps its current store and writers.

## Risks / Trade-offs

- The agent may misjudge a save's domain or ignore the list. D3's server paths apply the values where the server decides; D5 makes a lowered save visible. The real-model proof measures how often an agent respects a lowered domain.
- Lowering a project's domain lowers every page in that domain, not only the project's.
