## Context

The shipped `capture-scopes` capability gives a domain its own `proactive_capture` value. The value sits on the domain's registry entry, only lowers the vault-wide value, and the lowest value along every chain wins. `capture_scopes.value_for_page` resolves a page through its domains: its topics, plus each of its projects' declared and carried domains. A row or plan item takes the vault-wide value.

Today the collection paths read these values:

- `automatic_collection.require_bounds` checks an automatic create under the vault-wide value. Its key allowlist refuses `topics`, `project` and `projects`.
- `automatic_collection.require_field_bounds` checks an automatic field addition under the vault-wide value. It holds the parsed manifest.
- `records_disposition.disposition` files a note's recurring items under the note's value (`value_for_page`), not the target collection's.
- `table_calls.keep_rule` and `import_draft._capture` decide under the vault-wide value before any collection exists. `import_draft.extension` drafts a revise of an existing collection, also under the vault-wide value.

Plan items read no capture value.

Facts that the decisions rest on:

- `structured_collections._manifest_from_frontmatter` ignores unknown top-level manifest keys. Nested blocks such as `capture` refuse unknown keys.
- The context catalogue already stores a collection manifest's `topics` and `projects` as raw declarations. Its `_title` removes wikilinks and collapses whitespace in a title, and keeps every other character.
- A topic carrier's `topics` are domain keys, which `topic_carriers._topic_findings` resolves through the taxonomy (`vocabulary_resolution.resolve_topics`). The `vocabulary-topics` registry is another thing: it holds ties between entries of other registries and domains.
- `project_keys.load_project_registry` falls back to a built-in set, with only a log line, when `project-keys.yaml` is missing or cannot be read. Its callers cannot tell the fallback from the owner's registry.
- `import_draft` drafts an import's create under the vault-wide value and marks it `automatic` when that value is silent.
- `project-keys.yaml` has only append writers (`plan_project_keys`, `register_project_key`), with a hash guard and no history or reason.
- `topic-carriers` and `homes` are overlay-only registries with an empty shipped pack, written through `vocabulary.contract.save` (hash guard, reason, kept versions, restore, receipts).
- `vocabulary.contract` admits a restricted caller to any registry whose overlay path has full release. `project_keys.registry_admitted` does the same for the project registry.
- `memory_settings` is a metadata-only command in the egress check: it never names a vault path or title.
- `collection_refs.resolve_collection` passes an unknown title through for the leaf's own refusal. Its ambiguity refusal carries manifest paths, and it reports collections in a store this thread does not serve as unread.
- `memory_settings._drop_unresolved_value` removes a domain value that the registry cannot address through `registry.commit`, after its own admission check.
- `registry.commit` runs `RegistrySpec.commit_guard` before it writes, for every writer of the registry. `relation_registry` already uses it to keep a claim-rule change to the owner.

## Goals / Non-Goals

**Goals:** the owner gives a project or a collection its own lower value. Every row, plan item, automatic create and page follows the lowest value along every chain that reaches it. Every unrestricted client learns the values. Every reply about a value says what applies and who holds it.

**Non-Goals:**
- Raising capture anywhere above the vault-wide value (shipped D2).
- Values per folder, per tag or per Records field. D5 says why a field needs none.
- Moving domain values off the domain entry. A domain value follows deprecation to its replacement, and moving it would migrate stored owner settings for no change in behaviour.
- A server refusal of saves by scope (shipped Non-Goal: the server cannot tell an asked save from an unasked one).
- Telling a restricted caller which project or collection holds a value. Such a caller is bound by every value and learns the level that binds its own save, from the save line or a refusal. It never learns the project or collection that holds that level, or any other scope's value, name or count.

## Decisions

### D1. One owner-only registry holds project and collection values

A new overlay-only registry, `capture-scopes` (`_Schema/capture-scopes.yaml`), has an empty shipped pack, like `topic-carriers`. Each entry carries three attributes:

- `kind`: `project` or `collection`. The registry schema declares this closed set, and the resolver implements each kind.
- `match`: the project key, or the collection's `evermatter_id`. The id survives a rename, a move and a store import of the collection.
- `proactive_capture`: the value, from the closed range in `envelope.RANGES`.

`kind` and `match` are immutable. A save that would give two entries one kind and match is refused, as `topic-carriers` refuses a duplicate carrier.

`memory_settings` is the only writer. It saves through `vocabulary.contract.save` with `owner_setting`, which keeps the hash guard, the reason, the kept versions and the receipts, as the domain value does. Agents reach the values only through `memory_settings`. The shipped rule already tells them to change `memory_settings` only when the person asks, and this change adds no confirmation step.

Two owner-only rules hold the registry:

- **Writes.** The registry's `RegistrySpec.commit_guard` refuses every commit outside `memory_settings`' writer scope, and names `memory_settings`. `registry.commit` runs the guard for every writer, so the rule holds for a registry save, a `schema_memory` restore and any later writer alike. The scope is a context variable that only `memory_settings` sets, around its save and its raw reset. The guard's signature carries no caller, so the scope is the signal it reads. `contract.propose`, `contract.save` and `contract.restore` check the same scope before they plan, so validation refuses what commit refuses.
- **Reads.** `RegistrySpec` gains an owner-only read flag. `contract._admission_refusal` then admits a read only for an unrestricted owner, whatever the overlay path's release level. The overlay lists every collection id, so a restricted caller would otherwise learn which collections exist.

A restore stays refused: `memory_settings` change and reset already undo any value, and a restore would set owner values outside the owner's settings tool. For the same reason, a save receipt's revert line names the `memory_settings` call, not the restore route.

`memory_settings` keeps its raw reset path through `registry.commit`, as `_drop_unresolved_value` has for domains, to remove an entry that the registry cannot address by kind and match. The path runs inside the writer scope, so the guard admits it, and it checks read admission first.

Rejected:
- **A manifest key and a `project-keys.yaml` key**, as the shipped Non-Goals sketched. The collection key needs a refusal in the file revise, the store revise, every create and every draft. The project key needs a node-preserving editor and a history for a file that has only an append writer. An older release cannot refuse an agent's revise that sets the manifest key. Its revise of a manifest that omits the key silently drops the owner's value.
- **An attribute on `topic-carriers` entries.** That registry's job is the topics a carrier gives. Agents write its rows, and an older release re-renders a row from the fields it knows, which drops the value.
- **The owner's preference record.** It is machine-local (shipped D1).

### D2. The resolver takes the lowest along every chain

The order stays off < advisory < silent, and the resolver reads at owner level, as shipped.

- **A page** takes the lowest of the vault-wide value, the domain chains of its domains (the shipped page-domain rule), and the value of each project it names (`project_membership.all_projects`).
- **A row or plan item** takes the lowest of the vault-wide value, its collection's value, and the value that its collection's manifest takes as a page. That last value comes from the manifest's own `topics`, `project` and `projects` keys, read by the page rule above. The parsed manifest keeps these keys raw, as the context catalogue does. A plan item is a row of a Planning collection, so it follows the same rule.
- **A Records disposition** takes the lower of the note's value and the target collection's row value.
- **A workflow contract** takes the lowest of the vault-wide value, its context domain's chain, its context project's value, and the chains of that project's declared and carried domains.
- **An automatic create**, including the create that an import draft proposes, takes the value that its manifest takes as a page from the topics and projects it declares (D8). With no declaration that is the vault-wide value.
- **The table keep rule** takes the vault-wide value, because no collection and no declaration exist yet. Its yield sentence still points the agent at the block.
- **An automatic field addition and an import extension draft** take their collection's row value. The active change that bounds field additions serves "the effective disposition", which is this value.

A row's own fields are not read. They are the data of the collection's schema, not a declaration of subject. A collection that mixes subjects is lowered as a whole.

A project value applies wherever a page or context names its key, even when the project registry no longer holds the key, because lowering is the safe direction. A collection value applies to every row of its collection.

Scale: the resolver reads cached snapshots of the overlay and the project registry, keyed by content hash, as the domain resolver does. It resolves once per call and collection, never once per row of a bulk import.

Rejected:
- **A narrower scope that overrides a broader one**, such as a collection set to silent inside a lowered domain. It would let a collection or project raise capture above a subject that the owner lowered.
- **Rows that ignore the manifest's subject**, as shipped. An owner who lowered `health` would see fields added unasked to a collection about health, while the settings show `health` as quiet.

### D3. Unreadable, stranded and unknown values

The adapter reads the overlay in two levels.

- **The file.** YAML that fails to parse, an `entries` section that is not a mapping, or a read that raises makes the whole overlay unreadable. It never counts as empty. Every scope the overlay could hold then takes the lower of advisory and the vault-wide value: every row and plan item, every automatic create, and every page or context that names a project. A page that names no project cannot hold a project or collection value, so it keeps its value.
- **One entry.** The adapter parses each entry on its own, so one bad entry never makes the file unreadable.
  - An entry whose `kind` and `match` read but whose value does not (the likeliest case is an unquoted `off`, which YAML loads as false) gives advisory to its own scope alone.
  - An entry whose `kind` or `match` does not read names no scope and lowers nothing, as a domain row on a key the registry no longer resolves lowers nothing.
  - The settings view shows both kinds of bad entry with the repair and the raw reset (D1).

A collection value is **stranded** when the context catalogue answers that no collection holds its id. It reaches no row, and the settings view offers its reset. The value is **unknown** when the catalogue is still building, or a visible collection lives in a store this thread does not serve. The view then says that it could not check the collection, to retry later, and offers no reset, as a topic carrier does for a folder it could not count (`CARRIER_FOLDER_UNCHECKED`).

A project value has the same unknown state. `project_keys` reports a missing `project-keys.yaml` and one that cannot be read, each as its own state, beside the built-in set it still returns. The file cannot be read when the read raises, its bytes do not decode or parse, or it has no `projects` mapping. A missing file counts as could-not-check whenever the overlay holds a project value. `change` sets a project value only on a key that the file itself holds (D6), so any project value proves that the file existed. When the overlay holds no project value, a missing file keeps the built-in set, as today, because a new vault has none. While the file cannot be read, or is missing beside a project value, the settings view says that it could not check the project. It offers no stranded state and no reset for it. A `change` with a `project` is refused with the repair. A `reset` that names the key still removes the value (D6). The value itself still applies wherever a page names the key.

An unreadable domain overlay now also gives advisory to every row, plan item and automatic create. A row reaches domain values through its manifest, and the shipped rule already lowers every page, including one with no domains. Until the file is repaired, automatic creates and automatic field additions are refused under a silent vault-wide value too.

Rejected: treating a load that returns any finding as an unreadable file. One hand-edited entry would lower every row in the vault and hide which scope was wrong.

### D4. Only an unrestricted caller learns project and collection values

`CallerView` gains `scopes_admitted`, true only where `CallerView.visible` is None: the unrestricted owner. A helper, `context_views.scopes_admitted`, answers it without building the rest of the view.

A restricted caller is bound by every value and learns the level that binds its own save, never the project or collection that holds it. The save line says that a lowered setting applies and its level (`capture_scopes._save_say`). The refusal of an automatic create or field addition says the level it was decided under (`automatic_collection` refusals). Neither names a project or a collection. For a row, neither names any scope, because a domain that holds a row's value comes from its collection's manifest. A page's domain holders still follow the shipped rule. Activation and `memory_settings` give such a caller no project or collection value, name or count. A refused declaration gives it the route that registers a key, and no key from a registry its view does not admit (D8).

**The activation block** keeps the shipped domain sentences and their gate. The outer gate in `capture_carrier.scopes_current` becomes "domains or scopes admitted". For an unrestricted caller, the block adds one sentence per lowered project and collection, after the domains:

- `project client-x: ask first.` A project key is a registry slug, so it carries no prose.
- `collection evermatter://memory/<id>: save only when asked.` A collection is named by its memory reference (`memory_refs.memory_ref` of its `evermatter_id`), never by its title or by a record reference.

A scope is listed only when its own value decides below the vault-wide value, as for domains. The lead sentence now covers subjects, projects, collections, and the collections that declare a listed subject. One 600-character bound, one overflow pointer to `memory_settings` and one digest cover the whole block. The unreadable-overlay sentence goes only to an unrestricted caller. The cleared text that a holder of an earlier list receives (`SCOPES_CLEARED`) no longer names only domains: it says that the settings the earlier block listed no longer apply. It names no kind of scope, so it stays true for a restricted caller while a project or collection it may not learn is still lowered.

Budget, from the published constants: the lead grows to about 170 characters. A collection sentence is 79 characters at advisory and 90 at off, plus one separating space. Beside no domain or project, the bound holds four collection sentences at off, or five at advisory, without the overflow pointer. With the pointer it holds four. Domains and projects come first because their sentences are short. The pointer gives the count left out, and `memory_settings` lists every value.

The collection part of the block is cached per overlay hash, vault-wide value and the presence of each listed collection id. The catalogue generation is not part of the key, because it changes on every catalogue write, and almost none of them changes the block. An activation looks up only the listed ids in the catalogue, and rebuilds neither `CallerView` nor the block while the key is unchanged. While the catalogue cannot answer, the block names every entry below the vault-wide value, which errs towards asking.

**The save line** (`capture_scope`) for an unrestricted caller names each holder below the vault-wide value: a domain, a project key, the saved row's collection by memory reference, or a domain or project that the collection's manifest declares. For a restricted caller the line states the level that binds the save and names no project or collection, as the paragraph on restricted callers above says. A committed row or plan-item save carries the line at the top level of its reply, whatever the detail level, and in its diagnostics part, as a page save does.

Rejected:
- **A collection title in the block or the save line**, even quoted and bounded. The catalogue keeps every character of a title but line breaks, so a title that closes the quote can forge a sentence that reads as the owner's. The memory reference lets the agent find the collection through the reads it already makes before a save.
- **Admission by the overlay path's release level.** A restricted caller at full release would read every collection id, and `memory_settings` would disclose collections through a metadata-only command.
- **A per-entry `sees(path)` filter.** It needs a path lookup for every entry on every activation, and the registry read would still expose the other entries.

### D5. "Per field" needs nothing beyond collections

A field of life or work is a domain (shipped proposal). Read as a Records field, no capture decision exists per field. Capture decides whether to write a row, whether to add a field to a collection, and whether to create a collection. A row is written whole, and a field addition is a collection decision that D2 resolves through the collection's value.

Rejected: a value per Records field. It needs a key per field in the manifest and a writer, and no decision would read it.

### D6. Settings

- **Who.** Only an unrestricted caller may show, change or reset a project or collection value. A restricted caller's show omits them without a count. Its change or reset with `project` or `collection` is refused with one fixed sentence that names nothing.
- **Change.** `change` takes `{"saving_without_asking": {"value": ..., "project": ...}}` or `{"value": ..., "collection": ...}`, beside the shipped `domain` form. Exactly one scope key is allowed.
- **Naming a project.** `change` requires a key that `project-keys.yaml` itself holds, in a file that can be read; the built-in set does not count. A miss names the closest keys, which this unrestricted caller may read. A missing or unreadable file refuses the `change` with the repair (D3).
- **Naming a collection.** `memory_settings` resolves the collection itself, by memory reference, `evermatter_id` or exact title. It refuses a name that matches no collection, and a title that matches several, naming the candidates by memory reference. It never passes an unknown name through as `collection_refs.resolve_collection` does.
- **No titles or paths.** No reply names a collection title or manifest path, so the command stays metadata-only.
- **Refusals.** The tool refuses a value above the vault-wide value, naming it. It also refuses a value above what the scope's own chain already gives, naming the holder. A project's chain is its declared and carried domains. A collection's chain is the topics and projects its manifest declares.
- **Reset.** `reset ["saving_without_asking"]` takes a `project` or `collection` argument, as it takes `domain`. `reset` takes any project key or collection id that the overlay holds, whatever the project registry and the catalogue say and whether they can be read. A stranded, unchecked or unregistered value can always be removed. A collection reset also takes the collection's memory reference. An entry that names no scope is removed through the raw reset.
- **Show.** The show lists each project and collection value with `applies`, `held_by` and its state: in force, above the vault-wide value, overridden (naming the holder), stranded, unknown, or could not be read.
- **Replies.** Every reply about a scope states the value that applies, from the resolver, and the scope that holds it.

The shipped domain view already reports a value that could not be read, but its requirement lists only three reasons. This change adds the fourth.

Rejected: one generic `scope` argument. The `domain` argument already ships, and two spellings of one thing would confuse agents and cost schema budget.

### D7. Size: projects and collections both, and nothing more

Neither kind alone delivers the goal:

- **Projects alone** leave every row write on the vault-wide value: automatic field additions, imports and automatic creates.
- **Collections alone** leave a project quiet only through its declared domains, which also lowers every other page in those domains.

The manifest's subject (D2) and the automatic create's declaration (D8) are each one resolver call. Together they close the gap where an owner's lowered domain looks in force but rows ignore it. Folder and tag values are not added: nothing asks for them. The registry's kind set can grow later without a stored-form change.

### D8. An automatic create declares its subject, and every collection write checks it

An automatic create may now declare `topics` and `project` or `projects` beside the minimal manifest's keys. A confirmed create and a manifest revise could already carry them. Every route that creates or revises a collection manifest checks them:

1. `records.create` and `plans.create`, with or without `automatic: true`, and `records.validate` and `plans.validate` in create mode.
2. `add_record`'s `new_collection`.
3. An import preview without a collection. Its `import_request` takes the declarations, and `import_draft` renders them into the drafted manifest. The create call that it drafts is route 1.
4. A manifest revise: `records.revise`, `plans.revise`, their validate actions in revision mode, and a file revise of a manifest page.

One shared check serves every route. It runs when the route validates the call and again at commit, so validation refuses every declaration that commit refuses. A topic is a domain key: the check resolves it through the domain taxonomy, as `topic_carriers._topic_findings` does. A project key must be one that the project registry holds. While `project-keys.yaml` cannot be read, a declared project is refused with the repair. A missing file leaves the built-in set as the registry for declarations, as today. A revise checks only a value that it adds or changes. A declaration that the manifest already held is kept and named in a finding, so an unrelated edit is not blocked. No new declaration can silently lower nothing.

The refusal always names the route that registers a key: the domains registry for a topic, `register_project_key` for a project. It names the closest keys only from a registry that the caller's view admits (`CallerView.domains_admitted`, `projects_admitted`). A caller whose view does not admit that registry gets the route alone, so a refusal never lists keys that its caller may not read.

The server then decides an automatic create under the value that its declarations give by the page rule. An import draft marks its create `automatic` only when that value is silent; otherwise the draft tells the agent to ask. The served text for `new_collection`, the import preview and the keep rule's yield sentence tell the agent to declare the subject the rows belong to.

An automatic create that declares nothing keeps the vault-wide value. An agent that creates a collection about health without declaring `health` creates it under the vault-wide value, even when `health` is lowered. Rows added after that, and fields added to it, follow the collection's value, which is still the vault-wide value until someone declares the topic or the owner lowers the collection.

The automatic create's bounds live in the active change `capture-structured-work-automatically`, whose key allowlist does not list these keys. This change adds them through its own `records` requirement. Whichever of the two changes archives second reconciles the key list in the bounds requirement.

Rejected: inferring the subject from the collection's title or fields. That is a word match on meaning, which the vocabulary rules forbid; the agent that names the row's subject is the judge.

## Mixed-release window and rollout

One release delivers this change. A reader-first release is needed only when an older release would misread, refuse or drop a new stored form, and nothing here does that:

- The new overlay is a file for which an older release has no registry spec. It neither reads nor writes the file, so it cannot drop a value.
- Manifests, `project-keys.yaml` and the domain registry keep their stored form. The manifest's `topics`, `project` and `projects` keys are read where they already exist. An older release reads an automatic manifest that declares them, because it ignores unknown top-level keys.
- A rollback leaves the overlay in place and ignored, so the change needs no upgrade barrier entry.

On a machine that still runs an older release, project and collection values do not apply: agents there follow the vault-wide and domain values. The release note tells the owner to update every machine that syncs the vault before relying on these values. The values stay intact and apply again once that machine updates.

Rejected: a two-release rollout with a reader first. It delays the owner's setting by a release and protects against no failure, because no older release touches the new file.

## Risks / Trade-offs

- An agent may misjudge which collection or project a save belongs to, skip the declaration on an automatic create, or ignore the block. The server paths in D2 apply the values where the server decides, and the save line shows a lowered save with the next step. The paired real-model run measures how often agents respect a lowered project and collection, and how often they declare a subject.
- A memory reference is opaque to the person. The agent finds the collection by that reference through the reads it makes before a save. The paired run checks that it does.
- An owner who already lowered a domain sees rows lowered at once wherever a manifest declares that domain's topics. An automatic create that declares a lowered domain now asks first. An unreadable domain file now blocks automatic creates and field additions until it is repaired. The user note and the release note say so.
- A collection create or manifest revise that adds an unknown topic or project key is now refused, where it was accepted before. The refusal names the route that registers the key.
- The owner cannot restore an earlier version of the registry through `schema_memory`. `memory_settings` change and reset undo any single value, and the overlay's kept versions stay readable for the owner.
- Stranded collection entries can accumulate after collections are deleted. The registry cap bounds them, and the show lists each one with its reset.

## Open Questions

1. **Should a project value keep applying after the project registry drops its key?** Recommendation: yes, as D2 says. Lowering is the safe direction, and the settings view marks the key and offers the reset. The alternative is to treat the value as stranded, as a deleted collection's value is.
2. **Should an unreadable domain overlay lower every row?** Recommendation: yes, as D3 says. It keeps one rule for pages and rows. The cost is that a broken domain file also stops automatic field additions and automatic creates until it is repaired.
3. **Should the block show a collection's title to help the agent match the person's words?** Recommendation: no, as D4 now decides. The memory reference is enough for an agent that reads before it saves, and a title can forge an owner sentence. The paired run checks the cost.
