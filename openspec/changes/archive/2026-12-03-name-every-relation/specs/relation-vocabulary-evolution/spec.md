## ADDED Requirements

### Requirement: A write that adds a plain link between two pages is refused

With the generic-relation scope and exemptions, governed live writes SHALL refuse added plain links only where the plain-link predicate refuses them. The barrier SHALL read declared plain-link behaviour, edge origin and endpoint roles. It SHALL return `UNTYPED_ENTITY_RELATION_REFUSED` between two writer-visible entities and `PLAIN_LINK_REFUSED` otherwise. The barrier SHALL permit prose links. The semantic write contract SHALL determine which prose links count for connectivity.

#### Scenario: A plain link between two notes is refused with the prose-link route
- **WHEN** a create or an edit adds `- links_to [[Other Note]]` under `## Relations` of a compiled note, and the target is a compiled note
- **THEN** the write is refused with `PLAIN_LINK_REFUSED`, the ranked options, and the specific, propose and prose-link routes
- **AND** the page is unchanged

#### Scenario: A related entry between two notes is refused the same way
- **WHEN** a compiled note adds a `related:` frontmatter entry that names another compiled note
- **THEN** the write is refused with `PLAIN_LINK_REFUSED`

#### Scenario: A plain link from a note to an entity is refused
- **WHEN** a write adds `- links_to [[Some Person]]` under `## Relations` of a compiled note
- **THEN** the write is refused with `PLAIN_LINK_REFUSED`

#### Scenario: A prose link commits and connects the page
- **WHEN** a new compiled note links another resolved compiled note only in its prose
- **THEN** the barrier does not refuse the write, and the link counts for the rule that a new page connects to the vault

#### Scenario: A prose link to a collection does not count for connectivity
- **WHEN** the only link in a new compiled note is a prose link to a collection manifest
- **THEN** the link does not satisfy the connectivity rule, as the semantic write contract requires

#### Scenario: An edit that keeps a legacy plain link commits
- **WHEN** a page already holds a plain link and an edit adds no new one
- **THEN** the edit commits and the legacy edge is unchanged

#### Scenario: A body wikilink between two entities commits
- **WHEN** an edit adds `[[Other Person]]` in the prose of a person entity
- **THEN** the barrier does not refuse the write

#### Scenario: A plain link between two people is refused
- **WHEN** a create or an edit adds `- links_to [[Other Person]]` under `## Relations` of a person entity, and the target is a person entity
- **THEN** the write is refused with `UNTYPED_ENTITY_RELATION_REFUSED` and the page is unchanged

#### Scenario: A plain link between any two entities is refused
- **WHEN** a write adds a plain link from a person entity to an organization entity, or between two concept entities
- **THEN** the write is refused with `UNTYPED_ENTITY_RELATION_REFUSED`, its routes are the specific and propose routes, and its remediation says to leave the edge out when the evidence does not say how the two relate

#### Scenario: A draft and a bulk import stay writable
- **WHEN** a draft page, or an `adoption_compile` write, adds a plain link between two pages
- **THEN** the barrier does not refuse the write

### Requirement: A weak relation commits only from a reviewed preview

A governed live write that adds a `fallback` relation SHALL refuse with `FALLBACK_RELATION_NEEDS_REVIEW` unless `review` holds the token from a preview of this exact write.
For an edit that token SHALL be the transition token of its exact bytes; for a creation, the hash of the draft that preflight builds.
The check SHALL keep no state, and one preview SHALL cover every weak edge in the write.
The refusal SHALL carry the menu and the specific, propose and preview routes.

#### Scenario: A weak relation without review is refused
- **WHEN** an edit adds `- knows [[Other Person]]` to a person entity without `review`
- **THEN** the write is refused with `FALLBACK_RELATION_NEEDS_REVIEW`, a menu that does not list `knows`, and the preview route
- **AND** the page is unchanged

#### Scenario: The same write commits from its own preview
- **WHEN** the agent previews that write and sends it again with `review` set to the preview's `review_token`
- **THEN** the write commits and the page holds the weak relation

#### Scenario: Another write's token does not review it
- **WHEN** the agent sends the write with a token from a preview of a different write
- **THEN** the write is refused and the page is unchanged

#### Scenario: A vault extension of a weak relation is not weak
- **WHEN** a write adds a vault extension whose parent is `knows`
- **THEN** the write commits without review, because the extension names a more specific meaning

### Requirement: Writers without review route a weak relation through a reviewed edit

A writer that takes no `review` (`supersede_note`, the entity writer, and file create, overwrite and append) SHALL refuse a write that adds a fallback relation, naming the route: write without the weak edge, then add it through a reviewed `edit_note`.
Accepting a queue candidate SHALL review the accepted edge only, through an internal flag that no tool parameter carries.
The generic and plain-link checks SHALL still apply to it.

#### Scenario: An entity with a weak relation is refused with the edit route
- **WHEN** an entity is created with a `knows` relation item
- **THEN** the creation is refused with `FALLBACK_RELATION_NEEDS_REVIEW` and the reviewed `edit_note` route, and no entity page is written

#### Scenario: Accepting a weak candidate from the queue commits
- **WHEN** an agent accepts a relation candidate with `knows` as the requested relation
- **THEN** the page holds the `knows` bullet

#### Scenario: A direct edit cannot claim the queue's review
- **WHEN** a direct edit call carries a parameter that names the queue's review
- **THEN** the call is refused as an invalid argument and the page is unchanged

## REMOVED Requirements

### Requirement: A write that adds a plain link between two entities is refused
**Reason**: The plain-link refusal now covers every pair of resolved pages, not only two entities.

**Migration**: See "A write that adds a plain link between two pages is refused", which keeps the entity refusal code and scenarios.

## RENAMED Requirements

- FROM: `### Requirement: A retry between two entities names no default relation`
- TO: `### Requirement: A retry names no default relation`

## MODIFIED Requirements

### Requirement: The plain link is offered only where it stays writable

One predicate SHALL decide whether the plain link answers an edge.
It SHALL refuse it for any two resolved pages.
A target that the writer cannot see or that does not resolve SHALL keep the plain link, so both states SHALL give the same result.
No surface SHALL offer the plain link where the predicate refuses it.

#### Scenario: A withheld entity target reads as an absent one
- **WHEN** a restricted writer adds a plain link to a page it cannot see
- **THEN** the write observes the same result as a plain link to a page that does not exist

#### Scenario: A prose link between two people is accepted only as a named relation
- **WHEN** an agent accepts, without naming a relation, a queue item for a body wikilink from one person entity to another
- **THEN** the call is refused with `RELATION_CHOICE_REQUIRED` and the person relations, and accepting it with one of them writes that relation

#### Scenario: A prose link between two notes is accepted only as a named relation
- **WHEN** an agent accepts, without naming a relation, a queue item for a body wikilink between two compiled notes
- **THEN** the call is refused with `RELATION_CHOICE_REQUIRED` and the ranked options, and no candidate offers the plain link

#### Scenario: Accepting a candidate with a refused plain link
- **WHEN** an agent accepts a relation candidate between two resolved pages with the plain link
- **THEN** the call is refused with the plain-link refusal for that pair, the ranked options and no plain link, and the page is unchanged

### Requirement: Relation refusals carry ranked options and exact routes

A `GENERIC_RELATION_REFUSED`, `PLAIN_LINK_REFUSED`, `UNTYPED_ENTITY_RELATION_REFUSED` or `FALLBACK_RELATION_NEEDS_REVIEW` refusal SHALL rank up to eight options with key, label, description and parent. It SHALL give a route to the full list and exact retry, propose and save calls. A shadowed key SHALL spell out what to write. It SHALL offer prose unless both pages are entities and omit a refused plain link. Its code, reason, remediation and routes SHALL agree.

#### Scenario: An option carries what the agent needs to write it
- **WHEN** a refusal lists an option whose key a vault alias shadows
- **THEN** the option carries its key, label, description, parent and the spelling to `write`, and the retry uses a placeholder key

#### Scenario: The untyped-entity refusal offers no plain link
- **WHEN** a write is refused with `UNTYPED_ENTITY_RELATION_REFUSED`
- **THEN** its routes are the specific route and the propose route, no candidate is the plain link, and its remediation names no plain link

#### Scenario: A retry with a person relation commits without a body link
- **WHEN** the agent repeats the refused write with the first listed relation in place of the plain link
- **THEN** the write commits and the page holds that relation

#### Scenario: A generic edge between two people offers no plain link
- **WHEN** a write adds a generic relation between two person entities
- **THEN** the refusal is `GENERIC_RELATION_REFUSED` with the specific and propose routes and no plain-link route

#### Scenario: A generic edge between two notes names the prose link
- **WHEN** a write adds a generic relation between two notes
- **THEN** the refusal is `GENERIC_RELATION_REFUSED` with the specific, propose and prose-link routes and no plain-link route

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
- **WHEN** the agent repeats a refused write with the plain link in place of the generic relation, and the target does not resolve
- **THEN** the write commits

#### Scenario: A prose link commits in place of the generic relation
- **WHEN** the agent repeats a refused note-to-note write with the edge removed and the link kept in the body
- **THEN** the write commits

#### Scenario: An entity edge is refused the same way
- **WHEN** a write adds a generic relation that touches an entity
- **THEN** it is refused with the same code and no plain-link route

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
It SHALL carry the ranked specific relations and no plain link where the plain-link predicate refuses it.
Accepting it SHALL require a `requested_relation` naming one of those, and SHALL refuse a missing choice or the generic relation with `RELATION_CHOICE_REQUIRED`.
Compile proposals, question-pair suggestions and upkeep link proposals SHALL carry the same choice.

#### Scenario: A generated candidate does not choose a relation implicitly
- **WHEN** a generator finds two notes that share a source, a question or a resolution target
- **THEN** its output carries the ranked options, no plain link, and names no relation

#### Scenario: A candidate between two people offers no plain link
- **WHEN** a generator finds two person entities that share a source
- **THEN** its output and its upkeep accept route carry the ranked options, no plain link, and a `when_none_is_stated` route that says to dismiss the candidate when the evidence does not state a relation

#### Scenario: Accepting without a choice is refused
- **WHEN** an agent accepts such a candidate without naming a relation
- **THEN** the call is refused with `RELATION_CHOICE_REQUIRED` and the page is unchanged

#### Scenario: An upkeep proposal still offers the pair and needs a choice
- **WHEN** two notes with no authored relation share a source
- **THEN** the upkeep link proposal for the pair is offered
- **AND** its route carries `choose` with the ranked options and no plain link, and leaves `requested_relation` for the agent to fill

#### Scenario: Accepting with a chosen relation commits
- **WHEN** an agent accepts the candidate with an offered relation
- **THEN** the page holds one bullet with that relation to the target

### Requirement: Honest generic and abstaining outcomes remain first-class

Guidance SHALL tell the caller to choose the most specific truthful registered relation.
When none fits, the caller SHALL propose a durable recurring relation type, keep the link in prose between two pages that are not both entities, or author no edge.
Guidance SHALL NOT suggest the generic relation or the plain link for new authoring.
Resolution SHALL NOT turn topical proximity into directional meaning, require a proposal for every connection, or use a vocabulary-diversity quota.

#### Scenario: Legitimately generic connection stays generic
- **WHEN** two notes have a durable connection but the available evidence supports no more specific semantic claim
- **THEN** guidance names the prose link as the honest last resort
- **AND** it emits no requirement to create a new relation and does not present the generic relation or the plain link

#### Scenario: A relation that no registered one expresses is proposed
- **WHEN** an agent can state a truthful relation that no registered relation expresses
- **THEN** guidance names the relation proposal route before the prose link

#### Scenario: Two people get no plain-link last resort
- **WHEN** two person entities have a durable connection that nothing says how
- **THEN** guidance names the relation proposal route and no edge as the outcomes, and tells the agent to say so to the user

#### Scenario: A relation stated in passing is recorded
- **WHEN** the user says how two people relate while asking for something else, such as "I talked to Dana, who is Sam's wife"
- **THEN** guidance tells the agent to record that relation as a typed edge in the same turn, within the engagement level

#### Scenario: Two names together are not a relation
- **WHEN** the user only puts two names together, such as "Dana and Sam both came"
- **THEN** guidance tells the agent to write no relation between them

#### Scenario: Topical proximity does not become a directional claim
- **WHEN** two notes discuss the same topic without evidence of support, causation, implementation, or another directional relation
- **THEN** deterministic similarity evidence does not convert the connection into `supports`, `causes`, `implements`, or another specific predicate

### Requirement: A retry names no default relation

For every pair of pages, the specific route SHALL name a placeholder key, not a listed relation, and SHALL tell the writer to use the listed relation that the evidence states.

#### Scenario: A retry between two things names no default claim
- **WHEN** a plain link between two entities of a vault-defined equipment type is refused
- **THEN** the first candidate is `compatible_with`, and the retry names a placeholder key, not `compatible_with` or `supports`

#### Scenario: A retry between two people names no default either
- **WHEN** a plain link between two person entities is refused
- **THEN** the retry names a placeholder key, not `kin_of`

#### Scenario: A retry between two notes names no default either
- **WHEN** a plain link or a generic relation between two notes is refused
- **THEN** the retry names a placeholder key, not `supports`
