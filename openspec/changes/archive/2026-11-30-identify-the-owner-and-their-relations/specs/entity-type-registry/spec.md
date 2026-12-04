## ADDED Requirements

### Requirement: Entity Types Declare Whether They Can Be The Owner
An entity type entry MAY set the closed attribute `self_identity: true`. The core pack SHALL set it on `person` and `organization`. Code SHALL decide whether a page may carry the self mark from this attribute only, never from a type key.

#### Scenario: A vault type that can be the owner
- **WHEN** a vault overlay adds an entity type with `self_identity: true`
- **THEN** a page of that type may carry the self mark

### Requirement: The Relationship Field Holds The Owner's Words
The person type's `relationship` field SHALL hold the owner's own words for how a person relates to the owner, including roles, context and history. A relation that a typed relation can state SHALL also be written as a typed relation between the person's page and the owner's page. No code SHALL compare the field's words with the page's relations.

#### Scenario: Words and relation side by side
- **WHEN** the owner says a person is a friend and the owner's page is identified
- **THEN** the person's page carries a `friend_of` relation to the owner's page and keeps the owner's words in `relationship`
