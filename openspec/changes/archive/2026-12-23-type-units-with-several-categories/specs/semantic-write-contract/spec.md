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

### Requirement: Category Edits Preserve Omitted Evidence
When an update changes categories but keeps the text and kind, validation and commit SHALL preserve omitted metadata, authored links and stored relationships. The writer SHALL apply explicit replacements under the existing update rules. A change to text or kind SHALL retain its existing relation rules.

#### Scenario: Reclassify a claim without resending its links
- **WHEN** an author adds a category to an unchanged claim without supplying `relations`
- **THEN** the claim keeps its `evidenced_by` link and its stored relationships

#### Scenario: A caller copies the public text
- **WHEN** a caller changes categories and resends the same claim with links shown by title
- **THEN** the writer keeps the stored link spelling and any omitted evidence in preview and commit

#### Scenario: Replace links explicitly
- **WHEN** an author changes the categories of an unchanged claim and sends an empty `relations` list
- **THEN** the writer removes optional relations under the same rules as any explicit replacement
