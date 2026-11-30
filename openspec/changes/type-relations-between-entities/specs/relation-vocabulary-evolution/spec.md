## ADDED Requirements

### Requirement: A write that adds a plain link between two entities is refused

A governed live write SHALL refuse before commit with `UNTYPED_ENTITY_RELATION_REFUSED` when it adds a plain link that the plain-link predicate does not allow.
Such a link SHALL be an added relation with the `plain_link` behaviour, written as a `## Relations` bullet or a semantic relation.
The barrier SHALL keep the generic-relation refusal's scope and exemptions.
It SHALL read only declared data: behaviours, the fact's origin, roles, entity-type attributes and endpoints.

#### Scenario: A plain link between two people is refused
- **WHEN** a create or an edit adds `- links_to [[Other Person]]` under `## Relations` of a person entity, and the target is a person entity
- **THEN** the write is refused with `UNTYPED_ENTITY_RELATION_REFUSED` and the page is unchanged

#### Scenario: A plain link between two entities with no declared relation commits
- **WHEN** a write adds a plain link between two concept entities, and no relation's own endpoints name concepts on both sides
- **THEN** the barrier does not refuse the write

#### Scenario: A body wikilink between two entities commits
- **WHEN** an edit adds `[[Other Person]]` in the prose of a person entity
- **THEN** the barrier does not refuse the write

#### Scenario: A plain link from a note to an entity commits
- **WHEN** a write adds `- links_to [[Some Person]]` under `## Relations` of a compiled note
- **THEN** the barrier does not refuse the write

#### Scenario: An edit that leaves a legacy plain link between entities alone commits
- **WHEN** an entity page already holds a plain link to another entity and an edit adds no new one
- **THEN** the edit commits and the legacy edge is unchanged

#### Scenario: A draft and a bulk import stay writable
- **WHEN** a draft page, or an `adoption_compile` write, adds a plain link between two people
- **THEN** the barrier does not refuse the write

### Requirement: Only the person type requires a named relation

The pack-only entity-type attribute `requires_named_relation` SHALL be declared by the core person type only.
A vault type SHALL take it from its parent type, and no registry delta SHALL set it.

#### Scenario: A plain link between a person and an organization commits
- **WHEN** a write adds a plain link from a person entity to an organization entity
- **THEN** the barrier does not refuse the write, because the organization type does not declare `requires_named_relation`

#### Scenario: A vault subtype of person inherits the attribute
- **WHEN** a vault declares an entity type whose parent is person, and a write adds a plain link between two of its pages
- **THEN** the write is refused with `UNTYPED_ENTITY_RELATION_REFUSED`

### Requirement: The plain link is offered only where it stays writable

One predicate SHALL decide whether the plain link answers an edge.
It SHALL refuse it only for two entities whose types declare `requires_named_relation` and that an admissible relation's own endpoints name.
A target that the writer cannot see or that does not resolve SHALL keep the plain link, so both states SHALL give the same result.
Every surface that offers the plain link SHALL offer it only where the predicate allows it.

#### Scenario: A withheld entity target reads as an absent one
- **WHEN** a restricted writer adds a plain link from a person to a person page it cannot see
- **THEN** the write observes the same result as a plain link to a page that does not exist

#### Scenario: A prose link between two people is accepted only as a named relation
- **WHEN** an agent accepts, without naming a relation, a queue item for a body wikilink from one person entity to another
- **THEN** the call is refused with `RELATION_CHOICE_REQUIRED` and the person relations, and accepting it with one of them writes that relation

#### Scenario: Accepting a candidate with a refused plain link
- **WHEN** an agent accepts a relation candidate between two people with the plain link
- **THEN** the call is refused with `UNTYPED_ENTITY_RELATION_REFUSED`, the ranked options and no plain link, and the page is unchanged

### Requirement: Relation refusals carry ranked options and exact routes

A `GENERIC_RELATION_REFUSED` or `UNTYPED_ENTITY_RELATION_REFUSED` refusal SHALL carry up to eight ranked specific relations, each with its key, label, description and parent, and a route to the full list.
An option whose key a vault alias shadows SHALL carry the spelling to `write`.
It SHALL carry the exact retry, `propose-relation` and `save-relations` calls, and the plain-link edge only where the predicate allows it.
Its code, reason and remediation SHALL agree on the routes it offers.

#### Scenario: The untyped-entity refusal offers no plain link
- **WHEN** a write is refused with `UNTYPED_ENTITY_RELATION_REFUSED`
- **THEN** its routes are the specific route and the propose route, no candidate is the plain link, and its remediation names no plain link

#### Scenario: A retry with a person relation commits without a body link
- **WHEN** the agent repeats the refused write with the first listed relation in place of the plain link
- **THEN** the write commits and the page holds that relation

#### Scenario: A generic edge between two people offers no plain link
- **WHEN** a write adds a generic relation between two person entities
- **THEN** the refusal is `GENERIC_RELATION_REFUSED` with the specific and propose routes and no plain-link route

## MODIFIED Requirements

### Requirement: The refusal menu ranks admissible relations from registry data and usage

One producer SHALL build the menu of specific relations for every surface that offers one in place of the generic relation.
A relation SHALL be admissible when it is active, is not generic, is allowed in the page's scope, and fits the pages' declared endpoints where it declares any.
A relation that declares no endpoints and inherits none SHALL be admissible for every pair.
Admissible relations SHALL rank by these keys in order:
1. a relation whose own endpoints name both pages;
2. a relation the vault already authors between pages of the same note types, most used first, counting authored relations that are neither generic nor the plain link, but never lifting a `fallback` one;
3. an extension before a core relation;
4. the registry's order.
The menu SHALL hold at most eight relations, stable for one edge.
The usage count SHALL be computed in memory on the refusal path from the corpus the write already holds, and SHALL count only facts whose pages the writer may see.

#### Scenario: A relation the vault already uses for the pair ranks first
- **WHEN** the vault authors one admissible relation between notes of the two note types more often than another
- **THEN** the refusal lists that relation before the other

#### Scenario: Endpoints that name both pages outrank usage
- **WHEN** an admissible relation declares endpoints that name both pages
- **THEN** it ranks before a relation that declares none, however often the vault uses the other

#### Scenario: An extension ranks before a core relation
- **WHEN** an extension and a core relation tie on the earlier keys
- **THEN** the extension is listed first

### Requirement: A write that adds a generic relation is refused with specific options

A governed live write that adds a generic relation SHALL refuse before commit with `GENERIC_RELATION_REFUSED`, for every pair of pages.
The barrier SHALL judge only added edges: an edge on the page before an edit, or carried by a successor, SHALL NOT trigger it.
It SHALL cover create, replacement, edit, observe, overwrite and append, and SHALL skip pages that are not live and `adoption_compile`.
It SHALL read genericity from the registry attribute and SHALL NOT compare a relation key; no answer SHALL keep the generic relation.
A target the writer cannot see SHALL read as one that does not exist.
Identical bullets SHALL be refused once.

#### Scenario: A note-to-note generic edge is refused with the menu and three routes
- **WHEN** a create or an edit adds a generic relation between two notes
- **THEN** the write is refused with `GENERIC_RELATION_REFUSED`, the ranked options and the three routes
- **AND** the page is unchanged

#### Scenario: A retry with the top option commits
- **WHEN** the agent repeats the write with the first listed relation in place of the generic relation
- **THEN** the write commits and the page holds that relation

#### Scenario: A plain link commits
- **WHEN** the agent repeats a refused note-to-note write with the plain link in place of the generic relation
- **THEN** the write commits

#### Scenario: An entity edge is refused the same way
- **WHEN** a write adds a generic relation that touches an entity
- **THEN** it is refused with the same code, with the plain-link route only where the plain-link predicate allows it

#### Scenario: An edit that leaves a legacy generic edge alone commits
- **WHEN** a page already holds a generic relation and an edit adds no generic relation
- **THEN** the edit commits and the legacy edge is unchanged

#### Scenario: A draft and a bulk import stay writable
- **WHEN** a draft or pending page, or an `adoption_compile` write, adds a generic relation
- **THEN** the barrier does not refuse the write

#### Scenario: A carried edge is not newly authored
- **WHEN** a superseding page retains its predecessor's generic relation
- **THEN** the barrier does not treat it as an addition

#### Scenario: A withheld target reads as an absent one
- **WHEN** a restricted writer adds a generic relation to a target it cannot see
- **THEN** the refusal equals the refusal for a target that does not exist, and no option depends on the target's type

### Requirement: Generators leave relation choice to the agent

A relation candidate that observes only similarity or co-participation SHALL name no relation and no bullet.
It SHALL carry the ranked specific relations, and the plain link where the plain-link predicate allows it.
Accepting it SHALL require a `requested_relation` naming one of those, and SHALL refuse a missing choice or the generic relation with `RELATION_CHOICE_REQUIRED`.
Compile proposals, question-pair suggestions and upkeep link proposals SHALL carry the same choice.

#### Scenario: A generated candidate does not choose a relation implicitly
- **WHEN** a generator finds two notes that share a source, a question or a resolution target
- **THEN** its output carries the ranked options and the plain link and names no relation

#### Scenario: A candidate between two people offers no plain link
- **WHEN** a generator finds two person entities that share a source
- **THEN** its output and its upkeep accept route carry the ranked options, no plain link, and a `when_none_is_stated` route that says to dismiss the candidate when the evidence does not state a relation

#### Scenario: Accepting without a choice is refused
- **WHEN** an agent accepts such a candidate without naming a relation
- **THEN** the call is refused with `RELATION_CHOICE_REQUIRED` and the page is unchanged

#### Scenario: An upkeep proposal still offers the pair and needs a choice
- **WHEN** two notes with no authored relation share a source
- **THEN** the upkeep link proposal for the pair is offered
- **AND** its route carries `choose` with the ranked options and the plain link, and leaves `requested_relation` for the agent to fill

#### Scenario: Accepting with a chosen relation commits
- **WHEN** an agent accepts the candidate with an offered relation or with an allowed plain link
- **THEN** the page holds one bullet with that relation to the target

### Requirement: Honest generic and abstaining outcomes remain first-class

Guidance SHALL tell the caller to choose the most specific truthful registered relation.
When none fits, the caller SHALL propose a durable recurring relation type, write a plain link where the plain-link predicate allows it, or author no edge.
Guidance SHALL NOT suggest the generic relation for new authoring.
Resolution SHALL NOT turn topical proximity into directional meaning, require a proposal for every connection, or use a vocabulary-diversity quota.

#### Scenario: Legitimately generic connection stays generic
- **WHEN** two notes have a durable connection but the available evidence supports no more specific semantic claim
- **THEN** the resolver presents the plain link as the honest last resort
- **AND** it emits no requirement to create a new relation and does not present the generic relation

#### Scenario: Two people get no plain-link last resort
- **WHEN** two person entities have a durable connection that no listed relation expresses
- **THEN** guidance names the relation proposal route and no edge as the outcomes, and does not present the plain link

#### Scenario: A relation that no registered one expresses is proposed
- **WHEN** an agent can state a truthful relation that no registered relation expresses
- **THEN** guidance names the relation proposal route before the plain link

#### Scenario: Topical proximity does not become a directional claim
- **WHEN** two notes discuss the same topic without evidence of support, causation, implementation, or another directional relation
- **THEN** deterministic similarity evidence does not convert the connection into `supports`, `causes`, `implements`, or another specific predicate
