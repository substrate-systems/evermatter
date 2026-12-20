## Context

A unit is already an object in Evermatter:

- **Reference.** It has a reference: the parent's id plus an anchor, or a fingerprint for an anonymous unit.
- **Search.** It has its own search lane: keyword search over the unit's own text, and unit vectors.
- **Relations.** Rich units author typed relations, which can end at another unit (`resolve-relation-fragment-targets`).
- **Store mode.** It can move and be embedded with alias forwarding (`extend-anchored-unit-identity`).

What a unit does not have is a record of what it concerns that a reader can look up. Today:

- **A link in a unit's text.** `[[Thing]]` inside a compact unit gives one page-level `links_to` edge, with no source unit for an anonymous unit (`epistemic_graph`, wikilink rows). `graph_unit_links` records a unit as the source only when the target names a unit: `_unit_link_rows` skips a fragment that is not unit-shaped.
- **Name mentions.** `_name_mention_rows` keeps the first matching unit per Entity per page (`first.setdefault(dst, ...)`). It skips the page's own Entity and every Entity the page already links. A second unit that names the same Entity gets no row.
- **Reverse lookups.** Page-grained ones exist: `links_to` edges keep `raw_target` when the target page is missing, and `inbound_name_mentions` pages the derived mentions of an Entity. No lookup returns the units that concern a thing.
- **Source citations.** A unit can cite its own evidence. A file-mode compact capture lifts citations to the page. Store relationships can cite a source at unit grain.
- **Two write refusals hide the fix.**
  - `observe_memory` takes a unit by its short id in `unit`, and by its full reference in `unit_ref`. A full reference passed in `unit` is refused with "names no unit of this note", even when the unit is in the body (`_bind_unit_id`).
  - An agent that passes the Entity page field `entity_type` to `create_note` gets "has no field entity_type". The refusal never names `connections.create_entity`, the operation the skill teaches for a new Entity.

**The mechanism, seen in an incident on 2026-12-18.** A note about one subject holds compact observations about another subject. Confirming an identity supersedes an observation: a rich successor links `[[Person]]` and `[[Company]]`, and the original keeps its anchor. The Entity pages were refused, and a later write to the original was refused as above. So no mention, graph edge or reverse lookup reached the units.

The recall-accuracy programme owns retrieval over these signals, the recall timeout that reads as "nothing matches", and the regression evaluation, which asks plain questions through the MCP handler. This change owns what a unit records, the read that looks it up, and the Entity refusal above. The uploads-and-saves programme owns the `observe_memory` refusal.

## Goals and non-goals

Goals:

- **Subjects.** A unit records each thing it concerns. One read returns every unit that concerns a thing, whichever note holds it, with each unit's currency, dates and source.
- **Unknown pages.** A thing that has no page still collects the units that link it.
- **References.** A held unit reference, or a reference to a superseded unit, leads to the current unit. The write tools accept the reference that reads return.
- **Sources.** Each unit returned states its source: its own citations, or its page's sources, labelled by grain.
- **Time.** A superseded recall lead says so, and the capture skill records change correctly.

Non-goals:

- **No unit record, unit UUID or storage move.** The 2026-11-24 ruling in `extend-anchored-unit-identity` stands. This reverses a statement in the gap assessment of 2026-12-18, which said the operator's direction reopens that ruling. The evidence since then:
  - In the incident, no unit's id changed. Confirmation created successors, and supersession leads an old reference to its successor.
  - The failed write was refused by a tool defect, which the uploads-and-saves programme fixes (D7), not by an id change.

  An independent unit UUID stays gated by `close-memory-loop` 3.17.
- **No ranking or recall-lane change.** The recall-accuracy programme owns ranking. `add-activation-temporal-currency` already orders history last within a role.
- **No new unit times.** Phase two owns `observed_at` and `known_at`. The latter requires admitted revision evidence.
- **Source publication.** Link capture already separates publication from capture. This change adds no field for other Source types.
- **No change to how a capture commits.** Each mode keeps its citation rules.
- **No published dates on leads.** `add-activation-temporal-currency` keeps a page's time internal; this change adds no date to a lead.

## Temporal coverage

A date answers one question. The absence of one date never makes another date its substitute.
These tables cross the kinds of time and the states with the objects that supply evidence for them.
A dash means no general contract for that fact. An individual collection can still define a field.

| Object | Event | Publication | Ingestion | Observation | Effective period | Revision |
|---|---|---|---|---|---|---|
| Note | Dated event unit | Cited Source | Source capture | — | Unit dates | Retained page change |
| Entity | Dated event unit | Cited Source | Source capture | — | Unit dates | Retained page change |
| Record | Collection field | Cited Source | Row write | Collection field | Supported field spans with `stated` or `written` basis | Recorded versions |
| Source | Stated event | Link publication when supplied | Capture | — | — | Retained recap edits |
| Relation | — | Cited Source | Parent evidence | — | Authoring unit dates | Retained evidence only |
| Plan | — | Cited Source | Item write | — | — | Item revisions where retained |

A citation dates the evidence. It does not date the claim or identify when memory first learned it.
A retained change dates a revision. The page history reader explicitly leaves coverage unverified.
A row or item write dates the entry in the collection. It says nothing about when its source arrived.

| Object | Historical | Current | Planned | Superseded | Uncertain |
|---|---|---|---|---|---|
| Note | Lifecycle or ended unit | Applicable live unit | Pending material | Page pointer or unit pair | Authored assessment |
| Entity | Earlier state | Declared state page and eligible units | Pending material | Page pointer or unit pair | Authored assessment |
| Record | Earlier effective span or prior version, according to question | Current field value | Planning owns intent | Replaced point in history | Collection evidence |
| Source | Earlier evidence | Latest retained text only | — | Revised recap | Missing or disputed provenance |
| Relation | Ended edge | Applicable edge | Parent eligibility | Authoring assertion replaced | Unresolved endpoint |
| Plan | Retained revisions | Current intention only | Authored bucket and optional intended window | Authored replacement | Undecided outcome |

No lifecycle class proves truth. A scheduled date does not prove that the event happened.
Use the governing object contract when these states overlap.

| Question | Existing contract and remaining work |
|---|---|
| What happened, when was it published, and when did it arrive? | `semantic-unit-language` governs `occurred_at`. Link capture keeps `published` separate from `captured`. Keep unknown publication dates absent. |
| Is the claim current, planned or uncertain? | `context-activation` and `markdown-relations` supply lifecycle and precision. D4, D9 and D10 apply them during lookup, recall and capture. |
| What did a source observe, and how closely can it place the event? | Phase two adds `observed_at` with precision. A retrospective account keeps its own evidence date and the uncertainty of the reported event. |
| What held then, and what did memory know then? | Phase two uses `valid_at` for applicability and `known_at` for admitted revision evidence. Missing dates are indeterminate. Missing revision evidence is unavailable. |
| What changed and why? | Phase two compares those reads and connects decisions to alternatives, constraints, reasons and evidence. Keep the existing supersession and evolution readers. |
| What record value held then? | Use `record-value-timeline` where supported. Preserve `stated` or `written` as the effective time basis. Corrections replace earlier points. Unsupported collection timelines are unavailable. |
| What did a record or plan say then? | Only independently admitted revision history can support this answer. A corrected point survives in Records history even after leaving the effective timeline. Missing revision evidence means unavailable. |
| When was work intended? | Under `planning` the horizon is an authored bucket. Only optional `window_start` and `window_end` date the intended window. Neither proves execution or establishes the validity of a fact. |
| What reaches an agent automatically? | D4 serves dates, origins and evidence. D9 keeps the history label through compact recall. Phase two attaches observation and revision evidence to temporal results. |

## Decisions

### D1. A unit's subjects

Each origin identifies evidence in the unit itself.

| Origin | Evidence |
|---|---|
| `wikilink` | A page link in the unit's own text, including a target with no page yet |
| `relation:<kind>` | An authored unit-to-page relation in Markdown or the store, except a citation |
| `name_mention` | Prose in the unit that names an Entity by its title or alias |

Use the same Markdown regions, link resolver and name matcher as the page graph.
Exclude embeds, links between units, metadata and citations from the text walk.
The first mention on a page, a link elsewhere on that page and the page's own identity cannot suppress a unit's match.
Record mention dependencies before those page-level exclusions so later name changes invalidate every affected unit.
Leave page-level `links_to` and `mentions` unchanged. A link or name never supplies an inferred relation type.

### D2. Index the missing origins and reuse the graph's typed edges

`epistemic_graph.create_row_schema` owns one derived table for page links in unit text and per-unit name mentions.

```
graph_unit_subjects(
  source_path  TEXT NOT NULL,
  src_key      TEXT NOT NULL,
  ordinal      INTEGER NOT NULL,
  origin       TEXT NOT NULL,
  subject_path TEXT,
  subject_key  TEXT NOT NULL,
  spelling     TEXT NOT NULL,
  line         INTEGER NOT NULL,
  PRIMARY KEY (source_path, src_key, ordinal)
)
INDEX (subject_path, source_path, src_key)
INDEX (subject_key, source_path, src_key)
```

- Use the occurrence key from `graph_nodes` for an anonymous or anchored unit. Keep one row per distinct origin and target in the unit, with its first line.
- Keep the resolver spelling of a link without its fragment. Preserve path and stem precedence over a normalized title.
- Index each alias under its file key in a separate namespace. A second owner rules out a unique match.
  These file rows have no unit or authored line and never appear as origins.
- Use the mention matcher's key and case rules for a name. Keep the two lookup namespaces distinct.
- Replace these rows with the page's graph rows. Include deletion, relayout, publication, migration, store guards, governed views and table inventories.
- Keep currency out of the table. The working set supplies it at read time.

`graph_edges` already has unit keys on anonymous occurrences. The store projects its relationships into this same stream even when the Markdown does not change.
Read typed candidates there by `(dst_page_key, source_path, src_key)`, adding the compound index for keyset seeks.
Use the graph's selected occurrence, target resolution and scoped relation registry. Require a unit source and a page target.
Exclude page-authored relations, unresolved kinds, unit targets and relations with the `sources` behaviour from this stream of subjects.
Mark stored origins as stored and omit the line when no authored line exists. Never invent a line from the unit's position.

Filtering page backlinks would reread every referring note. Widening `graph_unit_links` would mix page and unit targets in incoming-reference checks.
The two new text indexes and the edge index cost space and write work on derivation. No second relationship projection needs synchronization.

### D3. A subject is found through its page and its names

`units_concerning(subject)` takes a page reference or a plain name, and resolves it to a key set:

- **For a page:** the page's path, plus its title, its filename stem and every alias, keyed by both the resolver key and the mention key. The read matches `subject_path` against the path, and `subject_key` against the names.
- **For a name with no page:** the name alone, keyed both ways.

Resolve link names against current evidence on read. A name match cannot override another page's resolved path. The path stream includes stored and Markdown unit relations.

- **A rename or an added alias.** A link to an old spelling remains discoverable through its unique retained alias. The existing re-derivation also refreshes `name_mention` rows.
- **A page created later.** A `wikilink` row written while the page did not exist matches the new page by its title.

A plain-text name before its page exists yields no row. A mention needs an Entity title or alias to match.

**Ambiguous names.** When several pages carry a name, it matches only rows that resolved to the page asked for. A row with a NULL path is never attributed to one of several candidates. This follows "An ambiguous longest match SHALL yield no edge".

**Bounds.** An Entity's alias count bounds the key set. Try the path, title, stem and aliases in declaration order. Deduplicate lookup keys. A read above 32 keys uses the first 32 and reports `incomplete`, naming the reason.

### D4. The read and what it returns

`units_concerning(subject, *, caller, limit=50, after=None)` returns one entry per unit.

**Currency.** Resolve the page, its current unit references and its selected registry in one request snapshot.
Build the working set's items for all admitted units on each candidate page before selecting matching units.
Include replacements that do not name the subject or fall outside the page of results. Keep lifecycle classes on archived, pending and abandoned pages.
Use the page status and successor pointer as `working_set._unit_items` does, including a pointer on an otherwise active page.

Call `working_set_currency.annotate(..., pairs=True)` with the current catalogue and visibility, as `session_units.admit` does.
It resolves qualified targets and includes the store's saved same-page replacements.
Take `superseded_by` directly from those pairs. Do not resolve a second time or follow a replacement across notes.
Use the annotated lifecycle class and `working_set_currency.state` for history and the review date.
A false history flag says nothing about whether a pending or abandoned item holds now.
If `CurrencyUnavailable` affects a page, omit its currency and mark the answer `incomplete` with a reason.
Report `unavailable` when no matching page has readable currency. Never substitute false.

**Order and paging.**

- Use `(source_path, src_key)` order within every key, including the typed edge stream. Seek strictly after the last returned pair.
- Merge batched index seeks, deduplicate unit keys, and apply egress before paging. The default and maximum page size is 50.
- Scan at most one page of candidate rows per seek. Continue past rejected or duplicate rows with the index tie-breaker within the read budget.
- Stop after finding one further admitted unit, reaching the end or exhausting the budget. A cursor names only the last returned pair.
- Fetch page states and evidence for admitted units in batches. Bound origins and citations separately at the relationship page size.
- On overflow state which list is incomplete. Never split one unit across pages or claim that a partial list is exhaustive.
- On budget exhaustion return only the complete ordered prefix with `incomplete`. No cursor advances past an unexamined earlier candidate.

**Each entry carries:**

- its reference, in the form that `read_page(part="units")` returns and `observe_memory` accepts (D7);
- its parent;
- its categories;
- its origins, with lines where authored, and any evidence limits;
- `as_of` and `until` with their precision from `date_precision.stated`, and the original `occurred_at` when present;
- the currency verdict above;
- its admitted evidence at its actual grain (D6).

The units of the subject's own page are entries like any other.

**Egress.** Resolve and authorize the requested page first. A withheld subject reads as absent.
As for `read_page(part="units")`, a restricted principal receives the existing `page_units` unavailable reply before any subject scan.
Listing exact unit references would expose identifiers and fingerprints that the released view excludes. Direct authorized page reads stay available.
Apply the direct unit read's full-page and carrier exclusions to every contributor. Check each origin, successor and citation independently.
Omit withheld evidence without disclosing any count or reference. A visible supersession stays superseded if its successor cannot be shown.
Only admitted rows affect the cursor or the decision to offer another page.

**Coverage.** Report `available`, `pending`, `incomplete` or `unavailable`. Include only proven counts for a caller who can see them.
A missing table during an upgrade means pending. A name walk still in progress or a failed derivation cannot give a complete answer.
Preserve incomplete reasons even when a pending build also limits coverage.

**Agents read it in two places.**

- `read_page(page, part="about")` returns the units that concern the page.
- The recall-accuracy programme decides how `find` and `recall_context` use it.

A read by a plain name, with no page, is an internal read for those consumers.

### D5. Which readers may count a subject as a link

- **Authored subjects.** `wikilink` and `relation:<kind>` subjects are authored links at unit grain. A reader may count them as links.
- **Name mentions.** A `name_mention` subject stays derived. "Readers label a derived mention and never count it as a link" still binds find ranking, graph hits and referent corroboration. `units_concerning` returns these rows labelled by origin.
- **Recall.** Whether recall may route a candidate through a labelled derived mention is a change to that reader rule. The recall-accuracy programme owns that change.

### D6. A unit's source

Select the unit's citations from the same authorized relation stream, using the registry `sources` behaviour.
File-mode compact writes lift citations to page `sources`. A compact unit in the store can hold an exact relationship.
Use `grain: unit` for the unit's own visible citations. Use `grain: page` for page evidence only when no unit citation applies.
Do not promote page evidence, infer a missing citation from a failed lookup or fall back because a citation was withheld.
Bound evidence reads as in D4. Fetching more than the relationship page size must not expand the full adjacency list.

### D7. References that writes accept

- **Old references.** Reading a unit by the reference of a superseded unit serves `superseded_by` and the successor's reference. "Units Show Their Supersession" requires this for page reads. The build adds it to the read by reference where it is missing.
- **Full references in writes: a dependency.** `observe_memory` will accept the reference form that reads return, so a held reference can be written to. The uploads-and-saves programme owns that fix, ships it in its own batch and names the PR. This change depends on it, and does not build it.
- **Each mode, honestly.**
  - In store mode, an edit or a move keeps a held reference through its alias.
  - In file mode, an anchored unit keeps its reference across edits. `add_observation` anchors every unit it writes.
  - In file mode, an anonymous hand-written unit changes its reference when its text changes ("semantic edits SHALL change anonymous references"). File mode does not support moves.

  The diagnostics part of the `read_page(part="about")` response states the vault's mode.

### D8. The Entity refusal names the operation that creates one

The refusal is triggered by a field that `create_note` refuses and that `connections.create_entity` declares. Both declarations compute that set, so a shared field such as `summary` never triggers it. The declarations decide how to handle `aliases` too. The refusal names `connections.create_entity` and that operation's required fields. It reads them from the operation's own declaration (the create-entity entry in `operation_entries`), never from a list kept here. `create_note` gains no Entity path, because the skill teaches `connections.create_entity` for a new Entity. The uploads-and-saves programme owns that operation and its declaration.

### D8a. Category guidance follows the registry

The `add_observation` and `edit_note` category fields use one description built from the shipped category registry.
It explains that a unit can serve several purposes, with its primary category first. One purpose takes one key.
The description points to the scoped vocabulary lookup for local additions. Shared tool descriptions never include vault data.

### D9. A recall lead that is history says so

Publish the effective page status on each page candidate. A successor pointer takes precedence even if the status still says active. Each candidate carries the resulting `status`, and the `history` verdict that the lifecycle status ordering (`lifecycle_statuses`) gives for that page, the same ordering `working_set_currency.state` reads. A superseded candidate also carries its successor.

- Both the successor reference and title pass the egress guard. A withheld successor reads "superseded" with no name.
- The label comes from that ordering and the page's supersession links only. It carries no date, because `add-activation-temporal-currency` keeps a page's time internal. No text cue is read, so `_DEADLINE_CUE` reaches no new surface.
- Keep the fields in `recall_summary.project` and the full reply. Use `vault_skills.task_lead_label` in the service budget and generated hook, including carried leads. Fit the label with its lead or omit the lead. Ranking stays with the recall-accuracy programme and with `add-activation-temporal-currency`.

### D10. Capture records change correctly

The capture skill, in `_scaffold/_Schema`, teaches three outcomes:

- **A change in the world.** When the last day is known, close the old unit with `until` and add the new unit.
  If the change is confirmed but its date is unknown, record the change with `edit_note(action="supersede_observation")`. Use the old unit's returned identifier.
  This links the successor and retires the old assertion without inventing an end date. The new text records what changed.
  A supersession link alone cannot prove that the old assertion was wrong.
- **A correction.** Supersede, and keep what was believed.
- **A plan.** Record it as planned, and retire nothing.

On a requested capture, record an uncertain report as open. A hypothesis, question or plan alone cannot end a fact. The skill prescribes no fixed reply.

An agent sets `until` with `edit_note(action="edit_observation")`. The date at day precision is the last day the fact held.
Reuse the governed date parser, date order check, drift guards and existing promotion to a dated unit.
A date-only edit preserves the text, anchor, categories, links, tags, context, other dates and their precision.
Preview resolves the same unit and validates the same edit without committing.
Both `read_page` parts `units` and `about` expose the dates with their precision. D4 delegates the history boundary to the working set.

### D11. Migration

- **Mechanism.** Store mode rebuilds graph rows on `OWNER_SCHEMA_VERSION`; it reads `epistemic_graph.SCHEMA_VERSION` only while migrating.
  - Version 15 belongs to `type-units-with-several-categories`.
  - This change takes owner version 16 and bumps `epistemic_graph.SCHEMA_VERSION` from 19 to 20 for file mode.
  - It merges after that change.
- **Serving.** Advance `SERVING_CHECKED_THROUGH` only with the owner reader checks. Keep the existing serving floor. Prove older reads still work with absent or partial subject tables.
- **What does not rebuild.** Units are not re-embedded, and `PARSER_VERSION` stays.
- **During the rebuild.** `units_concerning` answers `pending`. Show only proven counts to callers with full visibility.
- **Measurement.** The rebuild is measured once, on a synthetic vault at the size of a large real vault. The timing goes to private evidence only.

### D12. Adopting `add-activation-temporal-currency`

Task 1.5 needs all three results before archive.

1. Run the compiler's v5 negative controls, including gate removal and disabled compiler.
2. Run the continuity group on the real compiler. All four keyed cases must pass.
3. Compare the hosted activation p95 on the merged categories baseline and this change using `latency-measurements.yml`.

Use the same maximum-conversation fixture, configuration and compiler in `test_latency_gate.py` on both revisions.
Compare with and without conversation separately. Neither p95 may grow over 10 percent.
This measures the anchors packet covered by the change. It cannot certify another compiler or the latency of a live service.

### D13. Scale

Use the store load target in `extend-anchored-unit-identity` (pages, units, edges and hub fan-out) and the `watch-ordinary` read budget from `src/evermatter/request_latency_contract.json`.
Exercise `read_page(part="about")` on the shared hub at that target, including a full page, a continuation and a high fan-out author.
Measure warm MCP dispatch p90 against the ordinary read threshold on hosted runners. Record coverage and errors beside timings.
Keep the existing small dense fixture as a separate regression check. It cannot stand in for the store target.
Collect query plans and statement counts as the hub grows. Batch page reads, registry access, resolution, currency and release checks.
Do not collect all incoming edges or issue a query per unit.

## Risks and trade-offs

- **Overlapping rows.** Wikilinks and mentions overlap when a unit both links and names the same Entity. Both rows stay, because their origins differ and so do their reader rules. The read merges them into one entry.
- **Ambiguous names.** A row that keeps a NULL path for an ambiguous name is reachable only by that plain name. The read reports it as unresolved, never as a match to one page.
- **The index changes no answer until retrieval reads it.** The regression evaluation of the recall-accuracy programme marks the cases that need the index as known gaps until both ship. `read_page(part="about")` gives agents the read at once.

## Proof plan

**Workflow altered.** A thing's units are looked up from any note, through `read_page(part="about")`.

**Highest-level check.** A handler-level test on a temporary vault, through the MCP handler. One note about an unrelated subject holds two units:

- a compact unit that links `[[Person]]` and `[[Company]]` while neither page exists;
- a compact unit that names the person in plain text.

Then:

1. `read_page(Company page, part="about")` returns the first unit once the Company page is created.
2. `read_page(Person page, part="about")` returns both units after the Person page is created, as two entries, the first listing two origins if it also names the person.
3. Adding an alias finds a unit written with the alias.
4. Each entry's `lifecycle`, `history`, review date and `superseded_by` equal what the working set's sources give for the same unit, on every path. A unit on a planned page reads `lifecycle: pending` with `history: false`, never as `live`. A missing recall checkpoint on one page reads `incomplete`. In store mode, a successor saved by the store is named by its own reference, checked against the successor unit itself. The paths are a same-page supersede, `supersede_note` on the unrelated note, archiving it, abandoning it, a draft page and a planned page, a unit with `until: 2026-12-31` at month precision read on 2026-11-30 and on 2026-12-01, and a successor on another note.
5. Compare a restricted caller's reply with and without hidden rows. Both replies must match the unavailable unit listing.
6. Replace a unit through a qualified same-page target. Its successor drops the subject. A one-entry read must still show the replacement.
7. Change a store relationship without changing Markdown. Verify the subject and source on the next read.
8. Remove an origin carrier and withhold a cited Source. Neither can appear in the response.

**Other tests, one per realistic failure.**

- A second unit that names an Entity on the same page gets its row, and so does a unit on the Entity's own page.
- A cited relation is not a subject.
- A read across 33 keys uses the first 32 and reports `incomplete`. Every seek stays within the batch size.
- Page one unit at a time through overlapping aliases, a withheld prefix and repeated origins. Every visible unit appears once with all its origins.
- Preview a date-only edit, check that the unit has not changed, then commit. Verify the dates, evidence and next-day history through both modes.
- The read answers `pending` during a rebuild.
- The `create_note` refusal names `connections.create_entity` and its declared fields for `entity_type`, and does not fire for `summary`. The declarations decide `aliases`.
- An archived page and an active page with a successor carry history through full recall, compact recall and the installed hook. Withhold the successor and repeat at the packet limit.

**Real-model check.** Use the frozen invented cases and independently labelled keys.
Initialize a clean isolated vault per case. Prove preview, commit and readback with deterministic inputs before running either arm.
Compare the same tools with and without the new capture guidance. Compare old and new category guidance separately on single and multiple purposes.
Keep the model, client and turns fixed. Start with one paired draw per case. Include reports, corrections, plans, refusal, crisis and an outage injected at transport.
Score the committed state from readback, including dates, retained history and unchanged records where no write was called for.
Record failures and abstentions separately. An attempted call cannot prove a save.
Record the cost before the run and its result in the evaluation collection. Retrieval quality stays with the recall-accuracy programme.
