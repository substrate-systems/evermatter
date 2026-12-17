## Context

`proactive_capture` has one value per request (`envelope.active()`). `capture_carrier.block()` builds the `capture_policy` block before the activation body runs (`commands.py` ~8008), and its requirement keeps it independent of the turn and free of vault content. Seven server paths decide capture authority from that one value: `automatic_collection.require_bounds` and `require_field_bounds`, `capture_sweep`, `table_calls.keep_rule`, `import_draft`, `semantic_writes.records_disposition`, and workflow-contract resolution's `effective_capture` (`commands.py` ~16488).

## Goals / Non-Goals

**Goals:** the owner gives a domain or a collection its own lower capture value; every client learns those values; every server path that decides capture authority for a known target uses them.

**Non-Goals:**
- The server choosing the turn's subject. The agent judges which subject a save is about.
- A server refusal of saves by subject. The server cannot tell a save the person asked for from one they did not, and no flag would help: an agent gains nothing by declaring a save unasked, so it would not set one reliably.
- A value per project in this change. `project-keys.yaml` has no guarded writer that edits an existing entry (`project_keys.py` ~702-829 only appends keys). A project binds domains, so an owner can lower a project's domains today. A follow-up change adds a guarded project-key writer and the project axis.
- An involvement level per subject; a value per field inside a collection; raising capture above the vault-wide value.

## Decisions

### D1. The value lives on the subject

- Domain: `attributes.proactive_capture` on a domain entry. `DOMAIN_SPEC.attributes` (`source_taxonomy.py` ~1450) gains the name; writes go through `vocabulary.contract.save` (hash guard, reason, history); a shipped domain gets it through the vault overlay, whose reader ignores unknown keys.
- Collection: `capture.proactive_capture` in a Records or Planning manifest. `_CAPTURE_KEYS` gains it and `method` becomes optional. Writes go through `revise_collection` (Records) and `plan_revise` (Planning).

A manifest that carries the new key is unreadable to a release older than this one, because that release's parser refuses unknown capture keys. A synced file vault (Syncthing, Dropbox, Obsidian) can be read by two machines on different releases during a rollout, so this is a real window, not only a downgrade. This change also makes `parse_capture` ignore capture keys it does not know, so the next such key needs no window. The release note says: set a collection's value only after every machine that shares the vault has upgraded, and reset it before downgrading.

Rejected: a list of scopes in the owner's preference record. It is machine-local state like the config file, and it keys a subject by name, so a rename or a deprecation leaves it dangling.

### D2. Subject values only lower

The value in force for a subject is the lowest of the vault-wide value and the subject's values (off < advisory < silent). A subject value above the vault-wide one is stored as written and shown as "not in force".

### D3. One resolver

`capture_scopes.value_for(subject)`, where a subject is a set of domains and at most one collection id:

1. For each domain, resolve a deprecated key to its replacement (`vocabulary_resolution.resolve_topics`), then take the nearest ancestor that carries a value.
2. The collection's value, found by collection id.
3. The lowest of those and the vault-wide value. At involvement `off` no subject value applies.

A page's domains are the ones the existing page-domain rule gives (`vocabulary_topics` `_domains`: its topics, plus each of its projects' declared domains and topic-carrier topics), the same rule turn-time subjects use; the resolver calls it, never a copy. A row or plan item has no domains: its subject is its collection alone. Reads use the registry and manifest caches the save path already holds; no query per save.

All seven paths above call the resolver with the target they hold; a path with no target gets the vault-wide value. Workflow contracts read the value as their two-valued capture gate does today: `silent` permits proactive capture; `advisory` and `off` do not, and under `advisory` the agent offers instead.

### D4. A separate block lists the lowered subjects

`capture_policy` stays as its requirement fixes it. Beside it, activation attaches `capture_scopes`: one sentence per subject whose value is below the vault-wide one ("Health: ask first. Collection Purchases: off."). The list never depends on the turn, and it is filtered by the caller's release decision: a collection the caller cannot read is left out. It has its own digest under the same once-per-change delivery, and its own bound of 600 characters; past it, a count and the `memory_settings` call.

The list is built from the domain registry snapshot and the context catalogue, which gains a capture-value column beside `collection_profile` (`context_catalogue.py`), so one query over its entries gives the lowered collections and its generation token keys the cache; a recall never walks the tree. A `memory_settings` write folds the changed manifest into the catalogue before it replies, so the next activation serves the change. While the catalogue is disabled or unavailable, the block says that collection values could not be read; it never presents the domain lines alone as the whole list. Domain lines are filtered by the caller's admitted domains, collection lines by read access.

The inject hook renders `capture_scopes` right after the policy, within its bound, and counts it inside the hook's total context cap (`HOOK_CONTEXT_MAX_CHARS`) as it counts the policy. A hook older than this release drops the block; the server paths in D3 still apply the values.

### D5. Save replies name a lowered subject in diagnostics

A committed save whose target resolves below the vault-wide value carries one line in its reply's diagnostics part: the subject and its value. The outcome the agent repeats to the person is unchanged. The line lets an agent that saved unasked notice, tell the person and offer to undo; it costs nothing when the person asked.

### D6. Settings

`memory_settings` lists the vault-wide value and each domain or collection with a value, marking a key that no longer resolves and a value above the vault-wide one. `change` takes `{"saving_without_asking": {"value": ..., "subject": {"domain"|"collection": ...}}}`, validates the key against its registry or catalogue (naming the closest keys on a miss), and writes through D1's save. `reset` with a subject removes its value. The vault-wide value keeps its current store and writers. Only this settings path writes a subject's value: an agent's own vocabulary save (the domain registry is `auto-register`) is refused when it sets `attributes.proactive_capture`, because a value the owner did not set would change the owner's setting unasked.

## Risks / Trade-offs

- The agent may misjudge a save's subject, or ignore the list. D3's server paths still apply the values where the server decides; D5 makes a lowered save visible. The real-model proof measures how often an agent respects a lowered subject.
- A downgrade with a lowered collection makes that manifest unreadable until its value is reset (D1).
