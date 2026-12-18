## ADDED Requirements

### Requirement: A Unit Write Accepts Several Categories
`add_observation` and `observe_memory` SHALL accept `category` as one string or as a list of strings, in the order the author wants, primary first. Validation SHALL apply the parser's category-list rules, so that validation rejects every list that commit rejects. An update that names `category` SHALL replace the whole list, and an update that omits it SHALL keep the list. An append to a category SHALL treat a unit that carries that category anywhere in its list as part of that category.

#### Scenario: A list is written in order
- **WHEN** a caller adds an observation with `category: ["requirement", "constraint"]`
- **THEN** the page gains `- [requirement, constraint] …` and the unit's primary category is `requirement`

#### Scenario: Validate and commit agree on a bad list
- **WHEN** a caller validates, then commits, an observation with `category: ["risk", "risk"]`
- **THEN** both refuse it with the same error, which names `risk`

#### Scenario: An update without a category keeps the list
- **WHEN** a caller updates the content of a `[requirement, constraint]` unit without naming `category`
- **THEN** the unit keeps both categories in their order

### Requirement: A Multi-Category Append Reads Each Populated Category
An append that names several categories SHALL need a current read of each named category that already holds an observation.

#### Scenario: Both populated categories must be read
- **WHEN** a caller appends `[requirement, constraint]` to a page whose `requirement` and `constraint` categories both hold observations, with a read of `requirement` only
- **THEN** nothing is saved, and the response names `constraint` as the category to read first
