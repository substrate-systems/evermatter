## ADDED Requirements

### Requirement: A relation refusal names the relations that qualify

A `GENERIC_RELATION_REFUSED` message SHALL tell the writer to name a specific relation that the evidence states, and SHALL name up to five, read from the relation registry, that any page may author to any other without a review. The list SHALL leave out a relation that replaces its target or sits in a frontmatter field. A refusal of a plain link or a generic relation between two entities SHALL name the first five relations of that pair's ranked menu instead.

#### Scenario: A generic relation refusal names what to write instead

- **WHEN** a write adds a generic relation between two notes
- **THEN** the message of `GENERIC_RELATION_REFUSED` names the registry's specific relations and the prose link
- **AND** a retry with one of the named relations commits

#### Scenario: A refusal between two entities names that pair's relations

- **WHEN** an edit adds a plain link between two people
- **THEN** the refusal's message names the relations that the menu for two people ranks first, not the registry's list

### Requirement: A disposition refusal names what links the page

A `RELATION_DISPOSITION_MISSING` finding SHALL carry that registry list as its options, and the agent reply SHALL list them as its candidates. The reply and the finding's remediation SHALL name a prose link, a specific relation that the evidence states and the reviewed-none retry. The remediation text SHALL name the first three relations of the list. For an existing page whose identity is its path, the remediation SHALL name a qualifying typed relation and the identity backfill instead.

#### Scenario: A page that links to no other page is told what qualifies

- **WHEN** `create_note` is refused with `RELATION_DISPOSITION_MISSING`
- **THEN** the reply's message names the prose link and the registry's specific relations, which it lists as its candidates
- **AND** a retry whose `## Relations` section names the first candidate to another note commits
