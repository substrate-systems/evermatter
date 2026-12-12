<!-- authority:non-specification -->

# Packs

Evermatter has two kinds of pack. A guidance pack is product guidance that ships with Evermatter.
A domain pack is a bundle of collections, skills and vocabulary that you install into your vault.

| | Guidance pack | Domain pack |
| --- | --- | --- |
| Comes from | The Evermatter release | A folder or zip that you or someone else made |
| Holds | Guidance for agents | Collections without rows, skills and vocabulary entries |
| Selecting or installing it | Writes only the selection file | Writes ordinary parts into your vault |
| Changes | With each release | Only when you upgrade it |

Setup, the TUI and the bootstrap pack section show one list of both kinds. See [The one pack list](#the-one-pack-list).

# Guidance packs

Guidance packs let a fresh user pick useful starting domains. They let agents route simple intentions
into the right governed layer without asking the user to understand Sources, Evidence, Notes,
Entities, or supersession first.

Guidance packs do not create a new storage engine. They compose Evermatter's product commands
and governed canonical implementation leaves. They are advisory: selecting one
does not activate a collection, create folders or templates, migrate content, or
make a schema true behind the user's back.

## Built-in guidance packs

- `legal-warranty` - receipts, disputes, insurance, contracts, deadlines, cases, and proof.
- `creative` - references, assets, drafts, productions, taste notes, and releases.
- `technical` - projects, repositories, decisions, failures, incidents, experiments, and runbooks.
- `health-athletic` - training, symptoms, measurements, protocols, injuries, goals, and health records.
- `business` - customers, meetings, commitments, contracts, invoices, risks, and decisions.
- `personal-records` - everyday documents, purchases, travel, home, vehicles, admin records, and life logistics.

`personal-records` is the default when Evermatter cannot infer a more specific guidance pack,
which makes it suitable for fresh or empty vaults.

## Schema

Built-in packs live in `src/evermatter/packs/*.json`. The runtime loads them with
`importlib.resources`, validates them strictly, and exposes the schema in
The `imports` operations report through `pack_schema`.

Each pack is a JSON object with these required fields:

| Field | Meaning |
| --- | --- |
| `id` | Stable slug. |
| `name` | Human-readable pack name. |
| `description` | Short catalog description. |
| `purpose` | What the pack is for at product level. |
| `audience` | Who should choose it. |
| `beginner_description` | Plain-language onboarding copy. |
| `agent_instructions` | Routing guidance for agents; user-facing replies should stay simple. |
| `default_note_types` | Common compiled-note types for the pack. |
| `default_entity_types` | Common entity types for the pack. |
| `default_block_types` | Common conceptual blocks such as receipt, decision, protocol, or incident. |
| `suggested_folders` | Folders under the managed root that the pack commonly uses; selection does not create them. |
| `suggested_workflows` | Beginner-facing workflows with `title`, `intent`, `route`, and `example`. |
| `primitives` | Durable primitives the pack commonly uses. |
| `actions` | Simple actions the pack supports. Existing packs may use legacy product verbs `save`, `adopt`, `ask`, `prove`, `review`, `update`, `connect`; new packs may also use `create_note`, `capture`, and `maintain`. |
| `examples` | User-facing prompts that should route to this pack. |
| `signals` | Structural tokens used by adoption scans to suggest the pack. |

Allowed primitives are `source`, `evidence`, `case`, `decision`, `record`,
`asset`, `production`, `entity`, `failure`, `pattern`, and `experiment`.

A pack may also carry an optional `references` field. It maps a name to a
grouped call, `{"command": "record_memory", "arguments": {"action": "query"}}`,
or to a grouped command alone, `{"command": "plan_memory"}`. When a pack has
references, `agent_instructions` and each workflow `route` cite them as
`{name}`. Each surface reads the citation in its own spelling: REST and the CLI
name the grouped command, and MCP names the tool that it lists. A reference
without arguments reads as every tool that the surface lists for the command.
Validation rejects a citation of an undefined name and a reference that some
tool shape cannot spell.

Unknown pack fields are rejected. Unknown workflow fields are also rejected. This
is intentional: a deployment should not believe a pack field is active when this
Evermatter version ignores it.

## Selection manifest

Setup persists selected packs at:

```text
Knowledge Base/_Packs/selected-packs.json
```

Example:

```json
{
  "schema_version": 1,
  "selected_pack_ids": ["personal-records"],
  "source": "setup",
  "updated": "2026-07-07",
  "packs": [
    {
      "id": "personal-records",
      "name": "Personal records",
      "beginner_description": "Use this as the starter pack for everyday documents, purchases, travel, home, vehicles, and personal admin.",
      "agent_instructions": "Use this as the default when no stronger domain pack is selected...",
      "suggested_workflows": [],
      "actions": ["save", "ask", "prove", "review", "update"]
    }
  ]
}
```

Selection is guidance only. It does not create folders, migrate content, rewrite
old notes, or compile material. Setup writes the manifest only after the
`Knowledge Base/` scaffold exists.

## Adoption and setup behavior

Pack suggestions are deterministic. Evermatter looks at structural signals from
`overview`: folder paths and sample file names. It does not read every note body
or ask a model to classify the vault.

The safe loop is:

1. Run `evermatter setup` or `adopt_vault(mode="scan-only")`.
2. Review suggested packs or choose explicit packs for a fresh vault.
3. Persist selected packs under `Knowledge Base/_Packs/`.
4. Optionally save an adoption manifest under `Knowledge Base/_Adoption/`.
5. Copy selected legacy files as Sources when provenance matters.
6. Compile selected material later, with citations.

## Mapping to product commands

Packs do not bypass governance. They help agents choose product commands:

| Simple action | Product command |
| --- | --- |
| `capture` raw material | `save_source`; use `save_evidence` or `upload_files` for Evidence |
| `create_note` durable conclusion | `create_note`; use `supersede_note` for supersession |
| `ask` | `search_memory`, optionally `read_page` or `search_memory(deep=true)` |
| `review` | `list_review_items` |
| `connect` | `inspect_memory` with the `connections` operations |
| `adopt` | `adopt_vault(mode="scan-only")` before copy/compile modes |
| `maintain` | `inspect_memory` with `maintenance.audit` for audit and dry-run; a remote `fix`, `backfill-ids` or `reconcile` write starts as a maintenance job from a dry run's `plan_id` and a `why`; the local CLI is `evermatter maintain --fix` / `--reconcile` |
| `record` observed state | `query_records`, `add_record` or `edit_record`; `records.create` on `manage_memory` |

Agents should speak in product language. The user can say "save this warranty
receipt"; the agent chooses the evidence/proof route and reports the saved path.
They can say "log this training session" or "update the car mileage"; the agent
uses `add_record` for a configured Record collection, without exposing a
storage-specific tool. Packs may recommend folders, fields, templates, views,
and review rhythms, but those recommendations never fork core behavior or make a
taxonomy mandatory. A domain pack is the way to ship collections and skills.

Each pack also carries `suggested_source_kinds` and `suggested_domains`. These
are **discovery hints only** — they make plausible labels visible to an agent
that has just selected a pack. They are not a permitted set, not a second
ontology, and not a precondition for using a label: because both axes are open,
a kind or domain no pack mentions is captured and registered just the same. The
vault's `_Schema/source-taxonomy.yaml` registry stays the single authority for
what a label means and where it is filed.

# Domain packs

A domain pack gives a vault a working system for one area, such as a reading list. The pack holds no rows
and no code. Install copies each part into the vault as ordinary content. You and your agents edit it with
the same tools as any other page or collection.

## The pack format

A pack is a folder or a zip. Its root holds `pack.yaml`:

```yaml
pack_format: 1
id: reading-list
version: 1.0.0
title: Reading list
description: Track the books you read and what you thought of each.
parts:
  - {id: books, kind: collection, file: collections/books.md, path: Records/Reading/Books}
  - {id: sessions, kind: collection, file: collections/sessions.md, path: Records/Reading/Sessions}
  - {id: reading, kind: skill, file: skills/reading-list/SKILL.md, path: Skills/reading-list}
  - {id: relations, kind: vocabulary, registry: relations, file: vocabulary/relations.yaml}
capabilities:
  - id: reading-history
    description: An e-reader or library service that reports what you read.
    optional: true
    used_by: [reading]
    without_it: Reading sessions come only from what you tell the assistant.
```

- `pack_format`, `id`, `version`, `title`, `description` and `parts` are required. Evermatter refuses an unknown key, so a pack never relies on a field that this release ignores.
- `id` is a lowercase slug. `version` is a semantic version.
- A part has one of three kinds: `collection`, `skill` or `vocabulary`.
- `path` is relative to the managed root. It stays outside Sources, Evidence and reserved paths.
- A collection part is a manifest without rows, system-written keys or a `storage` block. A skill part is a `SKILL.md` page. A vocabulary part holds only `upsert` entries for one registry.
- A part refers to another part of the pack as `@<part id>`, for example `references: {collection: '@books'}` or `capture: {method: '@reading'}`. Install replaces each symbol with the identity or path that it creates.
- A capability is text for people and agents: what the pack can use, which skills use it, and what happens without it. Evermatter connects nothing.
- A pack holds at most 64 parts, 12 of them skills, 256 KiB a part, 1 MiB in all, 256 zip entries and 200 links. A skill's frontmatter is at most 4 KiB, and no value holds a tab. A frontmatter or manifest holds at most 3,000 YAML values, and `pack.yaml` or a vocabulary part 8,000.

## What a domain pack needs

A collection that declares references, a sensitivity floor or a summary view needs a collection store. Install never enrols a store, because enrolment is the owner's offline step.

1. Run `pack.preview` on the pack. It names a missing store precondition.
2. On a self-hosted vault without a writer-lease coordinator, set up the coordinator first.
3. On a self-hosted vault with a coordinator, enrol the collection store with the service stopped.
4. Run `pack.preview` again. The preview now lists no precondition.

A Cloud cell provides no collection store yet. A pack with references does not install there.

## Where a pack comes from

- A remote caller passes `{zip: <vault-relative path>}`. Store the zip in the vault first, with the existing upload flow.
- The CLI also takes a local folder or zip path. It refuses a pack folder inside the managed knowledge, because its skill would be live there. Keep the pack as a zip, or move the folder out of the vault.
- A remote call never reads a path on the host.

## Operations

Every pack operation is owner-only, because an installed skill changes what every turn can serve.

| Operation | Door | What it does |
| --- | --- | --- |
| `pack.list` | `inspect_memory` | Lists installed domain packs. Pass `next_cursor` in `arguments={"cursor": next_cursor}` for the next page. |
| `pack.preview` | `inspect_memory` | Shows what install or upgrade would do, with the `plan_id` that confirms it. Writes nothing. |
| `pack.install` | `manage_memory` | Applies the previewed plan, or resumes an unfinished install. |
| `pack.upgrade` | `manage_memory` | Applies a higher version of an installed pack. |
| `pack.disable` | `manage_memory` | Switches the pack's skills off. Collections and rows stay. |
| `pack.enable` | `manage_memory` | Switches the pack's skills back on. |
| `pack.export` | `manage_memory` | Writes selected parts of the vault as a pack zip. |

The CLI is `evermatter pack <action>`. REST calls the same command. All three reach the same code.

Every result starts with a short outcome that an agent can repeat to you. Codes, digests and per-part detail sit in a diagnostics part. Every refusal names what to change.

## Install a pack

1. Run `pack.preview` with the pack as `source`. The result lists each part with its action, each skill's whole text, each vocabulary key that would be added, each capability, and each precondition.
2. Read the skill text. A skill is an instruction that every later turn can follow, so show it to the person who owns the vault.
3. Resolve each collision that preview names. Pass `resolutions` that map a part onto an existing collection or skill with `{map: <identity or path>}`, or leave it out with `{skip: true}`. A collection whose title matches is listed as a possible match and is never mapped for you.
4. Run `pack.install` with the same `source`, the same `resolutions` and the `plan_id` from preview. Install refuses when the vault changed since preview, and names `pack.preview`.
5. Check the outcome. It names the parts that landed and the parts held for your review.

Install saves the plan and a copy of the source, then writes vocabulary, skills, and collections. It settles the parts before switching on the skills. If a run stops, repeat `pack.install` with the original source and `plan_id`. When the vault has an enrolled collection store, send the write to the service that serves the vault.

If preview cannot verify a collection identity, map the part using the collection's manifest path.

Install never revises a collection that you mapped. When the pack declares a field that the mapped collection lacks, or the collection requires a field that the pack does not declare, install holds that part. The pack's skills stay off until you settle it.

## Review held parts

A part that needs your decision appears in the review queue as a `pack_part_held` item. Open the item to compare the base, your text and the pack's text.

1. Call `list_review_items(categories=["pack_part_held"])` to see the first page.
2. While `meta.continuation` is present, pass it as `continuation` for the next page, even after an empty page.

Resolve it with `pack.preview` and then `pack.install` at the installed version, or `pack.upgrade` at a new one. Put one verb in `resolutions` for the part:

- `take_pack` applies the pack's version. For a mapped collection, preview shows the optional fields it can add together. Fields with references need a separate decision. If Records refuses the set, the collection stays unchanged.
- `keep_mine` keeps your part and records the pack's version as the new base.
- `accept_differences` accepts the blocking differences that preview listed for a mapped collection. The pack's skill may then fail to write until you adapt the skill or the collection.

Dismissing the review item does not resolve the part.

## Upgrade a pack

`pack.upgrade` accepts only a higher version of an installed pack. The same version is an install resume. A lower version is refused, and the refusal names the installed version.

Upgrade compares three versions of each part: the base as installed, your current part, and the pack's new part.

| Case | Result |
| --- | --- |
| New part equals the base | Your part stays. |
| You did not change the part | The new part applies. A skill is edited in place and keeps its identity, created time and status. A collection applies only when `records.validate` accepts the change against the current rows. |
| You changed the part and it now equals the new part | The new part becomes the base. |
| You and the pack both changed the part | The part is held for review. Your part stays as it is. |
| You deleted the part and the pack changed it | The part is held for review. |
| You deleted the part and the pack did not change it | The part stays deleted. |
| The part is new in the pack | It installs as in install, with the same collision rules. |
| The part is gone from the pack | It stays in your vault as your own content. |
| The part is mapped | It is never applied. It is held when the pack changed it. |

A change of natural key or storage needs a new collection, and the review item says so. A new skill arrives switched off. A disabled pack stays disabled through the upgrade.

## Switch a pack off and on

1. Run `pack.disable` with the pack's id. The pack's skills leave the catalogue and capture routing.
2. Check that every collection, row, view and vocabulary entry is still there. Disable deletes nothing.
3. Run `pack.enable` with the pack's id. The skills return to the status that their pack file declares.

One rule sets the status of each skill that a pack created. An upgrade pauses managed skills before changing collections. A held collection revision or a blocking mapped difference keeps them off until you resolve it. Install, upgrade, enable, disable and every held-part resolution apply that rule. The rule changes a status only where the page still carries the status that a pack operation last wrote, so a status that you set by hand stays.

## Export a pack

1. Run `pack.export` with the new pack's `pack` id and a `selection` that names its `version`, `title` and `description` and the `collections`, `skills`, `vocabulary` keys and `capabilities` to export. Export reads no rows.
2. Read the result. A refused finding blocks the export, and names the part, the field and the fix. Refused findings are references or links that leave the pack, the owner's name, and paths that start with the managed root's name, the vault's host root or a drive letter. Read every text for a folder path of your own before you accept.
3. Check each listed finding. The list includes URLs, view-filter values, indexed names, and name checks that could not run. Pass the ids you accept in `accept`.
4. Run `pack.export` again with `accept`. Export writes `<managed root>/_Packs/exports/<id>-<version>.zip` and names the path.
5. Read the exported text before you share the zip. The check does not read code, HTML, image text or headings, a name that two entities share, or any personal detail that matches no page of the vault.

On a self-hosted vault, `/download?path=` serves the zip. The CLI also takes `--to <path>` to write the zip to a local path. A Cloud cell refuses export. The self-hosted vault must hold the parts you want to export.

## The record of installed packs

Each installed pack has its own file under `Knowledge Base/_Packs/installed/`. That file holds the pack’s id, version, state (`installing`, `installed`, `upgrading` or `disabled`), the confirmed plan and `plan_id`, and its capabilities. For each part it holds the target, whether it was created, mapped or skipped, the base hash and base version, and whether it is held.

Install and upgrade keep each source they apply under `Knowledge Base/_Packs/sources/`. The installed-pack record gives the path of the source it applied. A kept source holds no `SKILL.md` page, so it exposes no skill. Evermatter keeps a source while any part's base names its version.

Every write to the record is guarded by its content hash, so two pack operations cannot overwrite each other. The record is apart from the selection file. Setup and the TUI rewrite the selection file and never touch the record, and an older release that reads the selection file reads the same guidance packs as before.

## The one pack list

Setup, the TUI and the bootstrap pack section read the selection file, the shipped catalogue and the record, and show one list:

- Each guidance pack shows whether it is selected.
- An installed domain pack shows its version and state. Setup, the TUI and bootstrap flag an incomplete list. Use `pack.list` to see all installed packs. Use `pack.preview` with the source to read the pack's capabilities.

Reading the list never installs, enables or changes a pack. Setup and the TUI never change a domain pack or the record. Use the pack operations above for that.
