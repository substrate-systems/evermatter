## MODIFIED Requirements

### Requirement: Preview refuses what install would refuse

Preview SHALL validate each collection part, with symbols resolved, by the manifest validation that `records.create` runs. It SHALL check every reference between pack parts with the same target rule that create applies to a stored target, including the sources that a composite natural key needs and the refusal of a derived collection. One function SHALL hold that rule for both.

#### Scenario: An invalid manifest fails at preview
- **WHEN** a collection part declares a saved view over a field that its schema lacks
- **THEN** preview refuses with the code and fix that `records.create` gives, and no part is written

#### Scenario: A reference to an unsupported target fails at preview
- **WHEN** Reading sessions references `@books`, the Books part's natural key has two fields, and the reference gives a source for only one of them
- **THEN** preview refuses with the code that create gives for that target

#### Scenario: A skill the page writer refuses fails at preview
- **WHEN** a skill part's frontmatter carries a field that the schema excludes
- **THEN** preview refuses with `PACK_SKILL_REFUSED`, names the part and the writer's reason, and install never starts
