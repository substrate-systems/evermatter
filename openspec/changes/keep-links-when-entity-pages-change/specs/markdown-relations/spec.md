## REMOVED Requirements

### Requirement: Bare connections state no relation

**Reason**: Refusing the whole creation lost the entity along with the edge.
**Migration**: Replaced by "Entity creation leaves out a refused edge", which keeps the entity and hands the agent the call that adds the relation.

## ADDED Requirements

### Requirement: Entity creation leaves out a refused edge

Entity creation SHALL create the entity and SHALL leave out every edge that the relation barrier refuses for a writer without review: a bare `connections` entry that resolves to another entity page, a generic relation and a weak relation.
It SHALL write every other bare `connections` entry as a prose link on the entity page, so it records a mention and no relation.
Each entry SHALL name exactly one link target.

#### Scenario: A bare connection between two people is left out
- **WHEN** a person entity is created with `connections` naming another person entity
- **THEN** the entity exists without a link to that person

#### Scenario: A weak relation is left out the same way
- **WHEN** a person entity is created with a `knows` relation to another person entity
- **THEN** the entity exists without that edge, and `next_action` offers the specific relations that fit the pair

#### Scenario: A bare connection to a note still commits
- **WHEN** a person entity is created with `connections` naming a compiled note
- **THEN** the entity is created with a prose link to that note and no `## Relations` bullet for it

#### Scenario: An entry that packs two links is refused
- **WHEN** one `connections` entry holds two wikilinks
- **THEN** the creation is refused with an invalid-link error and no entity page is written

### Requirement: A left-out edge comes with the call that adds it

When entity creation leaves out an edge, its `user_summary` SHALL say that the entity was saved without its link to each left-out target.
Its `next_action` SHALL be the exact `edit_note` call that adds a relation to the new page, with the ranked relation options and the owner-page rule that the barrier's refusal carries.
A preview and a curation plan's entity-creation step SHALL show the same left-out edges.

#### Scenario: The agent hears what was left out
- **WHEN** a person entity is created with `connections` naming another person entity
- **THEN** `user_summary` says it was saved without that link, and `next_action` is an `edit_note` call on the new page with the relations that fit two people

#### Scenario: A preview shows the left-out edge
- **WHEN** the same creation runs as a preview
- **THEN** nothing is written, and the preview names the edge that the commit would leave out

### Requirement: Entity creation refuses a relation it cannot write exactly

Entity creation SHALL refuse, before any write, a typed relation that is malformed, that carries any field other than `kind` and `target`, or that would not parse back as exactly one canonical bullet with the same kind.
A `relations` value that is present but not a list SHALL be refused, and an empty list SHALL be treated as unset.
Before any write, entity creation SHALL parse its rendered page once and SHALL refuse when summary or `why_in_kb` text hides a relation bullet that the call rendered.

#### Scenario: A summary that hides a relation is refused
- **WHEN** an entity's summary leaves a code fence open above the rendered relations
- **THEN** the creation is refused before any write

## MODIFIED Requirements

### Requirement: Entity creation can author typed relations
Entity creation SHALL accept optional typed relations as `{kind, target}` pairs and SHALL write each pair as one canonical `- kind [[target]]` bullet under the entity's `## Relations` section. Bare `connections` SHALL follow the requirement that entity creation leaves out a refused edge and SHALL keep their input forms. Typed targets SHALL resolve through the same writer resolver and visibility rules as `connections`. Identical pairs SHALL collapse, and different kinds for one target SHALL remain distinct edges. Registration and scope of the kind SHALL be decided by the existing creation preflight and its relation findings, with no stricter label policy. Typed relations supplied to any other connection operation SHALL be refused rather than ignored. Malformed typed relations SHALL follow the requirement that entity creation refuses a relation it cannot write exactly. A curation plan's entity-creation step SHALL accept typed relations and SHALL apply them through the same entity writer.

#### Scenario: Two predicates for one target survive creation
- **WHEN** an entity is created with typed relations `supports` and `part_of` to the same note, a repeated `supports` pair, and that note in `connections`
- **THEN** the page lists `supports` and `part_of` bullets to that note once each, and a prose link to it
- **AND** the graph indexes each bullet as its own typed edge

#### Scenario: A value that would add a line is refused
- **WHEN** a typed relation's kind contains a line break or a second wikilink
- **THEN** the creation is refused with an invalid-relation error naming the pair's position
- **AND** no entity page is written

#### Scenario: An unregistered kind keeps the existing finding
- **WHEN** a typed relation names a kind that the selected registry does not define
- **THEN** the entity is created with that bullet
- **AND** the write reports the creation preflight's unregistered-relation finding

#### Scenario: Bare connections stay generic
- **WHEN** an entity is created with `connections` only, to compiled notes
- **THEN** each connection is written as a prose link, which records a mention and nothing more
- **AND** none is written as the generic relation or the plain link

#### Scenario: The generic relation is refused as a typed relation
- **WHEN** an entity is created with a typed relation whose kind is the generic relation
- **THEN** the creation is refused with `GENERIC_RELATION_REFUSED` and no entity page is written

#### Scenario: Summary text cannot hide authored edges
- **WHEN** an entity is created with a typed relation and a summary that opens a code fence without closing it
- **THEN** the creation is refused with an invalid-link error that names the summary
- **AND** no entity page is written

#### Scenario: A non-list relations value is refused
- **WHEN** entity creation receives `relations` as an object
- **THEN** the creation is refused with an invalid-link error
- **AND** a read operation that receives an empty `relations` list proceeds

#### Scenario: A curation plan authors typed relations
- **WHEN** an approved curation plan's entity-creation step carries a typed relation
- **THEN** the applied entity page lists that relation as a canonical bullet
