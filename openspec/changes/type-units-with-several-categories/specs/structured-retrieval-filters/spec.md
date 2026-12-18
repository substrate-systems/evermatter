## ADDED Requirements

### Requirement: Category Filters Match Any Of A Unit's Categories
A filter on `unit.category` or `unit.category_key` SHALL be evaluated over every category of the unit. `$eq` and `$in` SHALL match when any category matches, and `$ne` SHALL match when no category equals the operand. `$contains` and `$all` SHALL test membership in the unit's categories. These two fields SHALL NOT count as array fields for the `$eq` validation rule, so a filter written for one category keeps its meaning.

#### Scenario: A category filter matches a second category
- **WHEN** recall uses `{"unit.category":{"$eq":"constraint"}}` and a unit carries `[requirement, constraint]`
- **THEN** the unit matches

#### Scenario: Not-equal excludes a unit that has the category anywhere
- **WHEN** recall uses `{"unit.category":{"$ne":"constraint"}}` against the same unit
- **THEN** the unit does not match

#### Scenario: All tests the whole set
- **WHEN** recall uses `{"unit.category":{"$all":["requirement","constraint"]}}`
- **THEN** the unit matches, and a unit carrying only `requirement` does not
