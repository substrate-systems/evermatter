# Design

## Context

Every part that a domain system needs already exists as vault-owned content:

- A Records collection manifest declares fields, a natural key, saved `views:`, `title_lookup` and `capture.method`. A `references` declaration names its target by collection identity (`format: uuid` in the manifest schema). Create refuses a target that does not exist yet, whose natural key is not one field typed `string`, `date` or `datetime`, or that is derived (`collection_store/reference_declarations.py`).
- A vault skill is any `SKILL.md` page with a `name` and a `description`, anywhere in managed knowledge except Sources and Evidence (`vault_skills.is_skill_file`). A status whose registry class is not `live` switches it off (`vault_skills.switched_off`).
- Vocabulary registries take a vault overlay under `_Schema/`, changed through a delta grammar of `upsert`, `alias`, `deprecate` and `remove` (`vocabulary/registry.py`).
- `records.create` creates a collection only when its manifest path is absent. `records.revise` publishes a guarded revision against `expected_manifest_hash` and `expected_container_hash`. It revalidates every existing row, and refuses a change of storage, schema version or natural key (`IMMUTABLE_COLLECTION_REPRESENTATION`). `records.validate` runs the same checks as a dry run.
- A vault with an enrolled collection store creates only `sqlite` collections. A vault without one creates file collections, which cannot declare references, a sensitivity floor or a summary view mode. A store step refuses `COLLECTION_STORE_COORDINATION_REQUIRED` where no writer-lease coordinator exists, and Cloud cells provide none yet. It refuses `COLLECTION_STORE_ENROLLMENT_REQUIRED` where enrolment is still the owner's offline step (`collection_store/admission.py`).
- Knowledge packs (`src/evermatter/packs/*.json`) are guidance only, and only package data loads. Setup and the TUI write the selection to `<managed root>/_Packs/selected-packs.json` through `write_selected_packs`, which rebuilds the whole file on every write.
- `refresh_shipped_schema` (`init.py`) overwrites product-owned files two ways. Only its guarded atomic batch (`batch_atomic_write` with `PathGuard`) is reusable here.
- Review items come from registered attention families. An item clears when the state that produced it changes. The review decisions themselves are dismiss, snooze, reopen and competing.
- The agent surface has two doors chosen by effect: `inspect_memory` for reads and `manage_memory` for writes. A write's door text says "Preview with the matching inspect_memory operation".
- Held uploads are redeemable once, by the session that sent them, within an hour (`held_uploads.py`).
- `archive_members.py` holds the shared zip member-name, symbolic-link and bounded-extraction checks. `name_mentions.py` finds exact mentions of the vault's Entity names in prose. It does not read code, links, images, HTML, headings or wiki links.

A hand run of every pack operation with today's tools found the gaps that the proposal lists. This design builds only the gaps that failed or needed help.

## Goals / Non-Goals

Goals: a user installs, upgrades, switches off and exports a domain system in one call per step. The user keeps ownership of every installed part and never loses data or a local edit to a pack operation.

Non-goals: domain logic in Evermatter, a hosted pack catalogue, signed packs, uninstall, field-level renames between a pack and a mapped collection, bindings to collections outside the pack, epistemic dimensions for collection rows, and a collection store on Cloud cells or online enrolment.

## Decisions

### D1. A pack is a bundle of ordinary parts, installed by copying

Install copies each part into the vault as ordinary content that the user and agents edit with today's tools. Evermatter gains generic machinery only: preview, install, upgrade, disable, enable and export. It gains no domain logic, so no domain word enters `src/`.

Closest options, rejected:

- **Knowledge packs as they are.** They are package data that only a release changes, and they carry no collections or skills.
- **Declared collection types.** They centralise a schema behind a type, which works against user-owned, editable parts. Their authoring is unbuilt: `collection_store/types.py` calls it "a later phase".
- **An installer skill that the agent runs alone.** The hand run measured this. It keeps no provenance, cannot order and resume parts safely, and cannot tell a user edit from a pack change on upgrade.
- **A client plugin format.** It puts the domain system in each client, not in the vault that every client reads.

Reuse check: the closest option is the hand-run installer skill plus `records.create`, `records.revise`, the file writer and the registry save. The gap is provenance, ordering with resume, a three-way upgrade and export checks. No maintained library does this for Evermatter's parts. The added upkeep is one package of a few modules. Zip safety, reference checks, the retired status and the name check reuse existing modules.

### D2. The pack format, version 1

A pack is a folder or a zip whose root holds `pack.yaml`:

```yaml
pack_format: 1
id: reading-list
version: 1.0.0
title: Reading list
description: Track the books you read, your reading sessions and what you thought of each book.
parts:
  - {id: books, kind: collection, file: collections/books.md, path: Records/Reading/Books}
  - {id: sessions, kind: collection, file: collections/reading-sessions.md, path: Records/Reading/Sessions}
  - {id: opinions, kind: collection, file: collections/book-opinions.md, path: Records/Reading/Opinions}
  - {id: reading, kind: skill, file: skills/reading-list/SKILL.md, path: Skills/reading-list}
  - {id: relations, kind: vocabulary, registry: relations, file: vocabulary/relations.yaml}
capabilities:
  - id: reading-history
    description: An e-reader or library service that reports what you read.
    optional: true
    used_by: [reading]
    without_it: Reading sessions come only from what you tell the assistant.
```

A collection part is a manifest's text without rows, system-written keys or a `storage` block. A value that names a collection identity, and a `capture.method`, is a symbol:

```yaml
item_schema:
  natural_key: [session_key]
  fields:
    session_key: {type: string, required: true}
    book: {type: string, required: true, references: {collection: '@books'}}
capture:
  method: '@reading'
```

Rules:

1. `pack_format`, `id`, `version`, `title`, `description` and `parts` are required. Unknown keys are refused, as for knowledge packs, so a pack never relies on a field that this release ignores.
2. `id` is a lowercase slug. `version` is a semantic version.
3. A part's `kind` is one of `collection`, `skill` or `vocabulary`. The pack format fixes this closed set, and code implements each kind.
4. `path` is relative to the managed root. It must stay inside it, outside Sources, Evidence and reserved paths.
5. A symbol is `@<part id>` and must name a part of a fitting kind. A manifest field that the manifest schema types as a collection identity, and `capture.method`, take only a symbol: a literal identity or link there is refused. In skill and manifest prose, a wiki link to another part of the pack must be a symbol: a literal link to another part's `path` is refused. Install leaves any other prose link as written. Export refuses a prose link that leaves the pack (D9).
6. A vocabulary part holds only `upsert` entries for one registry.
7. A capability is declared text: `id`, `description`, `optional`, `used_by` and `without_it`. No code reads a capability's meaning.
8. A pack holds no rows, no `SKILL.md` outside a skill part, no nested archives, and no file that its parts do not name, except a `README.md` for people. The bounds are in D14 and the spec: 64 parts (12 skills), 256 KiB a part, 1 MiB, 256 entries, 200 links, 4 KiB of skill frontmatter and counts of YAML values. Bounds: 64 parts, 256 KiB a part, 1 MiB in all, 256 zip entries. The zip member-name, symbolic-link and bounded-extraction checks are the shared ones in `archive_members.py`.

The vocabulary part kind stays without a capability registry, because collection parts depend on vault registries. A `link` field names a relation whose origins include `collection_link`, and create refuses a relation key that the vault's `relations` registry lacks. A domain whose pages carry their own statuses needs status entries with a class. The test pack's vocabulary part adds one `relations` entry for this reason.

The draft format that the hand run exercised had an installer `SKILL.md` at the pack root, a `requires` list, a `may_map_existing` flag and a capability `kind`. Format 1 drops all four. Install is one call, so an installer skill would restate the operation's contract, and kept as a folder it would be a live skill. Manifest validation already refuses a feature that the running release lacks, so `requires` adds nothing yet. Any collection part may be mapped, so the flag decides nothing. No code branches on a capability kind, so a registry for kinds would hold vocabulary that nothing reads.

### D3. Symbols, references, order and storage are resolved by install

One function checks a reference target's shape: a natural key of one field typed `string`, `date` or `datetime`, and a collection that is not derived. It is extracted from `reference_declarations.py`. Create calls it for a stored target, and preview calls it for a pack part's own manifest. Preview therefore refuses every reference that create would refuse.

Install orders parts from their symbols, not from a declared order: vocabulary first, then skills, then collections in reference order. References may form a cycle, a self-reference included. Install then creates each collection of the cycle without the references that close it, and adds them by a guarded revise, because create refuses a target that does not exist yet.

The pack names no storage. Install writes the storage block that the target vault creates: `sqlite` where a collection store is enrolled, a file strategy otherwise. A collection part that declares references, a sensitivity floor or a summary view mode needs a store. Preview then reports the refusal that the store's own admission gives:

- On a Cloud cell, `COLLECTION_STORE_COORDINATION_REQUIRED` says that the cell provides no store yet. No owner step exists, so preview says that the pack cannot install on this vault.
- On a self-hosted vault without a writer-lease coordinator, `COLLECTION_STORE_COORDINATION_REQUIRED` names the coordinator setup, which comes before enrolment.
- On a self-hosted vault with a coordinator, `COLLECTION_STORE_ENROLLMENT_REQUIRED` names the owner's offline enrolment step, which runs with the service stopped.

Install never enrols a store, because enrolment cuts the coordinator's operator fence with the service stopped, which no online call can do. Real packs declare references, the acceptance pack and the reading-list test pack among them. Until `move-structured-collections-to-sqlite` releases store-mode vaults and migrates Cloud cells, and Cloud cells gain writer-lease coordination, such packs install only on self-hosted vaults whose owner enrolled the store.

Every `capture.method` symbol resolves to the path of a skill that the same plan writes or maps. Direct creates may still declare a method page that does not exist yet, by design of the capture-method contract. A pack never leaves one unresolved.

### D4. The record of installed packs and provenance

Domain-pack provenance lives in its own file, `<managed root>/_Packs/installed-packs.json`. The selection file keeps its current schema and its current writers. This matters because `write_selected_packs` rebuilds the selection file on every setup or TUI write. An older release would drop any key that it does not know, and with it the provenance that keeps disabled skills recoverable.

The record holds one entry per domain pack: its id, its installed version, its state (`installing`, `installed`, `upgrading`, `disabled`), the confirmed plan and its `plan_id`, its capabilities, and per part:

- the part id and kind;
- the target: a collection identity, a skill path or a registry key;
- the disposition: `created`, `mapped` or `skipped`;
- the base hash and the version whose kept source holds the base text;
- for a skill, its identity, the keys its confirmed base owns, the status its pack file declares, and the status the pack last wrote;
- whether the part is held for review.

Install keeps each confirmed source as a zip under `<managed root>/_Packs/sources/`. The name is `<key>.zip`. Compute `key` as the lowercase SHA-256 digest of the exact id, a zero byte, and the exact version, encoded in UTF-8. This gives long versions a short file name and keeps versions that differ in case in separate files.

The record names the current source path. Derive a past source path from the pack id and the part's base version. The record keeps a digest of the archive members' names and bytes while a part names that version as its base. Upgrade and held-item context verify the archive against that digest before using its text. If a source is unavailable, the held item tells the owner which path to restore. A kept source exposes no skill.

Every write to the record is guarded by its content hash, so two concurrent pack operations cannot overwrite each other. The record and the kept sources travel with the vault, so a backup, a move or an import keeps provenance.

A part's canonical form is what the pack controls, with symbols in their resolved form:

- a collection: the authored manifest keys as canonical JSON, without system-written keys and without `storage`, plus the body with normalised newlines;
- a skill: the frontmatter without system-written keys and without `status`, plus the body;
- a vocabulary entry: the registry's canonical entry.

`status` is not part of a skill's canonical form. Only the switch rule (D10) writes it.

The six shipped knowledge packs become guidance packs. Their only content is guidance, which the product ships and refreshes with its releases. Selecting one writes only the selection file. Setup and the TUI list both kinds of pack. Bootstrap gives the owner a bounded summary and reports when it could not list every installed pack. Preview shows a pack's capabilities. No separate list operation exists.

The machinery lives in `src/evermatter/domain_packs/`, beside the `packs/` data directory and apart from it. "Pack" in this change means a domain or guidance pack. The vocabulary registries' own shipped entry files under `vocabulary/packs/` keep their code name, and this text calls them shipped entries.

### D5. Preview and the confirmed plan

`pack.preview` reads the source, validates it, and plans the install or upgrade against the vault. It writes nothing. It lists:

- every part with its target and action: create, map, skip, already present, or unresolved collision;
- each skill part's whole text, because a shared pack's skills are instructions;
- every vocabulary entry it would add and every key that already exists;
- every capability with `without_it`;
- every precondition, such as a missing collection store;
- for a mapped collection, every difference from the pack's manifest.

Preview checks target paths and skill names. Index gaps can hide name collisions, so preview reports incomplete checks before the owner confirms the plan. Known collisions still need explicit resolutions. Collection titles are advisory matches. An incomplete title check still permits an exact path or identity mapping. Preview lists a part that the pack has already landed as present.

The caller resolves each collision in the request: `map` onto an existing collection identity or skill path, or `skip`. A skipped part that another part's symbol needs leaves the plan incomplete, and preview names the dependent part. Field renames between a pack and a mapped collection are not mapped.

A complete plan carries a `plan_id` that fingerprints the source, resolutions, saved actions and destinations, and a digest of the observed target state. Install recomputes the plan and asks for a new preview when the fingerprint differs. Resume checks the fingerprint against the saved plan before using its decisions (D7). No plan is stored on the server before install, so any instance can answer.

Preview validates each collection part with the manifest validation that `records.create` runs, and each reference with the shared target check (D3). Create refuses a `link` field whose relation the vault's `relations` registry lacks (`INVALID_LINK_RELATION`), so validation must see the pack's own vocabulary additions. One function builds that view: the vault's effective registries with the entries that install will add applied in memory. Those are the pack's `upsert` entries minus the keys that the request resolves by `skip`, for which the vault's entry stays. Preview validates against it, and install's order, vocabulary before collections, gives create the same entries. Install therefore refuses nothing that preview accepted, except after a vault change in between.

Bindings to collections outside the pack are deferred. No acceptance case needs one, and a later format can add a part flag that reuses the same `map` resolution.

### D6. A mapped collection is never revised without review

Install never revises a mapped collection. A mapped collection differs in a blocking way when the pack declares a field that the collection lacks or types differently, or when the collection requires a field that the pack does not declare. The pack's skill would then write rows that the collection refuses.

With a blocking difference, install completes and holds the mapped part for review (D8). The switch rule (D10) keeps every skill of the pack off while the part is held. The item proposes the optional fields that `records.validate` accepts as a revision, and lists every other difference for the user to settle by hand. The part stays held until the blocking-difference check passes against the collection's current manifest, or until the user accepts the remaining differences. The switch rule (D10) runs that check again each time it applies, so a difference that the user fixed releases the part.

The user need not reshape their own collection. The `accept_differences` resolution is valid only for a mapped collection held for blocking differences, never for a mapped skill held by an upgrade, and it accepts exactly the remaining blocking differences that preview listed, which the confirmed plan carries. It records them in the record and releases the part. Its result says plainly that the pack's skill may fail to write until the user adapts the skill or the collection, for example by editing the skill to use the collection's own field name. A difference is keyed by the collection field and its kind (missing, other type, required), so an accepted difference stays accepted across pack versions while its key matches. An accepted difference no longer counts as blocking. A later change to the collection that adds a blocking difference outside the accepted list holds the part again.

### D7. Install is ordered, resumable and never half-live

1. Keep the confirmed source at its source path (D4).
2. Save the confirmed plan and its `plan_id` in the record with state `installing`. File-mode writes keep the source before publishing the plan that refers to it.
3. Add vocabulary entries through the registry save.
4. Write each skill with the shipped status for the `retired` class, taken from `lifecycle_statuses.pack_status_for_class`. It is switched off from its first byte.
5. Create each collection through the `records.create` path, with symbols resolved, then close any reference cycle by a guarded revise.
6. Record each part's target and base hash as it lands.
7. Set the pack's state to `installed` and apply the switch rule (D10).

A part-way stop leaves the record naming the confirmed plan and every landed part. Running install again with the same source resumes that recorded plan. Resume verifies the source against the recorded plan and recreates a missing archive from the confirmed input. It needs no new preview:

- a part recorded as landed whose canonical hash still matches is skipped;
- a target that holds the planned part with no record entry is adopted;
- any other existing target stops the resume and names the part.

A retry adds only the vocabulary keys in the confirmed plan. If a planned key already holds the confirmed entry, the retry can record it without rewriting it.

When the store declines a step as busy, the operation returns a resumable pause. The caller retries the recorded plan after the store settles. Waiting inside the operation would hold the same service thread that must finish publication.

Install of a pack already at that version changes nothing, with one exception: a request that resolves a held part applies that resolution. Until step 7, every skill of the pack is switched off, so no turn serves a workflow whose collections are missing. Each written part's history names the pack, its version and the operation.

A collection install is a confirmed create, so it does not count toward the bound on agent-initiated creates.

### D8. A held part is a review item

A held part appears in the owner's review queue under `pack_part_held`. The list reads the record and names the calls that resolve each part. The pack, part, and hold version bind triage. The list applies those decisions before it builds each state's limited page. When the limit leaves more eligible parts, the list marks coverage partial and leaves exact totals unknown. An unreadable record also leaves exact totals unknown.

The item reference identifies one part in one record read. Its detail reads the page, the verified archives, and the part bindings needed to render them. The detail shows the base text only when those bindings reproduce its recorded hash. It names an unavailable base in the diff.

The owner needs whole-vault access to list or open a held part. The archive can hold text outside the connector's ceiling. The item clears when the record no longer holds the part. Dismissing it does not resolve the part.

The user resolves a held part as `take_pack` or `keep_mine`, or a held mapped part as `accept_differences` (D6), through `pack.preview` and then `pack.install` at the installed version or `pack.upgrade` at a new one. `take_pack` applies the pack's version, through the guarded revise for a collection. For a mapped collection it applies only the proposed optional fields, never the pack's whole manifest. `keep_mine` records the pack's version as the new base and keeps the user's part. A mapped part whose blocking difference remains unaccepted stays held after `take_pack` or `keep_mine`, so `keep_mine` there records the new base and nothing else. Every resolution ends by applying the switch rule (D10).

The review family ships with install, not with the deferrable upgrade, because install already holds mapped parts.

### D9. Upgrade is a three-way comparison per part

For each part, upgrade resolves the new version with the record's bindings. It compares three canonical hashes: B, the base as installed; C, the user's current part; N, the new version's part.

Preview verifies a file collection or installed skill at its recorded path. If it moved, the published identity index can supply the new path. For a skill, the resolved path enters the confirmed plan and its symbol bindings. Only a settled lookup can establish absence. A cold or ambiguous lookup leaves the plan open until the vault can verify the part.

The base retains the original dependency paths. A governed move can rewrite an inbound skill link. When the current text matches the base rendered with the verified new paths, the comparison treats that rewrite as an equivalent spelling.

| Case | Result |
|---|---|
| N = B | Keep C. The pack did not change the part. |
| C = B, N ≠ B | Apply N. A skill keeps its identity, created time and status. A collection applies through the guarded revise when `records.validate` accepts N against the current rows. Any refusal holds the part. |
| C ≠ B, N = C | Record N as the new base. |
| C ≠ B, N ≠ B, N ≠ C | Hold the part for review. The user's part stays as it is. |
| Part deleted by the user, N ≠ B | Hold for review. |
| Part deleted by the user, N = B | Leave it deleted. |
| Part new in N, including a part that previously left the pack | Use the install collision rules. |
| Part gone from N | Leave it in place as user-owned content and mark it in the record as no longer in the pack. |
| Part mapped | Never apply. Hold for review when N ≠ B. |

Revise's own dry run decides whether a collection change applies, not a classifier kept by hand. A change that the dry run refuses is held. That includes a new required field that existing rows lack, a presentation change outside `markdown-items` storage, and a change of natural key or storage. For the last two, the review item says that the pack version needs a new collection.

Upgrade binds the revision to the assessed manifest and the validated row set. A changed manifest holds the part, including an edit between comparison and validation.

An active part id keeps its kind across versions. A new kind needs a new id. For a skill, upgrade and `take_pack` replace the body and pack-owned frontmatter in one guarded page write. The record's confirmed base identifies the keys the pack owned. The edit removes dropped pack keys and keeps user fields that the new pack does not declare. A retained user field stays a difference from the confirmed base. A later pack that declares a different value holds the part until the owner decides.

Upgrade's edits never touch a skill's status. A new skill part arrives with the off status. The closing step returns the pack to `installed`, or to `disabled` when it was disabled, and applies the switch rule (D10). A disabled pack therefore stays off, and a new blocking mapped difference switches the skills off.

Upgrade accepts only a higher version. The same version is install's resume, and a lower one is refused naming the installed version. Upgrade keeps the source and confirmed plan before changing parts, and resumes as install does.

Upgrade is designed in full here. If no second version of a real pack exists when install ships, building upgrade may follow in a later batch of this change. The record shape and the kept sources already serve it.

### D10. One switch rule; disable and enable never delete data

One rule decides the status of every skill part that a pack created. The skill is on when the pack is not disabled and no mapped part is held for a blocking difference that the user has not accepted. On means the status that the skill's pack file declares, or none. Off means the shipped status for the `retired` class, from `lifecycle_statuses.pack_status_for_class`. Install's last step, upgrade's closing step, enable, disable and every held-part resolution apply this rule, and no operation states its own.

The rule writes a status only where the page still carries the status that a pack operation last wrote. A status that the user set by hand is left alone and reported. The record keeps the declared status from the pack file, so enable never restores install's off placeholder and then reports the pack as enabled.

Disable and enable record a pending switch before changing any skill. After the status writes settle, they publish the final pack state and clear the pending switch. Retry the same operation to finish an interrupted switch. A skill gets a stable identity at installation. The switch verifies the identity at the recorded path or uses the published identity index to find a moved page. If it cannot verify the current owner, it keeps the switch pending and names what to check.

A skill that the user mapped stays the user's. Collections, rows, views and vocabulary entries stay, and every row stays readable.

Capture routing must stop naming a switched-off skill. The check lives once, in `capture_method.resolve`, so the write advisory, subject records and inspection all get it. The task context already drops a switched-off skill. Inspection reports the existing `CAPTURE_METHOD_UNAVAILABLE` finding. For a caller who may read the page, the finding's reason says the skill is switched off. A missing page and a withheld page keep one shared reason, so no answer shows that a withheld page exists.

An agent that tries procedure revocation on a skill page now gets a refusal that names the fix: a status whose class is not `live`, or `pack.disable`. The check tests the path's file name only, which is a format token, and reads nothing.

### D11. Export lists or refuses what must not leave the vault

`pack.export` takes the selected collections, skills and vocabulary keys plus the pack metadata. It reads those parts, the identified owner page and bounded matches from published name spellings. It reads no rows.

Export requires full release of each selected part. For a file, it checks the exact bytes it will use. For a collection in the store, it checks the canonical manifest's release in the snapshot that supplies its text. A withheld row does not block export of a fully released manifest. Export checks the part count before opening the selection and bounds each manifest and skill read. A file that cannot be read within the bound gets the same unavailable result as a missing or withheld file. The store can report an exceeded limit after it confirms release of the canonical manifest.

It builds the pack as follows:

1. It strips system-written keys, identities, `storage` and skill `status`.
2. Replace verified links to selected parts with their symbols.
3. It writes `pack.yaml`.

Export selects parts and resolves links by exact path or a uniquely indexed identity. It checks a full reference against the selected content. When that check cannot finish without a vault walk, export asks for an exact path.

It then checks every text it would write:

| Finding | Effect |
|---|---|
| A reference or `capture.method` naming a part outside the selection | Refused: it cannot resolve in another vault. |
| A prose wiki link to a page outside the selection | Refused: it leaves the pack. |
| A vault-only vocabulary key that a selected part uses and the selection lacks | Refused, for the same reason. |
| The owner page's title or an alias, in prose or a YAML string value | Refused. |
| A path that starts with the managed root's name, this vault's host root or a drive letter, anywhere | Refused. A folder path in a vault with no managed prefix is not found; `not_covered` says so. |
| A URL in prose or a YAML string value | Listed. |
| A literal value in a saved-view filter | Listed. |
| A title or alias of a page whose entity type carries `self_identity`, in prose or a YAML string value | Listed. |
| The owner page is `unidentified`, `ambiguous` or `unknown` | Listed: the owner check did not run. |

The name findings reuse `name_mentions.py`. Export runs it over prose and over every string value in frontmatter and manifest YAML, because a skill's `description` is the text that the catalogue serves and the most visible text of a shared pack. It matches the vault's own titles and aliases, which is data, not a word list. Entity types are selected by their `self_identity` registry attribute, never by entry keys. The server judges no meaning, which keeps the pure-substrate boundary.

A refused finding writes nothing and names the part, the field or line, and the fix. A listed finding has an id, and export writes only when the caller accepts every listed id. Export checks the identified owner's title and aliases directly, including names shared with other pages. It matches other names against bounded candidates from published indexes. A partial or unavailable check appears as a finding. The agent reads the exported text before the user shares the pack.

On a self-hosted vault, export writes one zip at `<managed root>/_Packs/exports/<id>-<version>.zip` and names its path. The file download serves it, and the CLI can also write it to a local path. Cloud download and `transfer_artifact` serve only recorded originals. A Cloud cell refuses `pack.export` before writing and names the supported route for parts held in a self-hosted vault.

Export stages the full zip before replacing an earlier one. If publication fails, it inspects the exact destination. A readable replacement with unverified durability gets a partial outcome.

### D12. Where a pack comes from

A pack kept in a vault is a zip, which is no `SKILL.md` page and exposes no skill. Remote surfaces accept only a zip path inside the vault, as `{zip: <vault-relative path>}`. A remote client first stores the zip in the vault through the existing upload flow. A held upload is not a source, because it is redeemable once, within an hour, by one session, and a pack must outlive preview, install and resume. Remote surfaces never accept a host path, because a remote caller must not make the service read host files outside the vault. The CLI also accepts a local folder or zip path. Preview refuses a pack folder inside managed knowledge, whose skill is already live there, and names the fix: keep it as a zip or move it out.

### D13. The agent interface

| Operation | Door | Arguments | Result leads with |
|---|---|---|---|
| `pack.preview` | `inspect_memory` | `source`, `resolutions` | What install would do, and what to resolve |
| `pack.install` | `manage_memory` | `source`, `resolutions`, `plan_id` | What was installed or resolved |
| `pack.upgrade` | `manage_memory` | `source`, `resolutions`, `plan_id` | What changed and what is held |
| `pack.disable` | `manage_memory` | `pack` | What was switched off; data kept |
| `pack.enable` | `manage_memory` | `pack` | What was switched back on |
| `pack.export` | `manage_memory` | `selection`, `pack`, `accept` | Where the zip is, or what blocks it |

`resolutions` maps a part id to `{map: <collection identity or skill path>}`, `{skip: true}`, `{take_pack: true}`, `{keep_mine: true}` or, for a mapped collection held for blocking differences, `{accept_differences: true}`. Preview turns `accept_differences` into the list of differences it accepts, and the plan, with its `plan_id`, carries that list.

Every result leads with a short outcome that an agent can repeat to the user. Codes, digests, hashes and per-part detail sit in a marked diagnostics part. Every refusal names exactly what to change. Pack operations require owner authority and whole-vault access under the connector ceiling. The CLI (`evermatter pack <action>`) and REST reach the same leaf. The operation enum grows, so the tool-surface fingerprint and the MCP schema baseline change.

### D14. Invariants that the review rounds fixed

Review rounds each found a gap of one kind: text reached a vault, an archive or a screen that its reader had not been shown or checked, because a second copy of a reader or writer did not mirror the real one. Each invariant below is enforced by the one reader or writer that all paths share, never by a second copy beside it.

- **The approver reads what a call writes, and the run writes only that.** Preview carries the full text of every skill, vocabulary entry and collection manifest that install or upgrade writes (create, apply and resolve items), and `plan_id` binds it. The upgrade run writes a part only when the confirmed plan marks it apply; a part that decides apply later is held for a new preview. A skill edit that the page writer refuses holds the part, on the apply path and on a `take_pack` resolution alike, and never strands the upgrade.
- **Pack YAML is read through one gate, and vault YAML is checked as loaded.** Pack text (`pack.yaml`, each part's frontmatter, a vocabulary part) goes through `yaml_text.load` or `yaml_text.frontmatter(pack=True)`. Two parsers read it: the pure parser gates it and libyaml builds it, and they differ on a few inputs, such as a byte-order mark at a line start. The gate therefore reads the events of both, and refuses an anchor, an alias, a merge key, an explicit tag and any text that either cannot read, before a loader builds a value, because a merge key expands inside the loader. It reads each string value as YAML with the parser that the page writer uses, since the writer re-parses every string to choose its quoting. It refuses what the writers cannot write back as read: a key that is not text, a top-level frontmatter key that does not read back as the same text unquoted (`123`, `on`, a date), and a string with an invisible control or format character. Before any of this, `yaml_text.require_plain_text` refuses the byte-order mark, Unicode tag characters and bidirectional controls anywhere in a pack file, because the owner cannot see them in the preview, and the shapes that make a reader cost more than the text's length: a line (cut at `\n` only, as the scanner's pattern is) with more than 10 `[[` openings or a long line with any, more than 200 openings in a part, a run of more than 32 backticks, YAML nesting deeper than 32 levels (read from the parse events, with a linear pre-check of brackets, indent and `- ` chains so that the parser is never asked to read a deeper text), and a plain number longer than 64 characters, which the loader builds by repeated big-integer arithmetic. The same shapes are checked in every decoded string and mapping key of the loaded frontmatter, because the writers render the decoded text and an escape such as `\x5b` hides it from a check of the raw text, and again in each page as the writer renders it, because the writer puts a short list on one line. A collection part holds at most as many fields as a collection does, a vocabulary part at most 512 keys, and a mapped part's per-field proposal tries at most 16 fields, each try revalidating every row. A field spec is stored as JSON text, so an unquoted date becomes its date text. A held part's diff is skipped above 2000 lines a side. `pack.yaml` is bound to the same file size as a part. A value that is not a finite number is refused, because the writer reads it back as a string. A page that the vault wrote goes through `yaml_text.frontmatter`, which refuses a list or mapping reached twice and any value that YAML text does not hold. The package writes through one dumper that repeats a shared value in full.
- **Preview runs the commit's own refusals.** `validate_skills` runs the page writer's dry run and then `semantic_writes.require_committable`, which raises the blocking findings that only a commit raises (for example a note type whose destination the skill page does not match). `validate_collections` runs create's own path checks (`records.require_creatable_collection`: visibility, an existing or case-variant manifest or source, a path that a moved page still claims) for each collection that the plan creates. A refusal that only the commit makes would leave the install at `installing` with no exit.
- **System keys.** A part carries none of `SYSTEM_KEYS`: the identity keys and the page lineage keys come from their own modules, and the audit and timestamp keys are named once in `format`. Export strips them and an upgrade compares a moved page by its own text.
- **A status's effect comes from its class.** Disable and enable report a skill as on or off from the lifecycle class (`skill_block.identify`), never from a status key, and disable reads no kept source.
- **A check says what it covers.** The owner-name check reads every character that is not a letter or a digit as a space, reads a name of two words or more that nothing separates, and reads YAML keys, and reads each text again with percent escapes and HTML entities decoded and in composed form. A multi-word name is matched on its letters and digits alone, folded for case and accents, so a hyphen, an apostrophe and a slug do not hide it. Each other gap, such as a one-word name in another case, a name inside an image or a path outside the managed root, is listed in `not_covered`.
- **A title is a name.** The pack title is one short line, because outcome sentences that an agent repeats to the owner open with it.

## Failure modes

- **Partial install or upgrade.** The record binds the source and confirmed plan and names each landed part. A retry uses that plan, adopts a landed part that was not yet recorded, and stops at an unexpected target. The last step records the settled parts before it switches on their skills. Each status commit records its target status and the original skill hash. In file mode, a retry uses the original hash to recognise a record that landed before the skill.
- **Drift.** A vault changed after preview no longer matches `plan_id`, and install refuses. A part changed after install is held on upgrade, never overwritten.
- **A mapped collection that the skill cannot write.** The skills stay switched off and the part stays held until the blocking-difference check passes, so no turn runs a workflow whose writes would fail.
- **A kept base is missing or changed.** The comparison uses the base hash in the record. Skill edits use the confirmed field list, and the review item marks the archive text unavailable.
- **A shared pack's trust.** A pack holds no code. Its skills are instructions, so preview shows their whole text and tells the agent to show it to the user before confirming. Vocabulary only adds keys. Capabilities are text, and Evermatter connects nothing.
- **Private data in export.** Rows never leave. Identities, paths, the owner's names and links that leave the pack are refused. The vault's known names, URLs and view literals need explicit acceptance. The result states what the check does not read.
- **An unfinished write has one way out.** Preview runs the refusals that it can run without writing (D14), and a rerun resumes a stopped install or upgrade. A refusal that only the commit makes (for example a registry's overlay size, a relation scope that only the pack's own entry creates, or a status write that the page writer refuses) cannot be fixed by a rerun, so `pack.disable` settles an unfinished install or upgrade: it drops the unfinished plan, switches the created skills off from the record alone, and keeps every part that landed. The record keeps a `dropped` marker, so `pack.enable` and a same-version preview refuse and name the raised-version `pack.upgrade`, and the pack is never served half-installed; a completed upgrade clears the marker. Every refusal of an unfinished operation names `pack.disable`. The exit writes the same off status that a stuck close would, so a page that the writer refuses as a whole (for example under a read-only access rule) refuses the exit too; that is listed as debt. Disable reads the kept source only for the pack title in its outcome and never needs it. No new operation is added, and a difference between preview and commit that remains costs one disable, not a pack id that nothing can move.
- **Known gaps of the pack text checks.** Two skill parts of one pack may carry the same skill name; the preview shows the YAML source of each part and not the decoded values of a double-quoted escape; the skill dry run judges note relations against the vault before the pack's own vocabulary lands, so a relation that only the pack declares is first judged at commit (the exit above recovers it); references from a new part to an existing part of an earlier version are not shape-checked at upgrade preview; the kinds registry's heading takeover is judged at commit; default-ignorable characters other than the listed ones (such as variation selectors) are not refused in bodies; the YAML gate reads at most 3,000 values of a frontmatter or manifest, 8,000 of `pack.yaml` or a vocabulary part and 500 of a string that the writer re-parses, which bounds the parse and the page writer's repeated reads of a page, and the vocabulary classification applies one registry delta per part and not one per key (a delta re-parses the whole overlay, so a delta per key costs the square of the key count), and a status write costs seconds on a page near that bound, which is why a skill's frontmatter is also bounded at 4 KiB, a pack at 200 links (each resolves through the vault's alias lookup at about 3 ms) and a value may not hold a tab, because the page writer reads a tab through its slow parser; opening a held item, resuming and enabling each parse the kept source again, so a route can cost several gate passes of the pack's size; the capabilities list is not bounded below the record's read limit; export is quadratic in the owner's own pages that carry many links; the switch step's status write is not previewed; a name inside an image is not read, and neither is a name whose letters have no accent decomposition, a name in an unspaced script or a name in reversed order. The name gaps are in `not_covered`; the others are reported as debt. Preview runs the page writer's dry run, which in a cold process builds the baseline identity catalogue by walking the vault once; a running service holds it warm.
- **A hostile archive.** The shared archive checks and the pack bounds keep a zip from reaching outside its folder or exhausting memory.

## Scale

Records records its load target: a store collection of up to 100,000 rows on one personal service (`records` spec, "Records records its load target"). Pack operations work on manifests and pages, not rows.

- Preview uses keyed lookups for paths, identities, skill names, and collection titles. It reads the provenance record and shares the serving store's ownership proof over collection declarations. It reads no collection rows and does not walk vault pages.
- Install writes one create or one page per part, and one kept source. A collection created empty costs no row work.
- A guarded revise or its dry run revalidates every existing row, as every revise does. Upgrade adds no row work beyond that existing cost.
- Export reads the selected parts and the identified owner page. It caps the indexed spelling lookups and reads the name facts for those candidates by key. Cold or stale indexes, configured skips, and lookup limits leave a listed finding.
- Disable and enable edit one page per skill part, and each page write is a governed write that costs seconds (about three on a loaded host), so a pack holds at most 12 skills. Measured at the bounds on a loaded host: preview about 5 to 8 s, install up to about 2 minutes, disable and enable about 35 to 60 s; every call is resumable, and a client that gives up reruns it. Format 1 has no cross-pack symbols, so a domain of more skills merges workflows into fewer skills. A switch is resumable: a client that gives up while the server writes reruns the same call and it continues. A mapped part whose blocking set changed costs up to 17 row revalidations (one whole-set try and at most 16 single fields); the switch rule reuses the stored proposal otherwise.

Pack operations run only when called. The switched-off check is the one change on a request path: it adds one status read for the resolved method page on the write-advisory path. A before-and-after on that route, on production-sized generated data, proves that the route stays within its budget.

## Proof plan

The workflow that changes is "give a domain system to a vault, and keep it current". The highest-level check is the acceptance run on the released version, on a self-hosted vault with an enrolled store. It uses a real domain pack kept outside the repository and the reading-list test pack:

- **P1.** Export from a seeded vault carries no rows, owner names or vault paths, and no literal personal filter values. The export reports each one that it found.
- **P2.** Install into a fresh vault. Collections can be queried, references resolve, the skill is in the catalogue, and capture methods are served. A real model runs the install from a plain request.
- **P3.** Install into a drifted vault. Preview shows every collision, the mapping is explicit, no duplicate collection exists, and no skill name clashes. The skills stay off until the user resolves the held mapped part. The drifted path passes either by a mapping with `accept_differences` plus a skill adapted to the collection, or by the user's revise of the collection. The acceptance run uses `accept_differences`. Afterwards a row written through the adapted skill commits to the mapped collection.
- **P4.** A fresh agent on a real model, given only the workflow's trigger request, writes the workflow's rows as the skill requires. It excludes the seeded known items and grounds each pick in a seeded row. The run records whether the agent reached the skill through the catalogue or through search, because the catalogue gap on short turns belongs to another owner.
- **P5.** v1 to v2 after a user edit. The edit survives, the new view arrives, and the changed skill step appears for review with its base text.
- **P6.** Disable removes the skill from the catalogue and from capture routing, and every row stays readable. Enable restores both. A real model runs disable from a plain request with no hint, because the hand run's agent failed this step unaided.

Scoped tests while building:

- unit tests where logic branches: the format validator, symbol resolution, ordering with cycles, and the three-way comparison;
- integration tests: install resume after a stop between parts, the mapped-collection hold, the registry save, and the dry-run decision on upgrade;
- one end-to-end test over a temporary vault: install, edit, upgrade, disable, enable and export.

## Migration

The change is additive. `_Packs/installed-packs.json` and `_Packs/sources/` are new, and the selection file is unchanged, so older releases read everything that they read today. No upgrade barrier. `docs/knowledge-packs.md` loses its deferral sentence and becomes the one pack document.

## Risks / Trade-offs

- Holding every user-changed part costs a review decision where a text merge might have been safe. Skills are instructions, so a silent merge of instructions is the larger risk.
- Kept sources add one zip per installed version, bounded at 1 MiB each.
- A pack's install paths are the author's choice. A vault that keeps collections elsewhere moves them after install, or maps.
- A pack that declares references installs only where a collection store is enrolled, which excludes Cloud cells for now.
