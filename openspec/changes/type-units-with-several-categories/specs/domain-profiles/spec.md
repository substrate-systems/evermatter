## ADDED Requirements

### Requirement: Served profile lines carry their categories
A served profile line that is a semantic unit SHALL carry `categories`. The `domain_profiles` block SHALL carry `category_definitions`: for each category that a served line uses, its `teach` line or else its `description`, at most 160 characters. The definitions SHALL count within `budgets.profiles_max_chars`. A definition that does not fit SHALL be omitted and counted in `omitted`.

#### Scenario: A goal line is served as a goal
- **WHEN** a selected profile holds `- [goal] Keep monthly spending under budget`
- **THEN** the served line carries `categories` `["goal"]`, and `category_definitions` carries the meaning of `goal`

#### Scenario: Definitions never push out a profile line
- **WHEN** the profile block has room for its lines but not for every definition
- **THEN** every line that fitted before is still served, and each missing definition is counted in `omitted`
