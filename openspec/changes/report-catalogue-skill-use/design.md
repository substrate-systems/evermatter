# Design

## Context

`served_context.finalize` writes one private row per served response, after terminal egress (`governance/egress.py`, `_record_served_activation`). `method_use.report` joins the newest `MAX_JOINED_ROWS` (2000) rows that hold a task-context method item with the host's read and write logs, within `METHOD_USE_WINDOW_MINUTES` (120) of each serving. It resolves each distinct reference with its own lookup.

The skills catalogue (`skills_context`) returns a block in state `ready`, `unchanged` or `empty`. Its `generation` is a digest of `items`, `names` and `omitted`. A `ready` block lists `items` with a summary and `names` for items that fit by name only. `turn_items`, chosen for the turn, are sent on every turn that has them, whether the block is `ready` or `unchanged`. A block is `unchanged` only when the client returns the generation it holds; a client that returns nothing gets `ready` every time. `_pin` holds, for the invocation, the block and the served units of every item it delivered, named ones included, each with its `ref`. Terminal egress releases the block only when every one of those units is kept.

## Goals

- Show the owner of a default install whether catalogue skills were read after they were offered.
- Show whether a skill's linked skills were read after it, on any install.
- Keep the readout bounded and the activation write small.

## Non-goals

- Inferring relevance or selection from an offer.
- A conversation key on the HTTP transport.

## Decisions

### D1. Record the generation per row, and the offered references once per generation

The row gains two columns, added by migration as `task_context` and `positions` were: `skills_generation` and `skills_turn_refs`. `skills_turn_refs` holds the references of the skill `turn_items` of that response, in either state.

A new table `catalogue_offers (generation PRIMARY KEY, refs, recorded_at)` holds the references of the skills in the catalogue's `items` and `names` once per generation. The pinned served units carry no kind, so `compile_block` pins one more value beside the block and its units: the references of the listed and named candidates whose kind is skill, which it already holds with their kind. `finalize` takes that list from the invocation's pin for the generation, after egress released the block, so no lookup is added. `INSERT OR IGNORE` makes a repeated generation cost one indexed probe. A row records `skills_generation` only for a `ready` or `unchanged` block, as `held_session_generation` does, and the offers row is written even when its list is empty, so a catalogue of collections only never reads as unrecorded. `compile_block` builds its candidates before the `unchanged` branch, so it pins the skill references in both states, and an `unchanged` response fills a missing offers row itself. `read()` decodes `skills_turn_refs` with the other JSON columns.

An `unchanged` row carries the same generation as the `ready` row that listed its items, so the readout knows what that conversation held without a second copy. The count of offers is then the count of rows that carried the generation, whatever the client does with the token.

Rejected:
- **Refs on every row.** A full list per `ready` response grows the sidecar with every response of a client that never returns the token.
- **Refs in the response.** It grows what the agent reads, to serve a report that only the owner reads.

### D2. Catalogue offers report reads after an offer

The readout reads the newest 2000 rows that carry a skills generation or turn references, and the `catalogue_offers` rows they name. For each skill it reports:

- `offered`: the rows that offered it, from the generation or the turn references;
- `opened`: the reads of the skill page, or a file in its folder, that fall within the window after at least one offer, as a count, with a state;
- `offers_open`: offers whose window has not closed;
- `offers_uncovered`: offers whose window starts before the read log's oldest event or while logging was off.

The state of `opened` is `observed` when the count is above zero. It is `not_observed` when the count is zero and at least one offer has a closed window that the log covers. It is `unknown` when every offer is open or uncovered. A skill offered all day on a busy host can then still read `not_observed`, from its earlier offers.

A row whose generation has no `catalogue_offers` row cannot say what it offered. This happens when the best-effort insert failed, or when a conversation still holds a catalogue served before the release. The report counts such rows as `offers_unrecorded`, at the top of the section, and never as zero offers.

Each read counts once, however many offers precede it. The catalogue offers every listed skill to every conversation, and the logs carry no conversation identity, so counting per offer would mark many offers by one read. The meaning says that `opened` counts reads by any work on the host within the window after an offer.

A catalogue offer reports no `followed`: an offered list asks for no write. A skill can be both a method item and an offer in one response; each section counts it, and the meaning says that the sections overlap. A skill offered only by name is counted, because the table holds `names` references.

### D3. Linked skills opened, from the read log

For each skill the report counts, the readout takes the skills its body links, using the same link resolution as the `skill` block (`skill_block.linked`), and resolves their pages in the batch of D5. A linked skill page is a page whose file name is `vault_skills.SKILL_FILE`. For each read of the skill that the report counts, `linked_opened` is observed when the read log holds a read of a linked skill page, or a file in its folder, within the window after it. The count and state follow D2. A skill that links no other skill reports `linked_opened` as `unknown`. Links are read from the skill as it is now, not as it was when served, and the meaning says so.

`_destinations` drops a linked skill page. A write to another skill is an edit of that skill, not a step of the method. The canonical rule that a method linking nowhere reports `followed` as unknown becomes "a method with no destination".

### D4. Activation's one added write

The canonical requirement says activation does no extra work for the readout. This change modifies it: activation writes the catalogue generation and the turn references in the row it already writes, and inserts a `catalogue_offers` row only for a generation it has not seen. Nothing else runs at activation.

### D5. Batched resolution

The readout collects every distinct reference from method items, offers and turn references, and resolves them together. Resolution runs the same three steps as `memory_refs.resolve_identifier_read_only`, each on the whole set:

1. pass path-form and `exomem://` references through;
2. in store mode, ask `_store_identity_owners` for the rest in one call;
3. resolve what remains with one `paths_for_ids_read_only` call, and treat several owners as ambiguous, as `_one_owner` does.

Linked skills of every counted skill are resolved together the same way. This replaces the per-reference lookup in today's method query, which is old debt. When a batch step fails, as on a store backlog refusal, the references it held stay unresolved and their evidence reads `unknown`; the rest of the report stands.

### D6. Retention

`sweep` deletes `catalogue_offers` rows that no retained `served_context` row names, after its existing deletes. The table is bounded by the distinct generations within the row retention.

## Risks

- **Fan-out.** Every listed skill is offered to every conversation. The readout counts reads, not marked offers, and says that any work on the host can produce them.
- **Client dependence.** `offered` counts responses. A client that calls recall more often offers more. The meaning says that offers count responses, not conversations.
- **A renamed reference under one generation.** The generation digests names, not their references. A named skill whose reference changes while its name stays keeps the first reference in `catalogue_offers`. The meaning says so.
- **A method-fit contract.** A skill delivered as a method contract carries its body and is never read, so `linked_opened` misses links read after it. Method-fit is off by default.

## Proof

- Unit tests: a name-only offer counted; turn references recorded on an `unchanged` row; one read after several offers counted once; `not_observed` from closed offers while a newer offer is open; a row whose generation has no offers row counted as unrecorded; a collection in the catalogue left out; a linked skill read after a catalogue skill read; a write to a linked skill not counted as `followed`; a row from before the migration counting nothing.
- Activation: the p50 of the `working_set.served_context` span, before and after, on a generated catalogue at the shipped bounds.
- Readout: the report on 2000 rows over a generated vault of production size, before and after, with the query count of resolution.
- Installed: on a release, read the readout after an ordinary conversation that opens a catalogue skill, and confirm that the catalogue section counts that read.

## Migration

Rows written before this change carry no generation and count nothing under `catalogue`. The meaning says that the catalogue section starts with the release that records it.

Undo: revert the release. The added columns and table stay and nothing reads them.
