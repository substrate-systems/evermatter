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
- **Source citations.** A rich unit keeps its own citations (`derived_from`, `cites`). A compact unit's citation lifts to the page's `sources` and the capture commits compact ("Compact observations lift source citations to the page").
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
- **No new unit times.** `known_since` and `observed_at` belong to the phase-2 change on time, which designs `known_at` from stored page versions.
- **No publication time for Sources.** If the read-only review case fails, it gets its own change.
- **No change to how a capture commits.** A compact capture that cites a Source still commits compact and lifts the citation to the page.
- **No published dates on leads.** `add-activation-temporal-currency` keeps a page's time internal; this change adds no date to a lead.

## Decisions

### D1. A unit's subjects

A unit's subjects come from its own text and its own relations:

| Origin | From |
|---|---|
| `wikilink` | each `[[Target]]` or `[[Target\|label]]` in the unit's text whose target is a page, or a name with no page |
| `relation:<kind>` | each typed relation from a rich unit whose target is a page, except a relation with the registry `sources` behaviour (a citation is a source, not a subject) |
| `name_mention` | each Entity title or alias that the unit's text names, matched as "A page derives a connection to each Entity it names without a link" matches. The page-level exclusions of that rule do not apply here: each unit gets its own row, even when the page already links the Entity or is that Entity's own page. |

- **Neither kind of link is a subject.** An embed (`![[...]]`) is not a subject. A link whose target names a unit stays in `graph_unit_links`, because a link between units is not a thing the unit concerns.
- **No inferred semantics.** A `wikilink` subject is not a typed relation. "Compact observations SHALL NOT acquire inferred typed relations" still holds: the row records which unit holds the link, and nothing more.
- **Existing edges keep their meaning.** The page-level `links_to` edge and the one-per-page `mentions` edge keep their rows and their readers.

### D2. One derived table of subjects

```
graph_unit_subjects(
  source_path  TEXT NOT NULL,    -- the note that holds the unit
  src_key      TEXT NOT NULL,    -- the unit's key, as graph_unit_links.src_key
  ordinal      INTEGER NOT NULL, -- position among the unit's subjects
  origin       TEXT NOT NULL,    -- wikilink | name_mention | relation:<kind>
  subject_path TEXT,             -- the resolved page, or NULL
  subject_key  TEXT NOT NULL,    -- the name, keyed as its origin resolves it (below)
  line         INTEGER NOT NULL,
  PRIMARY KEY (source_path, src_key, ordinal)
)
INDEX (subject_path, source_path, src_key)
INDEX (subject_key, source_path, src_key)
```

- **Ownership.** `epistemic_graph.create_row_schema` owns the table. It derives with the page's other graph rows ("The connection derives with its page's other graph rows").
- **Deletion and registration.** Every place that deletes a page's `graph_unit_links` rows also deletes its `graph_unit_subjects` rows. The store guard, governed views and the table registry list the table. `type-units-with-several-categories` did the same for `graph_unit_categories`.
- **Keys.** A `wikilink` row is keyed by the link resolver's own identity key, the one `vault.py` uses to resolve a title or a filename stem. A `name_mention` row is keyed as the mention rule matches: NFC, with a one-word name keeping its case. A `relation:<kind>` row is keyed by its resolved page.
- **No currency in the table.** The table records who concerns what, and nothing about currency. Currency has one definition, the working set's currency contract (D4), and the table keeps no second copy of it.
- **Volume.** One row per distinct link, typed page relation and named Entity in a unit. A unit's text bounds the count, as it bounds the page's existing link edges. No cap drops rows.

**Why a table and not a read-time filter.** The read-time filter would take the pages that link or mention a thing (`links_to` edges with `raw_target`, `inbound_name_mentions`), then filter their units from the lexical store by text. It needs no schema change. But its cost grows with every note that names the thing, multiplied by that note's units, on every call. It also reads two stores in file mode, and it cannot page without loading all of them. The table answers a page of results by index scans whose cost grows with the page size and the key count (D4).

**Why not widen `graph_unit_links`.** Every reader of it assumes the target is a unit: the incoming-reference preflight, `REFERENCED_UNIT_CHANGED` and fragment resolution.

**Why not reuse `graph_edges` for relations.** Its unit-sourced rows name an anonymous unit by no key, so one indexed read could not return the unit.

### D3. A subject is found through its page and its names

`units_concerning(subject)` takes a page reference or a plain name, and resolves it to a key set:

- **For a page:** the page's path, plus its title, its filename stem and every alias, keyed by both the resolver key and the mention key. The read matches `subject_path` against the path, and `subject_key` against the names.
- **For a name with no page:** the name alone, keyed both ways.

Names resolve at read time, so these changes need no row rewrite:

- **A rename or an added alias.** A unit that named the old spelling is found through the alias the Entity keeps. The existing re-derivation also refreshes `name_mention` rows.
- **A page created later.** A `wikilink` row written while the page did not exist matches the new page by its title.

A plain-text name before its page exists yields no row. A mention needs an Entity title or alias to match.

**Ambiguous names.** When several pages carry a name, it matches only rows that resolved to the page asked for. A row with a NULL path is never attributed to one of several candidates. This follows "An ambiguous longest match SHALL yield no edge".

**Bounds.** An Entity's alias count bounds the key set. A read above 32 keys uses the first 32 and reports `incomplete`, naming the reason.

### D4. The read and what it returns

`units_concerning(subject, *, caller, limit=50, after=None)` returns one entry per unit.

**Currency.** For each returned unit, the read asks the working set's own currency sources and returns their answers unchanged. It defines no currency rule of its own. Each answer comes from one place:

- `lifecycle`: the unit's lifecycle class (`live`, `pending`, `superseded`, `retired` or `abandoned`), as `lifecycle_statuses` gives it for the page's status, after `working_set_currency.annotate` marks a unit that another unit on its page supersedes;
- `history` and the review date: `working_set_currency.state` for that item;
- `superseded_by`: `working_set_currency.same_page_supersessions`, which, like the working set, sees supersession on the same page only. In store mode the read passes it the store's saved supersessions (`stored`, from `unit_edges.current_supersessions`), as `annotate` reads them, so a superseded unit always names its successor.

`history: false` does not mean current. A planned or draft unit is `pending`, and a dropped unit is `abandoned`; a consumer reads `lifecycle` to tell them from `live` material. When `annotate` raises `CurrencyUnavailable` for one page, the read returns no currency for that page's entries and reports `incomplete` with the reason. It reports `unavailable` only when no page's currency can be read. It never defaults to `history: false`.

**Order and paging.**

- Entries come in index order: subject key, then `(source_path, src_key)`. Order says nothing about currency, so a consumer reads `lifecycle` and `history`, never position.
- The read merges one index scan per key of the key set. Each scan reads at most `limit` rows past the cursor, so a page costs at most the key count times `limit` row reads.
- Egress is applied before paging. Rows the caller may not see are skipped within the request's read budget, as `inbound_name_mentions` does. A read that runs out of budget reports `incomplete`.
- A unit reached through several keys or origins is one entry. It lists all its origins.
- `after` is a cursor over (`source_path`, `src_key`).
- Ranking by currency, date or relevance is the consumer's job.

**Each entry carries:**

- its reference, in the form that `read_page(part="units")` returns and `observe_memory` accepts (D7);
- its parent;
- its categories;
- its origins and lines;
- `as_of`, `until` and `occurred_at`, read from the lexical store for the returned page only;
- the currency verdict above;
- its sources: its own citations when the unit is rich, otherwise its page's `sources`, labelled `grain: unit` or `grain: page`.

The units of the subject's own page are entries like any other.

**Egress.** The read applies the caller's egress before paging. A unit the caller may not see is absent, exactly as if it did not exist: there is no count and no gap. A successor the caller may not see is reported as `superseded` with no reference.

**Coverage.** The read reports the states that `inbound_name_mentions` already reports: `available`, `pending` with the count of notes not yet derived, `incomplete` with the reason, and `unavailable`. A partial read is never presented as the whole.

**Agents read it in two places.**

- `read_page(page, part="about")` returns the units that concern the page.
- The recall-accuracy programme decides how `find` and `recall_context` use it.

A read by a plain name, with no page, is an internal read for those consumers.

### D5. Which readers may count a subject as a link

- **Authored subjects.** `wikilink` and `relation:<kind>` subjects are authored links at unit grain. A reader may count them as links.
- **Name mentions.** A `name_mention` subject stays derived. "Readers label a derived mention and never count it as a link" still binds find ranking, graph hits and referent corroboration. `units_concerning` returns these rows labelled by origin.
- **Recall.** Whether recall may route a candidate through a labelled derived mention is a change to that reader rule. The recall-accuracy programme owns that change.

### D6. A unit's source

This change does not change how a capture commits. A compact unit that cites a Source still commits compact and lifts the citation to the page.

`units_concerning` states each unit's source at the grain it exists:

- a rich unit's own citations, the relations with the registry `sources` behaviour (`derived_from`, `cites`), labelled `grain: unit`;
- otherwise the page's `sources`, labelled `grain: page`.

A unit-grain citation for compact units changes the contract "Compact observations lift source citations to the page", so it is left for its own change.

### D7. References that writes accept

- **Old references.** Reading a unit by the reference of a superseded unit serves `superseded_by` and the successor's reference. "Units Show Their Supersession" requires this for page reads. The build adds it to the read by reference where it is missing.
- **Full references in writes: a dependency.** `observe_memory` will accept the reference form that reads return, so a held reference can be written to. The uploads-and-saves programme owns that fix, ships it in its own batch and names the PR. This change depends on it, and does not build it.
- **Each mode, honestly.**
  - In store mode, an edit or a move keeps a held reference through its alias.
  - In file mode, an anchored unit keeps its reference across edits. `add_observation` anchors every unit it writes.
  - In file mode, an anonymous hand-written unit changes its reference when its text changes ("semantic edits SHALL change anonymous references"). File mode does not support moves.

  The diagnostics part of the `read_page(part="about")` response states the vault's mode.

### D8. The Entity refusal names the operation that creates one

The refusal is triggered by a field that `create_note` refuses and that `connections.create_entity` declares. Both declarations compute that set, so a generic field such as `aliases` or `summary`, which both operations accept, never triggers it. The refusal names `connections.create_entity` and that operation's required fields. It reads them from the operation's own declaration (the create-entity entry in `operation_entries`), never from a list kept here. `create_note` gains no Entity path, because the skill teaches `connections.create_entity` for a new Entity. The uploads-and-saves programme owns that operation and its declaration.

### D9. A recall lead that is history says so

Search hits already carry `status` and `superseded_by` for a superseded page. This decision adds the same to `task_context` candidates. Each candidate carries its page `status`, and the `history` verdict that the lifecycle status ordering (`lifecycle_statuses`) gives for that page, the same ordering `working_set_currency.state` reads. A superseded candidate also carries its successor.

- The successor's title passes the egress guard. A withheld successor reads "superseded" with no name.
- The label comes from that ordering and the page's supersession links only. It carries no date, because `add-activation-temporal-currency` keeps a page's time internal. No text cue is read, so `_DEADLINE_CUE` reaches no new surface.
- This decision adds a label only. Ranking stays with the recall-accuracy programme and with `add-activation-temporal-currency`.

### D10. Capture records change correctly

The capture skill, in `_scaffold/_Schema`, teaches three outcomes:

- **A change in the world.** Close the old unit with `until`, and add the new unit.
- **A correction.** Supersede, and keep what was believed.
- **A plan.** Record it as planned, and retire nothing.

An uncertain case is saved as open. The skill text names no fixed reply line. D4 returns each unit's currency verdict from the working set's contract, so a closed unit reads as history.

### D11. Migration

- **Mechanism.** Store mode rebuilds graph rows on `OWNER_SCHEMA_VERSION`; it reads `epistemic_graph.SCHEMA_VERSION` only while migrating.
  - Version 15 belongs to `type-units-with-several-categories`.
  - This change takes owner version 16 and bumps `epistemic_graph.SCHEMA_VERSION` from 18 to 19 for file mode.
  - It merges after that change.
- **What does not rebuild.** Units are not re-embedded, and `PARSER_VERSION` stays.
- **During the rebuild.** `units_concerning` answers `pending` with the count of notes still to derive.
- **Measurement.** The rebuild is measured once, on a synthetic vault at the size of a large real vault. The timing goes to private evidence only.

### D12. Adopting `add-activation-temporal-currency`

Its task 1.5 runs as that change words it, through `latency-measurements.yml`. Then that change is archived.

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
4. Each entry's `lifecycle`, `history`, review date and `superseded_by` equal what the working set's sources give for the same unit, on every path. A unit on a planned page reads `lifecycle: pending` with `history: false`, never as `live`. A missing recall checkpoint on one page reads `incomplete`. In store mode, a successor saved by the store is named by its own reference, checked against the successor unit itself. The paths are a same-page supersede, `supersede_note` on the unrelated note, archiving it, abandoning it, a draft page and a planned page, a unit with `until: 2026-12` read on 2026-12-18 and on 2027-01-01, and a successor on another note.
5. A restricted caller sees no trace of a withheld unit, in entries, cursors or refusals.

**Other tests, one per realistic failure.**

- A second unit that names an Entity on the same page gets its row, and so does a unit on the Entity's own page.
- A cited relation is not a subject.
- A read across 33 keys uses the first 32, reports `incomplete`, and makes at most 32 bounded scans for a page of 50.
- The read answers `pending` during a rebuild.
- The `create_note` refusal names `connections.create_entity` and its declared fields for `entity_type`, and does not fire for `aliases`.
- A `task_context` candidate on an archived page carries `history: true` and no date.

**Real-model check.** The capture outcomes of D10 run with and without the new skill text. That is about 12 invented cases on one current Sonnet model, at one draw for each side, estimated under $0.60. The estimate goes in the ledger before the run, and the run is recorded in the eval-runs collection.

- **The cases:** a change of place, a correction of a date, a plan worded like a move, a rumour, and an unchanged fact.
- **The key:** a blind evaluator lane labels each case from its text and the three-outcome rule, before any run. A case it cannot label is undecided and not scored.

Retrieval quality is the recall-accuracy programme's evaluation.
