## Context

`proactive_capture` has one value per request (`envelope.active()`). `capture_carrier.block()` builds the `capture_policy` block before the activation body runs (`commands.py` ~8008); its requirement keeps it independent of the turn and free of vault content. Three server paths decide capture authority for something that has domains: `capture_sweep` (a save's reply advisories) reads the vault-wide value; `records_disposition` (called from `semantic_writes`) and workflow-contract resolution's `effective_capture` (`commands.py` ~16488) read the involvement level's derived capture. A fourth, `working_set_learning.build_advisory`, offers a naming advisory about a page. Four more (`automatic_collection.require_bounds` and `require_field_bounds`, `table_calls.keep_rule`, `import_draft`) act on collections and imports, which have no domains, and keep the vault-wide value.

## Goals / Non-Goals

**Goals:** the owner gives a domain its own lower capture value; every client learns those values; every server path that decides capture authority for something with domains uses them.

**Non-Goals:**
- The server choosing the turn's subject. The agent judges which domain a save is about.
- A server refusal of saves by domain. The server cannot tell a save the person asked for from one they did not, and an agent gains nothing by declaring a save unasked, so a flag would not be set reliably.
- Values per collection or per project. A collection value needs a manifest key, a parser that is strict at write and tolerant at read one release ahead, and a catalogue index; a project value needs a guarded writer for `project-keys.yaml`, which only appends keys today. Each is a follow-up change. A project's declared domains already join a page's domains, so lowering those domains reaches the project's pages.
- An involvement level per domain; raising capture above the vault-wide value (D2 says why).

## Decisions

### D1. The value lives on the domain entry

`DOMAIN_SPEC.attributes` (`source_taxonomy.py` ~1450) gains `proactive_capture`, a closed range taken from `envelope.RANGES`. The domain adapter rebuilds overlay rows from named fields, so it gains the field in `put`, `entries`, `Definition` and the overlay parse, with the range check beside `sensitivity`'s; otherwise a save would validate and then drop the value. A shipped domain takes the value through the vault overlay. Writes go through `vocabulary.contract.save` (hash guard, reason, history). The overlay reader ignores unknown attribute keys, so an older release sharing a synced vault reads the domain and ignores the value.

The domain registry is `auto-register`, so an agent's own vocabulary save can write entries. That save is refused when it sets `attributes.proactive_capture`: a value the owner did not set would change the owner's setting unasked. The owner's settings path (D6) is the one writer.

Rejected: a list of scopes in the owner's preference record. It is machine-local state like the config file, and it keys a domain by name, so a deprecation leaves it dangling.

### D2. Domain values only lower, along the whole chain

The value in force is the lowest of the vault-wide value and the values along the chain of each of the page's domains (off < advisory < silent). The chain is the domain, its replacement when it is deprecated, and every ancestor of either. A child never overrides its parent: a subject under a quieter parent is as quiet as the parent. A domain value above the vault-wide one is stored as written and shown as not in force, with the reason that it is above the vault-wide value.

Why lower only: a domain value that could raise the vault-wide one would let one domain override a vault-wide `off` the owner set on purpose. The owner who wants a subject saved more freely raises the vault-wide value and lowers the other subjects.

`memory_settings` refuses to store a value above the vault-wide one and names the vault-wide value, so the common error is caught at the write. A value can still end up above the vault-wide one when the owner later lowers the vault-wide value; the show then marks it.

### D3. One resolver

`capture_scopes.value_for(domains)` gives the value for a set of domain keys; `capture_scopes.value_for_page(page)` feeds it the page's domains:

1. The page's domains come from the existing page-domain rule, `vocabulary_topics` `_domains`: its topics, plus each of its projects' declared and topic-carrier domains. That rule is a module function that the resolver and `PageTieSelection` both call; nothing copies it.
2. For each domain, the chain is built as in D2. A deprecated entry keeps the owner's value: the resolver takes the lowest of a key's own value, deprecated or not, and of every deprecated predecessor whose replacement it is. The value applies to pages still tagged with the deprecated key and to its replacement. Deprecation writes no value.
3. The lowest of those and the vault-wide value. The involvement level plays no part: a domain value applies at every level, because it lowers what the level would do and nothing else.

The resolver reads at owner level: a capture value is the owner's setting, and a caller that cannot read the project registry must not get a higher value than the owner set. It reads the registry snapshots the save path already holds; no query per save.

An unreadable registry is a visible state. `load_taxonomy` does not raise for an overlay that fails to parse; it degrades to the built-in domains with a finding. The resolver treats that overlay as unreadable, the same check the settings view makes, and answers `advisory` (never the vault-wide value alone) for every page, those with no domains too, because an owner value may sit in the part it could not read. A `domains` section that is not a mapping is unreadable the same way. A read that raises answers the same way.

A value can also be unreadable alone: a row of the wrong shape, or a `proactive_capture` outside `off`, `advisory` and `silent`. The likeliest case is an unquoted `off`, which YAML 1.1 loads as false. The loader records each such domain, and the resolver gives it `advisory` as the stand-in, so a row that failed to read never lets saving go back to the vault-wide value. The block, the save line and the settings view say that the value could not be read and name the repair: fix the domain settings file or restore a kept version. The settings tool writes its own values quoted, so its writes never reach this state. A reset removes such a row. Two narrow cases stay open and are accepted: an agent's registry save that rewrites that domain's row through the adapter drops the unreadable value instead of keeping it, and a row whose key fails normalisation is skipped before it can be listed as unreadable. Both need a hand-edited file to begin with, and the repair named above covers them.

A row or plan item has no domains, so its value is the vault-wide one.

Callers:
- `capture_sweep` takes `value_for_page` for the saved page instead of the vault-wide value.
- Workflow-contract resolution takes `value_for` for its context domain plus its context project's declared and carried domains. It permits proactive capture only when the resolved value is `silent`; at `advisory` and `off` proactive capture is not permitted, and under `advisory` the agent offers instead. The level's own derived capture ignores an explicit vault-wide override, so the resolved value is the ceiling whether or not a domain is lowered.
- `records_disposition` takes `value_for_page` for the note and caps its choice: `off` holds; `advisory` caps at ask; `silent` keeps the level's choice. This now also honours an explicit vault-wide `off` or `advisory`, where it read the involvement level alone; the delegation-envelope delta records it.
- `working_set_learning.build_advisory` takes `value_for_page` for the page it advises on, so a naming advisory is not offered for a page in an `off` subject.

### D4. A separate block lists the lowered domains

`capture_policy` stays as its requirement fixes it. Beside it, activation attaches `capture_scopes`: one sentence per domain whose own value decides below the vault-wide one ("health: ask first."), built from the domain registry snapshot, never from the turn, and served only to a caller whose view admits the domain registry (`CallerView.domains_admitted`). It has its own digest under the same once-per-change delivery, and its own bound of 600 characters; past it, a count and the `memory_settings` call.

The block names a domain by its canonical registry key, never by its label: an agent's own vocabulary save can rewrite a label, and a multi-line label would otherwise reach every client verbatim inside a block that claims the owner's authority. The hook's header claims the owner set the value, and that claim covers only the value; the key is the registry's.

The block opens with one sentence that it outranks the capture policy and every keep-unasked rule for the subjects it names and the subjects under them. The table keep rule (`table_calls.keep_rule`, which `import_draft` repeats) says it yields to capture scopes for a lowered subject, unless the vault-wide value is `off`, which already holds everything.

When the registry cannot be read (D3), activation serves a short block saying the owner's subject settings could not be read, so the agent asks before saving unasked. It never serves the cleared marker to a caller that held a list.

The inject hook renders `capture_scopes` right after the policy, within its bound, and counts it in the hook's total context cap (`HOOK_CONTEXT_MAX_CHARS`) as it counts the policy: the session render gets `client_max_chars` as that cap less the policy text and this block, and the working-set render's own budget is unchanged. The hook's own bound on the block is not below the server's. A hook older than this release drops the block; the server paths in D3 still apply the values.

### D5. Save replies carry a short line

A committed save whose page resolves below the vault-wide value carries one line in its compact reply, as a small top-level field (`capture_scope`: the value, the domains named and one sentence for the agent). The line is not a diagnostic: it is what the agent needs to act on at the default reply detail, and the compact reply is what an agent reads. The same line is repeated in the diagnostics part of the full reply.

The sentence names the domain that holds the value (the owner's `health`, not a page topic `therapy` that sits under it) and the next step: if the person did not ask for this save, tell them it was made and offer to undo it. The producer (`capture_scopes`) bounds the sentence and the count of named domains; `mutation_terminal` imports those bounds and holds no copy.

The line names a domain only when the caller's view admits the domain registry and, for a domain that came from a project's declared domains, the project registry, and for one from a project's topic carrier, the carriers (`carriers_admitted`); otherwise it says only that a lowered setting applies. The save's outcome, which the agent repeats to the person, is unchanged. An agent that saved unasked can notice, tell the person and offer to undo; it costs nothing when the person asked.

### D6. Settings

`memory_settings` lists the vault-wide value and each domain with a value, and says why a value is not in force: it is above the vault-wide one, a lower value on a parent decides instead (naming that parent), or the key no longer resolves (saying how to reset it). A deprecated domain's value is in force, and the view names the replacement it passes to. `change` takes `{"saving_without_asking": {"value": ..., "domain": ...}}`, validates the domain against the registry snapshot (naming the closest keys on a miss), and writes through D1's save. The change is refused for a deprecated domain, read from the registry snapshot and not from the values list so a deprecated domain with no value is refused too; the refusal names the replacement. A domain takes the lowest value on its chain, so a change is refused above the vault-wide value, an ancestor's value or the value of a deprecated predecessor that flows to it, naming the domain that holds the lowest value (the predecessor, not the replacement). Every reply about a domain, set or reset, says what applies now, from the resolver, and names the domain that holds it ("health's off still applies"); a reset stays allowed on a deprecated domain, on a stranded key and on a value that could not be read, since that is the way out. The show gives each domain `applies` and `held_by`. `reset` with a domain removes its value, including on a key the registry no longer resolves, which the owner can see in the show but could not otherwise clear. The vault-wide value keeps its current store and writers.

The deprecate and remove receipt names the domain that now carries a value the deprecated or removed entry held, so the owner learns that the setting moved or went with an unused entry. A restore of the registry names each domain whose value it sets, changes or drops, and falls back to a short sentence when the names do not fit the receipt line. An agent's upsert of the attribute stays refused.

## Mixed-release window

An older release that re-renders a domain row rebuilds it from the fields it knows and so drops `proactive_capture`. Only a save that touches that domain's own row re-renders it (a label edit, a new parent or a deprecation of that domain); a save on another domain leaves the row as written. Two machines that sync one vault can therefore run different releases for a while, and a save on the older one can silently remove an owner's lowered value. This window is a limit of the stored form, not something the resolver can detect: the value is simply absent afterwards. The release note tells the owner to set domain values only after every machine that syncs the vault runs this release. The owner sets a dropped value again with `memory_settings`.

## Risks / Trade-offs

- The agent may misjudge a save's domain or ignore the list. D3's server paths apply the values where the server decides; D5 makes a lowered save visible in the reply the agent reads, with the next step. The real-model proof measures how often an agent respects a lowered domain.
- Lowering a project's domain lowers every page in that domain, not only the project's.
