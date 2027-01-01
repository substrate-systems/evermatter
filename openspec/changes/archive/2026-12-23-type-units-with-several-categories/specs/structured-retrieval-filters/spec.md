## ADDED Requirements

### Requirement: Category Filters Match Any Of A Unit's Categories
A filter on `unit.category` or `unit.category_key` SHALL be evaluated over every category of the unit, each as a string. `$eq` and `$in` SHALL match when any category matches, and `$ne` SHALL match when no category equals the operand. `$contains` SHALL keep its substring meaning and match when any category contains the operand. The fields SHALL keep their operator set, so `$all` stays refused, and a filter SHALL give the same result as before for a unit with one category.

#### Scenario: A category filter matches a second category
- **WHEN** recall uses `{"unit.category":{"$eq":"constraint"}}` and a unit carries `[requirement, constraint]`
- **THEN** the unit matches

#### Scenario: Not-equal excludes a unit that has the category anywhere
- **WHEN** recall uses `{"unit.category":{"$ne":"constraint"}}` against the same unit
- **THEN** the unit does not match

#### Scenario: Contains stays a substring test
- **WHEN** recall uses `{"unit.category":{"$contains":"decision"}}` and one unit carries `[design_decision]`
- **THEN** that unit matches, as it did before units could carry several categories
