## Context

The shipped `capture-scopes` capability gives a domain its own `proactive_capture` value. The value sits on the domain's registry entry, only lowers the vault-wide value, and the lowest value along every chain wins. `capture_scopes.value_for_page` resolves a page through its domains: its topics, plus each of its projects' declared and carried domains. A row or plan item takes the vault-wide value.

Today the collection paths read only the vault-wide value (`envelope.active()`):

- `automatic_collection.require_bounds` checks an automatic create. The collection may have no id yet.
- `automatic_collection.require_field_bounds` checks an automatic field addition. It holds the parsed manifest.
- `records_disposition.disposition` files a note's recurring items into a collection. It caps by the note's value (`value_for_page`) but not by the target collection's.
- `table_calls.keep_rule` and `import_draft._capture` decide before any collection exists. `import_draft.extension` drafts a revise of an existing collection but also reads the vault-wide value.

Plan items read no capture value.

Facts that the decisions rest on:

- `structured_collections._manifest_from_frontmatter` ignores unknown top-level manifest keys. Nested blocks such as `capture` refuse unknown keys.
- The context catalogue already stores a collection manifest's `topics` and `projects` as raw declarations.
- `project-keys.yaml` has only append writers (`plan_project_keys`, `register_project_key`), with a hash guard and no history or reason.
- `topic-carriers` and `homes` are overlay-only registries with an empty shipped pack. They are written through `vocabulary.contract.save` (hash guard, reason, kept versions, restore, receipts).
- `RegistrySpec.owner_attributes` already refuses an agent's save of an owner attribute.
- `CallerView` has `domains_admitted`, `projects_admitted` and `carriers_admitted`. A restricted caller reads the project registry only at full release. `CallerView.sees(path)` filters collections by path.

## Goals / Non-Goals

**Goals:** the owner gives a project or a collection its own lower value. Every row, plan item and page follows the lowest value along every chain that reaches it. Every client learns the values that its caller may see. Every reply about a value says what applies and who holds it.

**Non-Goals:**
- Raising capture anywhere above the vault-wide value (shipped D2).
- Values per folder, per tag or per Records field. D5 says why a field needs none.
- Moving domain values off the domain entry. A domain value follows deprecation to its replacement, and moving it would migrate stored owner settings for no change in behaviour.
- A server refusal of saves by scope (shipped Non-Goal: the server cannot tell an asked save from an unasked one).

## Decisions

### D1. One owner-only registry holds project and collection values

A new overlay-only registry, `capture-scopes` (`_Schema/capture-scopes.yaml`), has an empty shipped pack, like `topic-carriers` and `homes`. Each entry carries three attributes:

- `kind`: `project` or `collection`. The registry schema declares this closed set, and the resolver implements each kind.
- `match`: the project key, or the collection's `evermatter_id`. The id survives a rename, a move and a store import of the collection.
- `proactive_capture`: the value, from the closed range in `envelope.RANGES`.

`kind` and `match` are immutable, and one entry exists per kind and match. `memory_settings` is the only writer. It saves through `vocabulary.contract.save` with `owner_setting`, which keeps the hash guard, the reason, the kept versions and the receipts, as the domain value does. `RegistrySpec` gains an owner-only flag. With it set, `contract.save` refuses every save that does not carry `owner_setting`, whatever the delta changes, and names `memory_settings`. An agent therefore cannot set, change or remove a value. A restore stays available as the repair, as for the domain registry, and its receipt names each scope whose value it sets, changes or drops.

Rejected:
- **A manifest key and a `project-keys.yaml` key**, as the shipped Non-Goals sketched. The collection key needs a refusal in the file revise, the store revise, every create and every draft. The project key needs a node-preserving editor and a history for a file that has only an append writer. An older release cannot refuse an agent's revise that sets the manifest key. Its revise of a manifest that omits the key silently drops the owner's value. Listing the values for activation needs a catalogue column over every manifest.
- **An attribute on `topic-carriers` entries.** That registry's job is the topics a carrier gives. Agents write its rows, and an older release re-renders a row from the fields it knows, which drops the value. A project with no topics would need an empty carrier to hold a value.
- **The owner's preference record.** It is machine-local (shipped D1).

### D2. The resolver takes the lowest along every chain

The order stays off < advisory < silent, and the resolver reads at owner level, as shipped.

- **A page** takes the lowest of the vault-wide value, the domain chains of its domains (the shipped page-domain rule), and the value of each project it names (`project_membership.all_projects`).
- **A row or plan item** takes the lowest of the vault-wide value, its collection's value, and the value that its collection's manifest takes as a page. That last value comes from the manifest's own `topics`, `project` and `projects` keys, read by the page rule above. The parsed manifest keeps these keys raw, as the context catalogue does. A plan item is a row of a Planning collection, so it follows the same rule.
- **A Records disposition** takes the lower of the note's value and the target collection's row value.
- **A workflow contract** takes the lowest of the vault-wide value, its context domain's chain, its context project's value, and the chains of that project's declared and carried domains.
- **Before a collection exists**, the vault-wide value decides: an automatic create, the table keep rule and a create draft. An automatic manifest cannot declare topics or projects, and nothing can hold a value for a collection that does not exist yet. The keep rule's yield sentence still points the agent at the block.
- **An automatic field addition and an import extension draft** take their collection's row value. The active change that bounds field additions serves "the effective disposition", which is this value.

A row's own fields are not read. They are the data of the collection's schema, not a declaration of subject. A collection that mixes subjects is lowered as a whole.

A project value applies wherever a page or context names its key, even when the project registry no longer holds the key, because lowering is the safe direction. The settings view marks such a key. A collection value on an id that no collection holds reaches no row. The settings view shows it as stranded and offers a reset.

The unreadable rules follow the shipped ones, narrowed to what the overlay can reach:

- An overlay that fails to parse counts as unreadable, never as empty. So does a registry load that returns findings, or a read that raises.
- An unreadable overlay gives the lower of advisory and the vault-wide value to every row and plan item and to every page or context that names a project. A page that names no project cannot hold a project or collection value, so it keeps its value.
- An entry whose value cannot be read stands in as advisory for its scope alone. The likeliest case is an unquoted `off`, which YAML loads as false.
- An unreadable domain overlay now also gives advisory to every row and plan item. A row reaches domain values through its manifest, and the shipped rule already lowers every page, including one with no domains.

Scale: the resolver reads cached snapshots of the overlay and the project registry, as the domain resolver does. It resolves once per call and collection, never once per row of a bulk import.

Rejected:
- **A narrower scope that overrides a broader one**, such as a collection set to silent inside a lowered domain. It would let a collection or project raise capture above a subject that the owner lowered.
- **Rows that ignore the manifest's subject**, as shipped. An owner who lowered `health` would see rows saved unasked into a collection about health, while the settings show `health` as quiet.

### D3. A value reaches only callers that may see its scope

`CallerView` gains `scopes_admitted`: the caller may read the `capture-scopes` overlay. Like the project registry, the overlay is admitted only at full release. The overlay lists every collection id, so admitting it to a restricted caller would disclose collections that the caller cannot see.

**The activation block** keeps the shipped domain sentences and their gate. It adds sentences for lowered projects and collections, ordered domains, then projects, then collections:

- `project client-x: ask first.` when `scopes_admitted` and `projects_admitted` hold. A project key is a registry slug, so it carries no prose.
- `collection "Reading list" (<record ref>): ask first.` when `scopes_admitted` holds and the caller sees the manifest's path. The ref is stable and no agent can rewrite it. The title comes from the context catalogue as quoted data: one line, without line-breaking or control characters, and cut to 60 characters. A collection that the catalogue does not hold is named by its ref alone.

A scope is listed only when its own value decides below the vault-wide value, as for domains. The lead sentence also covers the projects and collections that declare a lowered subject. One 600-character bound, one overflow pointer to `memory_settings` and one digest cover the whole block. An unreadable overlay adds one sentence, for a caller with `scopes_admitted`: project and collection settings could not be read, so ask before saving into a project or collection unasked, and the repair. It never serves the cleared marker.

**The save line** (`capture_scope`) names each holder below the vault-wide value, as far as the caller's view admits it:

- a domain, under the shipped rules;
- a project key, under `scopes_admitted` and `projects_admitted`;
- "this collection" for the collection that the save wrote, under `scopes_admitted`;
- a domain or project that the collection's manifest declares, under `scopes_admitted` and that domain's or project's registry admission.

Otherwise the line says only that a lowered setting applies. A committed row or plan-item save carries the line at the top level of its reply, whatever the detail level, and in its diagnostics part, as a page save does. The producer keeps the bounds.

Rejected:
- **A collection named by its ref alone.** The agent could not tell from the person's words which collection is lowered before it saves, which is when the block matters.
- **The title verbatim.** An agent's confirmed revise can set a multi-line title, which would reach every client inside a block that claims the owner's authority.
- **A per-entry `sees(path)` filter for a restricted caller.** The caller could still read the overlay's other entries through the registry. Full release keeps one rule for the block, the save line and the registry read.

### D4. The hook's header names what the block now holds

The hook renders the block unchanged within its bound. Its header now says that the owner set each value, that the names are registry keys or record references, and that a quoted title is the collection's own name. An older hook renders the block under its older header, which calls every name a registry key. The block's own sentences label each collection, so an agent still reads the title as a name.

### D5. "Per field" needs nothing beyond collections

A field of life or work is a domain (shipped proposal). Read as a Records field, no capture decision exists per field. Capture decides whether to write a row, whether to add a field to a collection, and whether to create a collection. A row is written whole, and a field addition is a collection decision that D2 resolves through the collection's value.

Rejected: a value per Records field. It needs a key per field in the manifest and a writer, and no decision would read it.

### D6. Settings

- **Change.** `change` takes `{"saving_without_asking": {"value": ..., "project": ...}}` or `{"value": ..., "collection": ...}`, beside the shipped `domain` form. Exactly one scope key is allowed.
- **Validation.** A project must be a key that the project registry holds; a miss names the closest keys. A collection is named by title, manifest path, id or ref, resolved by `collection_refs.resolve_collection`. A collection that the caller cannot see answers as one that does not exist, and an ambiguous title names the candidates.
- **Admission first.** The tool checks `scopes_admitted` before it resolves a name, so a refusal never tells a restricted caller whether a collection exists.
- **Refusals.** The tool refuses a value above the vault-wide value, naming it. It also refuses a value above what the scope's own chain already gives, naming the holder. A project's chain is its declared and carried domains. A collection's chain is the topics and projects its manifest declares.
- **Reset.** `reset ["saving_without_asking"]` takes a `project` or `collection` argument, as it takes `domain`. Reset stays allowed on a stranded value and on a value that could not be read.
- **Show.** The show lists each project and collection value with `applies`, `held_by` and its state: in force, above the vault-wide value, overridden (naming the holder), stranded, or could not be read. A collection is shown by title and ref.
- **Replies.** Every reply about a scope states the value that applies, from the resolver, and the scope that holds it.

The shipped domain view already reports a value that could not be read, but its requirement lists only three reasons. This change adds the fourth.

Rejected: one generic `scope` argument. The `domain` argument already ships, and two spellings of one thing would confuse agents and cost schema budget.

### D7. Size: projects and collections both, and nothing more

Neither kind alone delivers the goal:

- **Projects alone** leave every row write on the vault-wide value. Rows are where most unasked writes happen: filed recurring items, automatic field additions and imports.
- **Collections alone** leave a project quiet only through its declared domains, which also lowers every other page in those domains.

The manifest's subject (D2) is one resolver call, and it closes the gap where an owner's lowered domain looks in force but rows ignore it. Folder and tag values are not added: nothing asks for them. The registry's kind set can grow later without a stored-form change.

## Mixed-release window and rollout

One release delivers this change. A reader-first release is needed only when an older release would misread, refuse or drop a new stored form, and nothing here does that:

- The new overlay is a file for which an older release has no registry spec. It neither reads nor writes the file, so it cannot drop a value.
- Manifests, `project-keys.yaml` and the domain registry keep their stored form. The manifest's `topics`, `project` and `projects` keys are read where they already exist.
- A rollback leaves the overlay in place and ignored, so the change needs no upgrade barrier entry.

On a machine that still runs an older release, project and collection values do not apply: agents there follow the vault-wide and domain values. The release note tells the owner to update every machine that syncs the vault before relying on these values. The values stay intact and apply again once that machine updates.

Rejected: a two-release rollout with a reader first. It delays the owner's setting by a release and protects against no failure, because no older release touches the new file.

## Risks / Trade-offs

- An agent may misjudge which collection or project a save belongs to, or ignore the block. The server paths in D2 apply the values where the server decides, and the save line shows a lowered save with the next step. The real-model proof measures how often agents respect a lowered project and collection.
- A collection title is agent-written text inside the block. It is bounded to one quoted line, and the header and the sentence label it as the collection's name. The real-model proof includes a hostile title.
- A restore of the registry can drop an owner value. The receipt names it, as for domain values.
- Stranded collection entries can accumulate after collections are deleted. The registry cap bounds them, and the show lists each one with its reset.
