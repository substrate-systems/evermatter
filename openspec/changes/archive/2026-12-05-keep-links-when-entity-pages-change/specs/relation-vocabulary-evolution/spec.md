## REMOVED Requirements

### Requirement: Writers without review route a weak relation through a reviewed edit

**Reason**: The entity writer now leaves a weak edge out and creates the entity instead of refusing.
**Migration**: Replaced by "Writers without review keep a weak edge out of the write".

## ADDED Requirements

### Requirement: Writers without review keep a weak edge out of the write

A writer that takes no `review` SHALL NOT commit a fallback relation. `supersede_note` and file create, overwrite and append SHALL refuse the write and name the route: write without the weak edge, then add it through a reviewed `edit_note`. The entity writer SHALL leave the weak edge out and create the entity.
Accepting a queue candidate SHALL review the accepted edge only, through an internal flag that no tool parameter carries; the generic and plain-link checks SHALL still apply to it.

#### Scenario: An entity with a weak relation is created without it
- **WHEN** an entity is created with a `knows` relation item
- **THEN** the entity exists without that edge, and `next_action` names the reviewed `edit_note` route

#### Scenario: A supersede with a weak relation is refused with the edit route
- **WHEN** a successor note is written with a `knows` relation
- **THEN** the write is refused with `FALLBACK_RELATION_NEEDS_REVIEW` and the reviewed `edit_note` route

#### Scenario: Accepting a weak candidate from the queue commits
- **WHEN** an agent accepts a relation candidate with `knows` as the requested relation
- **THEN** the page holds the `knows` bullet

#### Scenario: A direct edit cannot claim the queue's review
- **WHEN** a direct edit call carries a parameter that names the queue's review
- **THEN** the call is refused as an invalid argument and the page is unchanged

## MODIFIED Requirements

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
- **WHEN** an edit adds `- links_to [[Other Person]]` under `## Relations` of a person entity, and the target is a person entity
- **THEN** the write is refused with `UNTYPED_ENTITY_RELATION_REFUSED` and the page is unchanged

#### Scenario: Entity creation leaves the plain link out
- **WHEN** an entity is created with a `links_to` relation item that names another person entity
- **THEN** the entity exists without that edge, as markdown-relations "Entity creation leaves out a refused edge" requires

#### Scenario: A plain link between any two entities is refused
- **WHEN** an edit adds a plain link from a person entity to an organization entity, or between two concept entities
- **THEN** the write is refused with `UNTYPED_ENTITY_RELATION_REFUSED`, its routes are the specific and propose routes, and its remediation says to leave the edge out when the evidence does not say how the two relate

#### Scenario: A draft and a bulk import stay writable
- **WHEN** a draft page, or an `adoption_compile` write, adds a plain link between two pages
- **THEN** the barrier does not refuse the write
