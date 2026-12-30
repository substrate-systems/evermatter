# markdown-relations Specification

## Purpose
Recognize a canonical note-level `## Relations` section of typed `- relation_type [[Target]]` bullets alongside block-level semantic relations, sharing one governed relation vocabulary. Valid relations are indexed as typed graph edges without redundant generic edges, and compiled-note writes report relation quality counts.

## Requirements

### Requirement: Canonical note-level Markdown relations
The system SHALL recognize a canonical `## Relations` section whose list items have the form `- relation_type [[Target]]`, where `relation_type` is lower `snake_case`, the target is one wikilink, and each item represents a directional note-to-note edge. The Markdown SHALL remain valid and useful in Obsidian without Exomem.

#### Scenario: Canonical relation parses
- **WHEN** a note contains `- depends_on [[Architecture Decision]]` under `## Relations`
- **THEN** the parser returns one `depends_on` relation to that target with its source line
- **AND** Obsidian can still render the wikilink normally

#### Scenario: Free-form connection remains generic
- **WHEN** a note contains an inline wikilink or prose such as `This follows [[Earlier Work]]`
- **THEN** it remains a generic `links_to` connection rather than fabricating a typed relation

### Requirement: Governed relation vocabulary and validation
Note-level and semantic-block relations SHALL share one canonical relation vocabulary. Relation labels outside that vocabulary or malformed relation bullets SHALL produce deterministic validation feedback and SHALL NOT become typed graph edges. The vocabulary SHALL include Exomem's existing epistemic relations plus `relates_to`.

#### Scenario: Unknown relation does not fragment the graph
- **WHEN** a canonical Relations section contains `- dependson [[Target]]`
- **THEN** validation reports an unsupported relation with the line number
- **AND** no `dependson` typed edge is indexed

### Requirement: Typed graph indexing without redundant generic edges
The derived epistemic graph SHALL index each valid note-level relation with its declared type, source path, and line anchor. For a canonical relation bullet, it SHALL NOT also emit a redundant `links_to` edge for the same source and target; unrelated inline wikilinks SHALL continue to emit `links_to`.

#### Scenario: Typed relation wins over generic relation
- **WHEN** a page contains one canonical `refines` relation and one ordinary inline wikilink
- **THEN** graph context contains the `refines` edge for the canonical bullet and a `links_to` edge for the inline link
- **AND** it does not contain a second `links_to` edge for the canonical bullet

### Requirement: Block-level epistemic precision remains available
The existing semantic-block metadata syntax (`- relations: kind: [[Target]]`) SHALL continue to attach relations to claim/finding/evidence block nodes and SHALL use the same relation vocabulary as note-level relations.

#### Scenario: Note and block relations coexist
- **WHEN** a note has a note-level `depends_on` relation and a Finding block with `evidenced_by` metadata
- **THEN** the graph contains the note-to-note edge and the block-to-target edge with their distinct source anchors

### Requirement: Authoring feedback exposes relation quality
Compiled-note writes SHALL report counts for typed note relations, typed block relations, generic wikilinks, malformed relations, and unresolved targets. The portable agent contract SHALL direct agents to search and propose relations before writing, accept only meaningful edges, and use canonical `## Relations` syntax for note-level connections.

#### Scenario: Linkless write receives actionable feedback
- **WHEN** an agent writes an active compiled note with no source links, typed relations, or generic wikilinks
- **THEN** write feedback identifies relation debt and recommends `connect_memory` relation/link suggestions
- **AND** the write still succeeds because relation debt is reviewable, not a hard schema failure

### Requirement: A Unit's Relation Edges Take The Unit's Dates
An edge that a rich unit's `relations:` row authors SHALL carry the unit's `as_of` and `until` dates and their precision. Recall SHALL treat an edge past its `until` date as history: a read of the page SHALL still show it, and it SHALL NOT count as a current relation. The `find` relation filter SHALL return such an edge marked as history.

#### Scenario: An ended relationship stays readable
- **WHEN** a unit with `until: 2021-03-31` carries `spouse_of` to another page and the date has passed
- **THEN** a read of the page shows the relation as history
- **AND** the relation is not reported as current

### Requirement: History Follows The End's Precision
Every reader that decides whether a unit or edge has ended SHALL apply one rule: with `day` precision it is history from the day after `until`; with `month` or `year` from the first day of that month or year; with `on_or_before` from the day before `until`, because the end has come and the day a person names can be one ahead of the reader's.

#### Scenario: Ended this year
- **WHEN** a unit recorded today has `until` on the last day of this year and `until_precision: year`
- **THEN** it is history today

#### Scenario: Former, recorded today
- **WHEN** a unit has `until` equal to today and `until_precision: on_or_before`
- **THEN** it is history today

#### Scenario: Former, recorded where the next day has begun
- **WHEN** a unit has `until` one day after the reader's day and `until_precision: on_or_before`
- **THEN** it is history on the reader's day

### Requirement: Unit Dates State Their Precision
`as_of` and `until` SHALL stay ISO calendar dates. A unit MAY add `as_of_precision` and `until_precision` with a value from the core date-precision pack: `day` (the default), `month`, `year`, or, for `until` only, `on_or_before`; a vault overlay SHALL NOT add values. Every result that shows a unit's dates SHALL carry each date's precision.

#### Scenario: A find result carries the precision
- **WHEN** `find` returns a unit with `as_of: 2019-01-01` and `as_of_precision: year`
- **THEN** the result carries the precision `year` beside the date

#### Scenario: A year-precision start
- **WHEN** a unit records `as_of: 2019-01-01` and `as_of_precision: year`
- **THEN** a read shows the start as 2019

#### Scenario: An end known only by an upper bound
- **WHEN** a unit records `until: 2026-11-27` and `until_precision: on_or_before`
- **THEN** a read shows the relation as ended by 27 November 2026 and treats it as history

### Requirement: Entity creation writes typed relations

Entity creation SHALL write each `{kind, target}` pair as one `- kind [[target]]` bullet under `## Relations`.
Typed targets SHALL resolve as `connections` do, and bare `connections` SHALL keep their input forms. Identical pairs SHALL collapse.
The creation preflight SHALL decide a kind's registration and scope, with no stricter label policy. Other connection operations SHALL refuse typed relations.
A curation plan's entity-creation step SHALL use the same writer.

#### Scenario: Two predicates for one target survive creation
- **WHEN** an entity is created with typed relations `supports` and `part_of` to the same note, a repeated `supports` pair, and that note in `connections`
- **THEN** the page lists `supports` and `part_of` bullets to that note once each, and a prose link to it
- **AND** the graph indexes each bullet as its own typed edge

#### Scenario: An unregistered kind keeps the existing finding
- **WHEN** a typed relation names a kind that the selected registry does not define
- **THEN** the entity is created with that bullet
- **AND** the write reports the creation preflight's unregistered-relation finding

#### Scenario: Bare connections stay generic
- **WHEN** an entity is created with `connections` only, to compiled notes
- **THEN** each connection is written as a prose link, which records a mention and nothing more
- **AND** none is written as the generic relation or the plain link

#### Scenario: A curation plan authors typed relations
- **WHEN** an approved curation plan's entity-creation step carries a typed relation
- **THEN** the applied entity page lists that relation as a canonical bullet

### Requirement: Entity creation refuses a relation it cannot write exactly

Before any write, entity creation SHALL refuse a typed relation that is malformed, carries a field other than `kind` and `target`, or would not parse back as one bullet with the same kind.
A `relations` value that is not a list SHALL be refused, and an empty list SHALL read as unset.
Entity creation SHALL parse its rendered page once and SHALL refuse when summary or `why_in_kb` text hides a rendered relation bullet.

#### Scenario: A value that would add a line is refused
- **WHEN** a typed relation's kind contains a line break or a second wikilink
- **THEN** the creation is refused with an invalid-relation error naming the pair's position
- **AND** no entity page is written

#### Scenario: Summary text cannot hide authored edges
- **WHEN** an entity is created with a typed relation and a summary that opens a code fence without closing it
- **THEN** the creation is refused with an invalid-link error that names the summary
- **AND** no entity page is written

#### Scenario: A non-list relations value is refused
- **WHEN** entity creation receives `relations` as an object
- **THEN** the creation is refused with an invalid-link error
- **AND** a read operation that receives an empty `relations` list proceeds

### Requirement: Entity creation leaves out a refused edge

Entity creation SHALL create the entity and SHALL leave out every edge that the relation barrier refuses for a writer without review: a bare `connections` entry that resolves to another entity page, a generic relation and a weak relation.
It SHALL write every other bare `connections` entry as a prose link on the entity page, so it records a mention and no relation.
Each entry SHALL name exactly one link target.

#### Scenario: A bare connection between two people is left out
- **WHEN** a person entity is created with `connections` naming another person entity
- **THEN** the entity exists without a link to that person

#### Scenario: A generic relation is left out
- **WHEN** an entity is created with a typed relation whose kind is the generic relation
- **THEN** the entity exists without that edge

#### Scenario: A weak relation is left out the same way
- **WHEN** a person entity is created with a `knows` relation to another person entity
- **THEN** the entity exists without that edge

#### Scenario: A bare connection to a note still commits
- **WHEN** a person entity is created with `connections` naming a compiled note
- **THEN** the entity is created with a prose link to that note and no `## Relations` bullet for it

#### Scenario: An entry that packs two links is refused
- **WHEN** one `connections` entry holds two wikilinks
- **THEN** the creation is refused with an invalid-link error and no entity page is written

### Requirement: A left-out edge comes with the call that adds it

When entity creation leaves out an edge, its `user_summary` SHALL say that the entity was saved without its link to each left-out target.
Its `next_action` SHALL name the call that adds a relation to the new page, with the ranked options and the owner-page rule. For a weak relation it SHALL name the preview-then-review route.
A preview and a curation plan's entity-creation step SHALL show the same left-out edges.

#### Scenario: The agent hears what was left out
- **WHEN** a person entity is created with `connections` naming another person entity
- **THEN** `user_summary` says it was saved without that link, and `next_action` is an `edit_note` call on the new page with the relations that fit two people

#### Scenario: A weak choice needs its review
- **WHEN** the left-out edge's options include a weak relation
- **THEN** `next_action` says that adding the weak relation takes a preview and its review token

#### Scenario: A preview shows the left-out edge
- **WHEN** the same creation runs as a preview
- **THEN** nothing is written, and the preview names the edge that the commit would leave out
