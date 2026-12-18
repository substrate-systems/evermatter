## Context

A unit is already an object in Evermatter:

- **Reference.** It has a reference: the parent's id plus an anchor, or a fingerprint for an anonymous unit.
- **Search.** It has its own search lane: keyword search over the unit's own text, and unit vectors.
- **Relations.** Rich units author typed relations, which can end at another unit (`resolve-relation-fragment-targets`).
- **Store mode.** It can move and be embedded with alias forwarding (`extend-anchored-unit-identity`).

What a unit does not have is a record of what it concerns that a reader can look up. Today:

- **A link in a unit's text.** `[[Thing]]` inside a compact unit gives one page-level `links_to` edge with no source unit (`epistemic_graph`, wikilink rows). `graph_unit_links` records a unit as the source only when the target names a unit (`_unit_link_rows` skips a fragment that is not unit-shaped).
- **Name mentions.** `_name_mention_rows` keeps the first matching unit per Entity per page (`first.setdefault(dst, ...)`), so a second unit that names the same Entity gets no row.
- **Reverse lookups.** No reverse lookup goes from a page to the units that concern it. `find_inbound_wikilinks` is page-grained. `inbound_name_mentions` inherits the first-per-page limit.
- **Compact source citations.** A source citation on a compact unit lifts to the page's `sources` and leaves the unit ("Compact observations lift source citations to the page").
- **Unit time.** No unit records when memory first held it.

**The mechanism, seen in an incident on 2026-12-18.** A note about one subject holds compact observations about another subject. Confirming an identity supersedes an observation: a rich successor links `[[Person]]` and `[[Company]]`, and the original keeps its anchor. When those Entity pages do not exist, no mention, graph edge or reverse lookup reaches the units.

The recall-accuracy programme owns retrieval over these signals, the recall timeout that reads as "nothing matches", and the regression evaluation, which asks plain questions through the MCP handler. This change owns what a unit records and the one read that looks it up.

## Goals and non-goals

Goals:

- A unit records each thing it concerns.
- One indexed read returns every unit that concerns a thing, whichever note holds the unit.
- A thing that has no page still collects the units that name it.
- A confirmed or corrected identity leaves a held reference a path to the current unit.
- A unit keeps its own source citation and reports when memory first held it.
- Recall leads carry currency, and the capture skill records change correctly.

Non-goals:

- **No new storage layer, unit record or unit UUID.** The 2026-11-24 ruling in `extend-anchored-unit-identity` stands. Confirming an identity does not change a unit's id. It creates a successor, and supersession already links an old reference to that successor. An independent unit UUID stays gated by `close-memory-loop` 3.17.
- **No ranking or recall-lane change.** These belong to the recall-accuracy programme, which reads `units_concerning`.
- **No change to the meaning of existing edges.** The page-level `links_to` edge and the one-per-page `mentions` edge keep their rows and their readers.
- **No Entity creation.** A subject without a page stays a name until a page exists.

## Decisions

### D1. A unit's subjects are recorded, not inferred

A unit's subjects come from three authored or already-derived sources:

| Origin | From | Modes |
|---|---|---|
| `wikilink` | each `[[Target]]` or `[[Target\|label]]` inside the unit's text, compact or rich | both |
| `relation:<kind>` | each typed relation from a rich unit whose target is a page, not a unit | both |
| `name_mention` | each Entity title or alias that the unit's text names, by the rules of "A page derives a connection to each Entity it names without a link" | both |

A `wikilink` subject is not a typed relation. "Compact observations SHALL NOT acquire inferred typed relations" still holds: the row records which unit holds the link, and nothing more.

An embed (`![[...]]`) is not a subject. A link whose target names a unit stays in `graph_unit_links` and is not a subject. A unit-to-unit link is a relation between units, not a thing the unit concerns.

### D2. One derived table, `graph_unit_subjects`

```
graph_unit_subjects(
  source_path TEXT NOT NULL,   -- the note that holds the unit
  src_key     TEXT NOT NULL,   -- the unit's key, as graph_unit_links.src_key
  ordinal     INTEGER NOT NULL,-- position among the unit's subjects
  origin      TEXT NOT NULL,   -- wikilink | name_mention | relation:<kind>
  subject_path TEXT,           -- the resolved page, or NULL
  subject_name TEXT NOT NULL,  -- the normalised target name, as written
  line        INTEGER NOT NULL,
  PRIMARY KEY (source_path, src_key, ordinal)
)
INDEX (subject_path), INDEX (subject_name)
```

- `epistemic_graph.create_row_schema` owns the table. It derives with the page's other graph rows ("The connection derives with its page's other graph rows").
- Every place that deletes a page's `graph_unit_links` rows also deletes its `graph_unit_subjects` rows. The store guard, governed views and the table registry list the table, as Batch A did for `graph_unit_categories`.
- `subject_name` is normalised the way an Entity title or alias is matched: NFC, then case folding, except a one-word name keeps its case, as the mention rule does.
- A name mention adds at most one row per unit and Entity.
- A page keeps at most 256 subject rows. The rows after the cap are dropped and counted in the page's graph metadata as `subjects_truncated`, never silently.

A new table, not wider `graph_unit_links` rows: every reader of `graph_unit_links` assumes its target is a unit. Those readers are the incoming-reference preflight, `REFERENCED_UNIT_CHANGED` and fragment resolution. Page-target rows in that table would change what each of them reads.

### D3. A subject is found through its page and its names

`units_concerning(subject)` takes a page reference or a plain name, and resolves it to a key set:

- **For a page:** the page's path, plus the normalised title and every alias. The read matches `subject_path` against the path, and `subject_name` against the names when `subject_path` is NULL.
- **For a name with no page:** the normalised name alone.

Because names resolve at read time, these changes need no row rewrite:

- **A rename or an added alias.** A unit that named the old spelling is found through the alias the Entity keeps. The existing re-derivation also refreshes `name_mention` rows, at most 20 pages per batch.
- **A page created later.** A row written while the page did not exist keeps `subject_path` NULL until its note re-derives. The name match finds it in the meantime.

An ambiguous name, which several pages carry as a title or alias, matches only rows that resolved to the page asked for. Rows with a NULL path are never attributed to one of several candidates. This follows "An ambiguous longest match SHALL yield no edge".

### D4. The read and what it returns

`units_concerning(subject, *, caller, limit=50, after=None)` returns:

- **Units, current first.**
  - A unit that another unit supersedes comes after the current units, labelled `superseded` with its successor's reference.
  - Within each group, the newest authored date comes first, then the note path and the unit's position.
- **Per unit.** Its reference, parent, categories (`unit_has` reads them), origin, line, and `known_since` (D8).
- **Egress.** Each unit passes the caller's egress rules. A withheld unit is dropped and counted in `withheld`. A withheld successor is reported as "superseded" without a reference.
- **Coverage.**
  - `coverage: complete` once the derivation of D2 reaches every page.
  - `coverage: partial`, with a count of the notes still pending, while the rebuild of D12 runs or a note is pending re-derivation.
  - A partial read is never presented as the whole.
- **Continuation.** `after` continues a page of results.

`units_concerning` is an internal read for `find`, `recall_context` and `read_page`. This change adds no public tool. The recall-accuracy programme decides how recall and search use it.

### D5. Which readers may count a subject as a link

- **Authored subjects.** `wikilink` and `relation:<kind>` subjects are authored links at unit grain. A reader may count them as links.
- **Name mentions.** A `name_mention` subject stays derived. "Readers label a derived mention and never count it as a link" still binds find ranking, graph hits and referent corroboration. `units_concerning` returns these rows labelled by origin.
- **Recall.** Whether recall may route a candidate through a labelled derived mention is a change to that reader rule. The recall-accuracy programme owns that change.

### D6. A confirmed or corrected identity

This change adds no identity status. The existing tools already produce this shape:

- An uncertain referent is written as uncertain in the unit's text, or as a claim with a verdict.
- Confirming it supersedes the unit. The successor links the thing it concerns. The original keeps its anchor and its belief history.

Two things must hold, and the build proves both:

1. **An old reference leads to its successor.** Reading a unit by the reference of a superseded unit serves `superseded_by` and the successor's reference. "Units Show Their Supersession" requires it on page reads. The build checks the read by reference and adds it where it is missing.
2. **A superseded unit stays visible.** `units_concerning` keeps it in its labelled place, after the current units. So a question about the thing finds the confirmed fact first and the earlier belief second.

A name correction adds the old spelling to the Entity's aliases. D3 then finds units by either spelling. A rewrite of the unit text is never required.

### D7. A compact unit keeps its own source citation

A compact unit that cites a Source keeps the citation on the unit. This covers a relation with the registry `sources` behaviour, and a `[[Source#passage-key]]` that names a declared passage. The citation is kept in two places:

- in `graph_unit_subjects`, with origin `relation:<kind>`;
- on the page's `sources`, as today ("Compact observations lift source citations to the page").

A passage key resolves against the Source's declared `passages` ("A capture may declare passages with caller keys"). An unknown key refuses at validation and at commit, with the same code. Other relations on a compact unit still refuse with `COMPACT_RELATIONS_REQUIRE_RICH_KIND`.

### D8. `known_since`: when memory first held a unit

Each unit reports `known_since`, an interval with its source. The writer never authors it:

| Source | Interval |
|---|---|
| `history` | the first stored revision whose units hold the unit's anchor (or, for an anonymous unit, its fingerprint) |
| `first_indexed` | from the page's `created` to the first time the index saw the unit, when history does not reach back |
| `page_created` | from the page's `created`, with no upper bound, when neither is known |

The index computes the value when it first derives the unit, and keeps it in the unit's catalogue row. A full rebuild recomputes it from history, and falls back to the page's `created` when history does not reach back. A rebuild never stamps its own time as a unit's first sighting. This value is phase 2's `known_at` input. The meaning of the unit row's `as_of` does not change.

### D9. `observed_at` on rich units

`observed_at` becomes a governed unit key with precision, on every rich kind. It states when the source observed what the unit records. It is distinct from:

- `occurred_at`: when the event happened, on `dated_event` kinds;
- `as_of` and `until`: when the fact held;
- `known_since`: when memory first held the unit.

A compact unit carries no metadata rows ("Governed Unit Metadata Is Rich-Form Only And Reserved"), so it takes no `observed_at`.

### D10. Recall leads carry currency

Every `task_context` candidate and every search hit carries `status`, the newest authored date and `history`.

- A superseded page is labelled superseded. Its successor's title passes the egress guard; a withheld successor reads "superseded" with no name.
- A history lead ranks after current material, within the packet budget.
- `_ISO_DATE` stays, because it checks a date's format. `_DEADLINE_CUE` stays as reported C6 debt.

### D11. Capture records change correctly

The capture skill, in `_scaffold/_Schema`, teaches three outcomes:

- **A change in the world.** Close the old unit with `until`, and add the new unit.
- **A correction.** Supersede, and keep what was believed.
- **A plan.** Record it as planned, and retire nothing.

An uncertain case is saved as open. The skill text names no fixed reply line. A real-model check runs it on hostile inputs: a plan worded like a move, a rumour, and a correction of a date.

### D12. Migration

- The table fills through one graph rebuild: `epistemic_graph.SCHEMA_VERSION` moves from 18 to 19. Unit vectors are not re-embedded, because no unit text or parser output changes. `PARSER_VERSION` stays.
- During the rebuild, `units_concerning` answers `coverage: partial` with a pending count.
- The build confirms that store mode rebuilds graph rows on this bump with the same partial semantics. Otherwise it uses the owner-version mechanism that Batch A used for `graph_unit_categories`, with partial semantics.
- `known_since` fills in the same pass.
- The rebuild is measured once, on a synthetic vault at the size of a large real vault. The timing goes to private evidence only.

### D13. Scale

- **Rows.** A unit adds one row per link, typed page relation and named Entity. The 256-row cap bounds a page, and the cap is reported.
- **Mention walk.** The per-unit walk reuses the existing name candidates per page (`name_mention_candidates`). It continues past the first match instead of stopping, so its cost grows with the units of a candidate page, not with the vault.
- **Reads.**
  - `units_concerning` runs one indexed read per key in the key set (path, title, aliases).
  - An Entity's alias count bounds the key set. A read above 32 keys uses the first 32 and reports `aliases_truncated`.
  - Results are paged at 50.
- **Latency.** The latency suite's synthetic vault gains notes whose units name a shared Entity, and a `units_concerning` case. Its p95 comes from `latency-measurements.yml` runs.

### D14. Time, phase 1, and its adoption

- **Adopt `add-activation-temporal-currency`.** Its task 1.5 runs as that change words it. It runs through `latency-measurements.yml`. Then that change is archived.
- **A Source's publication time.** The capture step gains this, with its precision, only when the real review case fails. That case is a source published long before it was captured, and the build reproduces it read-only first.
- **Acceptance.** A recall of a fact whose earlier value was superseded answers with the current value first, and labels the earlier one as history. This runs on invented data before release, and on a real case after release.

## Risks and trade-offs

- **More rows than strictly needed.** Wikilinks and mentions overlap when a unit both links and names the same Entity. Both rows stay, because they have different origins and different reader rules.
- **Ambiguous names.** Rows that keep a NULL path and an ambiguous name are reachable only by that plain name. The read reports them as unresolved, never as a match to one page.
- **`known_since` is honest but often coarse on old vaults.** Where history does not reach back, the interval is wide. It is never narrowed by a guess.
- **Ownership split.** Retrieval may lag the index. Until the recall-accuracy programme reads `units_concerning`, the index changes no answer. Its regression evaluation marks the cases that need the index as known gaps until both ship.

## Proof plan

- **Workflow altered.** A thing's units are looked up from any note.
- **Highest-level check.** A handler-level test on a temporary vault. One note about an unrelated subject holds a compact unit that links a person and names a company. The note has no Entity page for the company until mid-test. `units_concerning` then returns that unit:
  - for the person's page;
  - for the company's name before its page exists;
  - for the company's page after it is created;
  - for an alias added later;
  - after a supersede, with the successor first and the original labelled.
- **Other tests, one per realistic failure.**
  - The second unit that names an Entity gets its row.
  - The 256-row cap is reported.
  - A withheld unit is dropped and counted.
  - A partial rebuild answers `partial`.
  - A compact source citation keeps its unit row and its page lift.
  - An unknown passage key refuses at both validation and commit.
  - `known_since` never takes a rebuild's own time.
- **Real-model check.** The capture outcomes of D11 and the acceptance of D14 run on one current Sonnet model, with about 12 invented cases at one draw. The estimate is under $0.50, stated in the ledger before the run. Retrieval quality is the recall-accuracy programme's evaluation.
