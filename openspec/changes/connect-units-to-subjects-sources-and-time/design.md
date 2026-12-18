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
- **Compact source citations.** A compact unit cannot keep a source citation. The writer drops a compact unit's relations (`normalized_relations = ()` in `observe_memory`) and lifts a Source to the page's `sources`.
- **Two write refusals hide the fix.**
  - `observe_memory` takes a unit by its short id in `unit`, and by its full reference in `unit_ref`. A full reference passed in `unit` is refused with "names no unit of this note", even when the unit is in the body (`_bind_unit_id`).
  - The shipped skill tells an agent to create an Entity with the field `entity_type`. `create_note` refuses that field with "has no field entity_type".

**The mechanism, seen in an incident on 2026-12-18.** A note about one subject holds compact observations about another subject. Confirming an identity supersedes an observation: a rich successor links `[[Person]]` and `[[Company]]`, and the original keeps its anchor. The Entity pages were refused, and a later write to the original was refused as above. So no mention, graph edge or reverse lookup reached the units.

The recall-accuracy programme owns retrieval over these signals, the recall timeout that reads as "nothing matches", and the regression evaluation, which asks plain questions through the MCP handler. This change owns what a unit records, the read that looks it up, and the two write refusals above.

## Goals and non-goals

Goals:

- **Subjects.** A unit records each thing it concerns. One read returns every unit that concerns a thing, whichever note holds it, with each unit's currency, dates and source.
- **Unknown pages.** A thing that has no page still collects the units that link it.
- **References.** A held unit reference, or a reference to a superseded unit, leads to the current unit. The write tools accept the reference that reads return.
- **Sources.** A unit can keep its own source citation.
- **Time.** Recall leads carry their currency, and the capture skill records change correctly.

Non-goals:

- **No unit record, unit UUID or storage move.** The 2026-11-24 ruling in `extend-anchored-unit-identity` stands. This reverses a statement in the gap assessment of 2026-12-18, which said the operator's direction reopens that ruling. The evidence since then:
  - In the incident, no unit's id changed. Confirmation created successors, and supersession leads an old reference to its successor.
  - The failed write was refused by a tool defect (D7), not by an id change.

  An independent unit UUID stays gated by `close-memory-loop` 3.17.
- **No ranking or recall-lane change.** The recall-accuracy programme owns ranking. `add-activation-temporal-currency` already orders history last within a role.
- **No new unit times.** `known_since` and `observed_at` belong to the phase-2 change on time, which designs `known_at` from stored page versions.
- **No publication time for Sources.** If the read-only review case fails, it gets its own change.

## Decisions

### D1. A unit's subjects

A unit's subjects come from its own text and its own relations:

| Origin | From |
|---|---|
| `wikilink` | each `[[Target]]` or `[[Target\|label]]` in the unit's text whose target is a page, or a name with no page |
| `relation:<kind>` | each typed relation from a rich unit whose target is a page |
| `name_mention` | each Entity title or alias that the unit's text names, matched as "A page derives a connection to each Entity it names without a link" matches. The page-level exclusions of that rule do not apply here: each unit gets its own row, even when the page already links the Entity or is that Entity's own page. |

- **Neither kind of link is a subject.** An embed (`![[...]]`) is not a subject. A link whose target names a unit stays in `graph_unit_links`, because a link between units is not a thing the unit concerns.
- **No inferred semantics.** A `wikilink` subject is not a typed relation. "Compact observations SHALL NOT acquire inferred typed relations" still holds: the row records which unit holds the link, and nothing more.
- **Existing edges keep their meaning.** The page-level `links_to` edge and the one-per-page `mentions` edge keep their rows and their readers.

### D2. One derived table that carries currency

```
graph_unit_subjects(
  source_path  TEXT NOT NULL,    -- the note that holds the unit
  src_key      TEXT NOT NULL,    -- the unit's key, as graph_unit_links.src_key
  ordinal      INTEGER NOT NULL, -- position among the unit's subjects
  origin       TEXT NOT NULL,    -- wikilink | name_mention | relation:<kind>
  subject_path TEXT,             -- the resolved page, or NULL
  subject_key  TEXT NOT NULL,    -- the name, keyed as its origin resolves it (below)
  line         INTEGER NOT NULL,
  superseded   INTEGER NOT NULL, -- 1 when a unit on the same page supersedes this unit
  as_of TEXT, until TEXT, occurred_at TEXT, -- the unit's own authored dates
  PRIMARY KEY (source_path, src_key, ordinal)
)
INDEX (subject_path, superseded, until), INDEX (subject_key, superseded, until)
```

- **Ownership.** `epistemic_graph.create_row_schema` owns the table. It derives with the page's other graph rows ("The connection derives with its page's other graph rows").
- **Deletion and registration.** Every place that deletes a page's `graph_unit_links` rows also deletes its `graph_unit_subjects` rows. The store guard, governed views and the table registry list the table. `type-units-with-several-categories` did the same for `graph_unit_categories`.
- **Keys.** A `wikilink` row is keyed by the link resolver's own identity key, the one `vault.py` uses to resolve a title. A `name_mention` row is keyed as the mention rule matches: NFC, with a one-word name keeping its case. A `relation:<kind>` row is keyed by its resolved page.
- **Currency at derivation time.** A supersede writes its successor on the same page, so the derivation knows `superseded` and the unit's dates. The read sorts on indexed columns.
- **Volume.** One row per distinct link, typed page relation and named Entity in a unit. A unit's text bounds the count, as it bounds the page's existing link edges. No cap drops rows.

**Why a table and not a read-time filter.** The read-time filter would take the pages that link or mention a thing (`links_to` edges with `raw_target`, `inbound_name_mentions`), then filter their units from the lexical store by text. It needs no schema change. But its cost grows with every note that names the thing, multiplied by that note's units, on every call. It also reads two stores in file mode, and it cannot page without loading all of them. The table answers one indexed page of results whose cost grows with the page size.

**Why not widen `graph_unit_links`.** Every reader of it assumes the target is a unit: the incoming-reference preflight, `REFERENCED_UNIT_CHANGED` and fragment resolution.

**Why not reuse `graph_edges` for relations.** Its unit-sourced rows carry no unit currency, and they name an anonymous unit by no key.

### D3. A subject is found through its page and its names

`units_concerning(subject)` takes a page reference or a plain name, and resolves it to a key set:

- **For a page:** the page's path, plus its title and every alias, keyed by both the resolver key and the mention key. The read matches `subject_path` against the path, and `subject_key` against the names.
- **For a name with no page:** the name alone, keyed both ways.

Names resolve at read time, so these changes need no row rewrite:

- **A rename or an added alias.** A unit that named the old spelling is found through the alias the Entity keeps. The existing re-derivation also refreshes `name_mention` rows.
- **A page created later.** A `wikilink` row written while the page did not exist matches the new page by its title.

A plain-text name before its page exists yields no row. A mention needs an Entity title or alias to match.

**Ambiguous names.** When several pages carry a name, it matches only rows that resolved to the page asked for. A row with a NULL path is never attributed to one of several candidates. This follows "An ambiguous longest match SHALL yield no edge".

**Bounds.** An Entity's alias count bounds the key set. A read above 32 keys uses the first 32 and reports `incomplete`, naming the reason.

### D4. The read and what it returns

`units_concerning(subject, *, caller, limit=50, after=None)` reads the indexed rows in this order:

1. current units;
2. units closed by `until` before today;
3. superseded units.

Within each group, the newest authored date comes first, then path and position. A supersession that crosses pages is checked once for each unit on the returned page, so at most `limit` indexed probes. A unit found superseded that way moves to group 3 on later pages.

Each returned unit carries:

- its reference, in the form that `read_page(part="units")` returns and `observe_memory` accepts (D7);
- its parent;
- its categories;
- its origin and line;
- `as_of`, `until` and `occurred_at`;
- `superseded_by` with the successor's reference;
- its source citations (D6).

**Egress.** The read applies the caller's egress before ordering and paging. A unit the caller may not see is absent, exactly as if it did not exist: no count, no gap in the order. A successor the caller may not see is reported as `superseded`, with no reference.

**Coverage.** The read uses the graph's existing states, never a second set:

- `ready`;
- `pending`, with the count of notes not yet derived;
- `incomplete`, with the reason;
- `unavailable` when the graph cannot be read.

A partial read is never presented as the whole.

**Agents read it in two places.**

- `read_page(page, part="about")` returns the units that concern the page, from every other note.
- The recall-accuracy programme decides how `find` and `recall_context` use it.

The page's own units stay in `part="units"`. The response names the page, so a caller reads both.

### D5. Which readers may count a subject as a link

- **Authored subjects.** `wikilink` and `relation:<kind>` subjects are authored links at unit grain. A reader may count them as links.
- **Name mentions.** A `name_mention` subject stays derived. "Readers label a derived mention and never count it as a link" still binds find ranking, graph hits and referent corroboration. `units_concerning` returns these rows labelled by origin.
- **Recall.** Whether recall may route a candidate through a labelled derived mention is a change to that reader rule. The recall-accuracy programme owns that change.

### D6. A unit keeps its own source citation

A write that gives a compact unit a citation follows the rule for a dated compact unit ("A Dated Observation With No Kind Keeps Its Dates On A Default Kind"). Citations here are relations with the registry `sources` behaviour, such as `evidenced_by`. The write:

1. promotes the unit to the `dated_default` kind;
2. keeps its anchor;
3. authors the citation as the unit's own relation in its text;
4. lifts the Source to the page's `sources`, as today.

The parser already reads relations on rich units, so `PARSER_VERSION` stays. No compact unit acquires a typed relation.

**Passage targets.** A target of the form `[[Source#key]]` names a declared passage ("A capture may declare passages with caller keys"). The writer checks the key against the Source's `passages`. An unknown key refuses with the same code at validation and at commit. Fragment resolution records the passage as a page-level target with its fragment, because a passage is not a unit. A passage key that has a unit's shape is therefore not read as a unit link.

A source citation is not a subject. `units_concerning` returns it as a field of the unit.

### D7. References that writes accept

- **Old references.** Reading a unit by the reference of a superseded unit serves `superseded_by` and the successor's reference. "Units Show Their Supersession" requires this for page reads. The build adds it to the read by reference where it is missing.
- **Full references in writes.** `observe_memory` resolves a full unit reference passed in `unit` exactly as it resolves `unit_ref`. If the reference names a unit of another note, the refusal names that note. "Names no unit of this note" is used only when the note has no such unit.
- **Each mode, honestly.**
  - In store mode, an edit or a move keeps a held reference through its alias.
  - In file mode, an anchored unit keeps its reference across edits. `add_observation` anchors every unit it writes.
  - In file mode, an anonymous hand-written unit changes its reference when its text changes ("semantic edits SHALL change anonymous references"). File mode does not support moves.

  The `read_page(part="about")` response says which mode the vault runs. A caller then knows whether a held reference survives a move.

### D8. Creating an Entity as the skill teaches

`create_note` accepts the fields that the shipped skill documents for an Entity, `entity_type` included. Its refusal of an unknown field names the call that sets that field, when another call does. Validation and commit refuse the same inputs. This is a contract defect fix inside this change, because the plain-text mention path needs Entity pages.

### D9. Recall leads carry currency

Every `task_context` candidate and every search hit carries:

- `status`;
- the newest authored date, from authored date fields only (`updated`, a unit's `as_of` and `until`);
- `history`.

**Labels, not ranking.** This decision adds labels only: ranking stays with the recall-accuracy programme and with `add-activation-temporal-currency`.

- A superseded page is labelled superseded. Its successor's title passes the egress guard; a withheld successor reads "superseded" with no name.
- The label never comes from a text cue. `_DEADLINE_CUE` stays reported C6 debt, and this change extends it to no new surface.

### D10. Capture records change correctly

The capture skill, in `_scaffold/_Schema`, teaches three outcomes:

- **A change in the world.** Close the old unit with `until`, and add the new unit.
- **A correction.** Supersede, and keep what was believed.
- **A plan.** Record it as planned, and retire nothing.

An uncertain case is saved as open. The skill text names no fixed reply line. Both D4 and the D9 labels serve a closed unit as not current.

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

- **Overlapping rows.** Wikilinks and mentions overlap when a unit both links and names the same Entity. Both rows stay, because their origins differ and so do their reader rules.
- **Ambiguous names.** A row that keeps a NULL path for an ambiguous name is reachable only by that plain name. The read reports it as unresolved, never as a match to one page.
- **The index changes no answer until retrieval reads it.** The regression evaluation of the recall-accuracy programme marks the cases that need the index as known gaps until both ship. `read_page(part="about")` gives agents the read at once.

## Proof plan

**Workflow altered.** A thing's units are looked up from any note, through `read_page(part="about")`.

**Highest-level check.** A handler-level test on a temporary vault, through the MCP handler. One note about an unrelated subject holds two units:

- a compact unit that links `[[Person]]` and `[[Company]]` while neither page exists;
- a compact unit that names the person in plain text.

Then:

1. `read_page(Company page, part="about")` returns the first unit once the Company page is created.
2. `read_page(Person page, part="about")` returns both units after the Person page is created.
3. Adding an alias finds a unit written with the alias.
4. A supersede returns the successor first, with the original labelled and linked.
5. A unit closed with `until` comes after the current ones.
6. A restricted caller sees no trace of a withheld unit.

**Other tests, one per realistic failure.**

- A second unit that names an Entity on the same page gets its row.
- A unit on the Entity's own page gets its row.
- The read answers `pending` during a rebuild.
- A cited compact unit keeps its citation after a full rebuild.
- An unknown passage key refuses at both validation and commit.
- `observe_memory` accepts a full reference in `unit`.
- `create_note` accepts `entity_type` for an Entity.

**Real-model check.** The capture outcomes of D10 run with and without the new skill text. That is about 12 invented cases on one current Sonnet model, at one draw for each side, estimated under $0.60. The estimate goes in the ledger before the run, and the run is recorded in the eval-runs collection.

- **The cases:** a change of place, a correction of a date, a plan worded like a move, a rumour, and an unchanged fact.
- **The key:** a blind evaluator lane labels each case from its text and the three-outcome rule, before any run. A case it cannot label is undecided and not scored.

Retrieval quality is the recall-accuracy programme's evaluation.
