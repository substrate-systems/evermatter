## ADDED Requirements

### Requirement: Served profile lines carry their categories
A served profile line that is a semantic unit SHALL carry `categories`, and every renderer of the line SHALL show them before its text. The `domain_profiles` block SHALL carry `category_definitions`: for each category that a served line uses, its `teach` line or else its `description`, and its `skill` when set. Lines SHALL take `budgets.profiles_max_chars` first, and definitions SHALL fill what is left. A definition that does not fit SHALL be counted in `definitions_omitted`.

#### Scenario: A goal line is served as a goal
- **WHEN** a selected profile holds `- [goal] Keep monthly spending under budget`
- **THEN** the served line carries `categories` `["goal"]`, the rendered block shows `[goal]` before the text, and `category_definitions` carries the meaning of `goal`

#### Scenario: Profiles use the same key with different meanings
- **WHEN** two served profiles use one category key with different admitted definitions
- **THEN** each definition names the line references it covers
- **AND** an edit to a served definition changes the profile generation

#### Scenario: A client holds another profile
- **WHEN** the client refreshes one profile while keeping another unchanged
- **THEN** each vault definition names the refreshed lines it covers even if the other use of its key stays on the client
- **AND** the service does not repeat unchanged lines or their definitions

#### Scenario: Definitions never push out a profile line
- **WHEN** the profile block has room for its lines but not for every definition
- **THEN** every line that fitted before is still served, `omitted` is unchanged, and `definitions_omitted` counts the missing definitions

#### Scenario: The compact reply keeps the categories
- **WHEN** a client receives the compact form of a maps response that serves a `[goal]` line
- **THEN** the line keeps its `categories` and the block keeps its `category_definitions`

### Requirement: A dropped category definition stays visible
The compact reply SHALL keep `definitions_omitted`. The hook SHALL show the count outside the line budget and direct readers to `schema.inspect` with the page's `registry_scope`. A reader who cannot identify the registry SHALL leave the meaning unresolved.

#### Scenario: The agent learns a definition was dropped
- **WHEN** the block serves a `[goal]` line but has no room for the definition of `goal`
- **THEN** the rendered block says that one definition was not shown and names `schema.inspect` as the way to read it
