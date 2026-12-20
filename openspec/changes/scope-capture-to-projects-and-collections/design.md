## Context

The shipped `capture-scopes` capability gives a domain its own `proactive_capture` value. The value sits on the domain's registry entry, only lowers the vault-wide value, and the lowest value along every chain wins. `capture_scopes.value_for_page` resolves a page through its domains. A row or plan item takes the vault-wide value.

Today the collection paths read these values:

- `automatic_collection.require_field_bounds` checks an automatic field addition under the vault-wide value. It holds the parsed manifest.
- `records_disposition.disposition` files a note's recurring items under the note's value (`value_for_page`), not the target collection's.
- `import_draft.extension` drafts a revise of an existing collection under the vault-wide value.
- `automatic_collection.require_bounds`, `table_calls.keep_rule` and `import_draft._capture` decide a new collection under the vault-wide value, before any collection exists.

Plan items read no capture value.

Facts that the decisions rest on:

- `structured_collections._manifest_from_frontmatter` ignores unknown top-level manifest keys. Nested blocks such as `capture` refuse unknown keys.
- The context catalogue already stores a collection manifest's `topics` as raw declarations. Its `_title` removes wikilinks and collapses whitespace in a title, and keeps every other character.
- A page's topics are domain keys that the shipped page-domain rule resolves through the taxonomy (`vocabulary_resolution.resolve_topics`). The `vocabulary-topics` registry is another thing: it holds ties between entries of other registries and domains.
- `topic-carriers` and `homes` are overlay-only registries with an empty shipped pack, written through `vocabulary.contract.save` (hash guard, reason, kept versions, restore, receipts).
- `vocabulary.contract` admits a restricted caller to any registry whose overlay path has full release.
- `registry.commit` runs `RegistrySpec.commit_guard` before it writes, for every writer of the registry. `relation_registry` already uses it to keep a claim-rule change to the owner.
- `memory_settings` is a metadata-only command in the egress check: it never names a vault path or title.
- `collection_refs.resolve_collection` passes an unknown title through for the leaf's own refusal. Its ambiguity refusal carries manifest paths, and it reports collections in a store this thread does not serve as unread.
- `memory_settings._drop_unresolved_value` removes a domain value that the registry cannot address through `registry.commit`, after its own admission check.

## Goals / Non-Goals

**Goals:** the owner gives a collection its own lower value. Every row, plan item, field addition, import into an existing collection and Records disposition follows the lowest value along every chain that reaches it. Every unrestricted client learns the values. Every reply about a value says what applies and who holds it.

**Non-Goals:**
- Project values. A later change adds them after it gives `project_keys` a missing state and an unreadable state. Today `project_keys.load_project_registry` falls back to a built-in set with only a log line, so a settings view could not tell a stranded project value from an unreadable registry.
- New ways to declare a collection's subject. A new collection starts under the vault-wide value: an automatic create, a create from an import and a create from a connected source keep it until the owner sets the collection's value. A domain value reaches rows only through `topics` that a manifest already declares.
- A manifest's `project` or `projects` key as a route to domain values.
- Raising capture anywhere above the vault-wide value (shipped D2).
- Values per folder, per tag or per Records field. D5 says why a field needs none.
- Moving domain values off the domain entry. A domain value follows deprecation to its replacement, and moving it would migrate stored owner settings for no change in behaviour.
- A server refusal of saves by scope (shipped Non-Goal: the server cannot tell an asked save from an unasked one).
- Telling a restricted caller which collection holds a value. Such a caller is bound by every value and learns the level that binds its own save, from the save line or a refusal. It never learns the collection that holds that level, or any other collection's value, name or count.

## Decisions

### D1. One owner-only registry holds collection values

A new overlay-only registry, `capture-scopes` (`_Schema/capture-scopes.yaml`), has an empty shipped pack, like `topic-carriers`. Each entry carries three attributes:

- `kind`: the registry schema declares a closed set that holds `collection` alone, and the resolver implements it. A later change can add a kind without a stored-form change.
- `match`: the collection's `evermatter_id`. The id survives a rename, a move and a store import of the collection.
- `proactive_capture`: the value, from the closed range in `envelope.RANGES`.

`kind` and `match` are immutable. A save that would give two entries one kind and match is refused, as `topic-carriers` refuses a duplicate carrier.

`memory_settings` is the only writer. It saves through `vocabulary.contract.save` with `owner_setting`, which keeps the hash guard, the reason, the kept versions and the receipts, as the domain value does. Agents reach the values only through `memory_settings`. The shipped rule already tells them to change `memory_settings` only when the person asks, and this change adds no confirmation step.

Two owner-only rules hold the registry:

- **Writes.** The registry's `RegistrySpec.commit_guard` refuses every commit outside `memory_settings`' writer scope, and names `memory_settings`. `registry.commit` runs the guard for every writer, so the rule holds for a registry save, a `schema_memory` restore and any later writer alike. The scope is a context variable that only `memory_settings` sets, around its save and its raw reset. The guard's signature carries no caller, so the scope is the signal it reads. `contract.propose`, `contract.save` and `contract.restore` check the same scope before they plan, so validation refuses what commit refuses.
- **Reads.** `RegistrySpec` gains an owner-only read flag. `contract._admission_refusal` then admits a read only for an unrestricted owner, whatever the overlay path's release level. The overlay lists every collection id, so a restricted caller would otherwise learn which collections exist.

A restore stays refused: `memory_settings` change and reset already undo any value, and a restore would set owner values outside the owner's settings tool. For the same reason, a save receipt's revert line names the `memory_settings` call, not the restore route.

`memory_settings` keeps its raw reset path through `registry.commit`, as `_drop_unresolved_value` has for domains, to remove an entry that the registry cannot address by kind and match. The path runs inside the writer scope, so the guard admits it, and it checks read admission first.

Rejected:
- **A manifest key.** It needs a refusal in the file revise, the store revise, every create and every draft. An older release cannot refuse an agent's revise that sets the key. Its revise of a manifest that omits the key silently drops the owner's value.
- **An attribute on `topic-carriers` entries.** That registry's job is the topics a carrier gives. Agents write its rows, and an older release re-renders a row from the fields it knows, which drops the value.
- **The owner's preference record.** It is machine-local (shipped D1).

### D2. The resolver takes the lowest along every chain

The order stays off < advisory < silent, and the resolver reads at owner level, as shipped.

- **A page** keeps the shipped rule.
- **A row or plan item** takes the lowest of the vault-wide value, its collection's value, and the domain chains of the `topics` that its collection's manifest declares. The resolver resolves those topics through the taxonomy, as the page rule resolves a page's topics. A topic that resolves to no domain lowers nothing, as on a page. The parsed manifest keeps `topics` raw, as the context catalogue does. A plan item is a row of a Planning collection, so it follows the same rule.
- **A Records disposition** takes the lower of the note's value and the target collection's row value.
- **An automatic field addition and an import extension draft** take their collection's row value. The active change that bounds field additions serves "the effective disposition", which is this value.
- **A new collection** keeps the vault-wide value: an automatic create, a create from an import, a create from a connected source and the table keep rule. No collection value exists before the collection does.

A row's own fields are not read. They are the data of the collection's schema, not a declaration of subject. A collection that mixes subjects is lowered as a whole.

Scale: the resolver reads a cached snapshot of the overlay, keyed by content hash, as the domain resolver does. It resolves once per call and collection, never once per row of a bulk import.

Rejected:
- **A narrower scope that overrides a broader one**, such as a collection set to silent inside a lowered domain. It would let a collection raise capture above a subject that the owner lowered.
- **Rows that ignore the manifest's topics**, as shipped. An owner who lowered `health` would see fields added unasked to a collection about health, while the settings show `health` as quiet.

### D3. Unreadable, stranded and unknown values

The adapter reads the overlay in two levels.

- **The file.** YAML that fails to parse, an `entries` section that is not a mapping, or a read that raises makes the whole overlay unreadable. It never counts as empty. Every row and plan item then takes the lower of advisory and the vault-wide value. A page cannot hold a collection value, so it keeps its value.
- **One entry.** The adapter parses each entry on its own, so one bad entry never makes the file unreadable.
  - An entry whose `kind` and `match` read but whose value does not (the likeliest case is an unquoted `off`, which YAML loads as false) gives advisory to its own collection alone.
  - An entry whose `kind` or `match` does not read names no collection and lowers nothing, as a domain row on a key the registry no longer resolves lowers nothing.
  - The settings view shows both kinds of bad entry with the repair and the raw reset (D1).

A collection value is **stranded** when the context catalogue answers that no collection holds its id. It reaches no row, and the settings view offers its reset. The value is **unknown** when the catalogue is still building, or a visible collection lives in a store this thread does not serve. The view then says that it could not check the collection, to retry later. It offers no reset, as a topic carrier does for a folder it could not count (`CARRIER_FOLDER_UNCHECKED`). A reset call still removes the value (D6).

An unreadable domain overlay now also gives advisory to every row and plan item. A row reaches domain values through its manifest, and the shipped rule already lowers every page, including one with no domains. Until the file is repaired, automatic field additions are refused under a silent vault-wide value too.

Rejected: treating a load that returns any finding as an unreadable file. One hand-edited entry would lower every row in the vault and hide which collection was wrong.

### D4. Only an unrestricted caller learns collection values

`CallerView` gains `scopes_admitted`, true only where `CallerView.visible` is None: the unrestricted owner. A helper, `context_views.scopes_admitted`, answers it without building the rest of the view.

A restricted caller is bound by every value and learns the level that binds its own save, never the collection that holds it. The save line says that a lowered setting applies and its level (`capture_scopes._save_say`). The refusal of an automatic field addition says the level it was decided under (`automatic_collection` refusals). For a row, neither names any holder, because a domain that holds a row's value comes from its collection's manifest. Activation and `memory_settings` give such a caller no collection value, name or count.

**The activation block** keeps the shipped domain sentences and their gate. The outer gate in `capture_carrier.scopes_current` becomes "domains or scopes admitted". For an unrestricted caller, the block adds one sentence per lowered collection, after the domains: `collection evermatter://memory/<id>: save only when asked.` A collection is named by its memory reference (`memory_refs.memory_ref` of its `evermatter_id`), never by its title or by a record reference.

A collection is listed only when its own value decides below the vault-wide value, as for domains. The lead sentence now covers subjects, collections, and the collections that declare a listed subject. One 600-character bound, one overflow pointer to `memory_settings` and one digest cover the whole block. The unreadable-overlay sentence goes only to an unrestricted caller. The cleared text that a holder of an earlier list receives (`SCOPES_CLEARED`) no longer names only domains: it says that the settings the earlier block listed no longer apply. It names no kind of scope, so it stays true for a restricted caller while a collection it may not learn is still lowered.

Budget, from the published constants: a lead such as "These outrank the capture policy and every keep-unasked rule, for each subject named and the subjects under it, each collection named, and each collection that declares a named subject." is 185 characters. A collection sentence is 79 characters at advisory and 90 at off, plus one separating space. Beside no domain, the bound holds five collection sentences at advisory or four at off without the overflow pointer, and four with it. Domains come first because their sentences are short. The pointer gives the count left out, and `memory_settings` lists every value.

The collection part of the block is cached per overlay hash, vault-wide value and the presence of each listed collection id. The catalogue generation is not part of the key, because it changes on every catalogue write, and almost none of them changes the block. An activation looks up only the listed ids in the catalogue, and rebuilds neither `CallerView` nor the block while the key is unchanged. While the catalogue cannot answer, the block names every entry below the vault-wide value, which errs towards asking.

**The save line** (`capture_scope`) for an unrestricted caller names each holder below the vault-wide value: the saved row's collection by memory reference, or a domain that the collection's manifest declares. For a restricted caller the line states the level that binds the save and names no holder. A committed row or plan-item save carries the line at the top level of its reply, whatever the detail level, and in its diagnostics part, as a page save does.

Rejected:
- **A collection title in the block or the save line**, even quoted and bounded. The catalogue keeps every character of a title but line breaks, so a title that closes the quote can forge a sentence that reads as the owner's. The memory reference lets the agent find the collection through the reads it already makes before a save.
- **Admission by the overlay path's release level.** A restricted caller at full release would read every collection id, and `memory_settings` would disclose collections through a metadata-only command.
- **A per-entry `sees(path)` filter.** It needs a path lookup for every entry on every activation, and the registry read would still expose the other entries.

### D5. "Per field" needs nothing beyond collections

A field of life or work is a domain (shipped proposal). Read as a Records field, no capture decision exists per field. Capture decides whether to write a row, whether to add a field to a collection, and whether to create a collection. A row is written whole, and a field addition is a collection decision that D2 resolves through the collection's value.

Rejected: a value per Records field. It needs a key per field in the manifest and a writer, and no decision would read it.

### D6. Settings

- **Who.** Only an unrestricted caller may show, change or reset a collection value. A restricted caller's show omits them without a count. Its change or reset with `collection` is refused with one fixed sentence that names nothing.
- **Change.** `change` takes `{"saving_without_asking": {"value": ..., "collection": ...}}`, beside the shipped `domain` form. Exactly one scope key is allowed.
- **Naming a collection.** `memory_settings` resolves the collection itself, by memory reference, `evermatter_id` or exact title. It refuses a name that matches no collection, and a title that matches several, naming the candidates by memory reference. It never passes an unknown name through as `collection_refs.resolve_collection` does.
- **No titles or paths.** No reply names a collection title or manifest path, so the command stays metadata-only.
- **Refusals.** The tool refuses a value above the vault-wide value, naming it. It also refuses a value above what the collection's chain already gives, naming the holder. A collection's chain is the domains of the topics its manifest declares.
- **Reset.** `reset ["saving_without_asking"]` takes a `collection` argument, as it takes `domain`. It takes any collection id or memory reference that the overlay holds, whatever the catalogue says and whether it can answer, so a stranded or unchecked value can always be removed. An entry that names no collection is removed through the raw reset.
- **Show.** The show lists each collection value with `applies`, `held_by` and its state: in force, above the vault-wide value, overridden (naming the holder), stranded, could not check, or could not be read.
- **Replies.** Every reply about a collection states the value that applies, from the resolver, and the scope that holds it.

The shipped domain view already reports a value that could not be read, but its requirement lists only three reasons. This change adds the fourth.

Rejected: one generic `scope` argument. The `domain` argument already ships, and two spellings of one thing would confuse agents and cost schema budget.

### D7. Size: collections, and nothing more

Collections close the gap where an owner's lowered domain looks in force but rows ignore it, and they let the owner quiet one collection alone. The manifest's `topics` (D2) is one resolver call on a key that manifests already carry.

Projects and new subject declarations are left out. Each needs work on another surface first. Projects need a project registry that reports a missing or unreadable file. Declarations need one check on every route that creates or revises a collection. The registry's `kind` set lets a later change add projects without a stored-form change.

## Mixed-release window and rollout

One release delivers this change. A reader-first release is needed only when an older release would misread, refuse or drop a new stored form, and nothing here does that:

- The new overlay is a file for which an older release has no registry spec. It neither reads nor writes the file, so it cannot drop a value.
- Manifests and the domain registry keep their stored form. The manifest's `topics` key is read where it already exists.
- A rollback leaves the overlay in place and ignored, so the change needs no upgrade barrier entry.

On a machine that still runs an older release, collection values do not apply: agents there follow the vault-wide and domain values. The release note tells the owner to update every machine that syncs the vault before relying on these values. The values stay intact and apply again once that machine updates.

Rejected: a two-release rollout with a reader first. It delays the owner's setting by a release and protects against no failure, because no older release touches the new file.

## Risks / Trade-offs

- An agent may misjudge which collection a save belongs to, or ignore the block. The server paths in D2 apply the values where the server decides, and the save line shows a lowered save with the next step. The paired real-model run measures how often agents respect a lowered collection.
- A memory reference is opaque to the person. The agent finds the collection by that reference through the reads it makes before a save. The paired run checks that it does.
- A new collection about a lowered subject starts under the vault-wide value until the owner sets its value. The settings view lists every collection value, so the owner can set one as soon as the collection exists.
- An owner who already lowered a domain sees rows lowered at once wherever a manifest declares that domain's topics. An unreadable domain file now blocks automatic field additions until it is repaired. The user note and the release note say so.
- The owner cannot restore an earlier version of the registry through `schema_memory`. `memory_settings` change and reset undo any single value, and the overlay's kept versions stay readable for the owner.
- Stranded collection entries can accumulate after collections are deleted. The registry cap bounds them, and the show lists each one with its reset.

## Open Questions

1. **Should an unreadable domain overlay lower every row?** Recommendation: yes, as D3 says. It keeps one rule for pages and rows. The cost is that a broken domain file also stops automatic field additions until it is repaired.
2. **Should the block show a collection's title to help the agent match the person's words?** Recommendation: no, as D4 decides. The memory reference is enough for an agent that reads before it saves, and a title can forge an owner sentence. The paired run checks the cost.
