## ADDED Requirements

### Requirement: The Parser Reads A Fixed Ceiling Of Categories
The parser SHALL read at most 64 categories in one statement's list, a fixed grammar bound that no setting changes. A compact line over it SHALL stay ordinary Markdown, and a rich block over it SHALL fall back to its title category with a `too_many_categories` diagnostic. Python and the Rust side SHALL use the same ceiling.

#### Scenario: A long list parses
- **WHEN** a stored compact line lists 40 valid categories
- **THEN** it is a unit that carries all 40

#### Scenario: A line over the ceiling stays Markdown
- **WHEN** a hand-written compact line lists 65 valid categories
- **THEN** it is no unit, and under validation it carries `too_many_categories`

### Requirement: A Save Meets The Owner's Category Limit
A save SHALL refuse a statement that it adds or changes when the statement carries more categories than the owner's `categories_per_statement` setting. The refusal SHALL carry `too_many_categories` and SHALL name the statement's count, the limit, and that the owner sets the limit in `memory_settings`. Python SHALL hand the limit to the Rust side with the vocabulary, and both SHALL refuse the same statements.

#### Scenario: A long list saves under the default
- **WHEN** an agent adds a statement with 10 categories and the setting is at its default
- **THEN** the save commits and the unit carries all 10 categories

#### Scenario: A list over the owner's limit is refused
- **WHEN** the owner has set `categories_per_statement` to 4 and an agent adds a statement with 5 categories
- **THEN** the save is refused with `too_many_categories`, naming 5, 4 and `memory_settings`, and nothing is written

### Requirement: The Category Limit Never Changes Stored Statements
The owner's category limit SHALL NOT change derived state. A stored statement SHALL keep its categories, identity and rows whatever the setting, and a save that leaves such a statement unchanged SHALL NOT be refused for it.

#### Scenario: A stored statement survives a lower limit
- **WHEN** a page holds a stored statement with 6 categories, the owner lowers the limit to 4, and an agent edits another statement on that page
- **THEN** the edit commits and the 6-category statement keeps its categories and reference

#### Scenario: Changing an old statement meets the new limit
- **WHEN** the same agent then adds a seventh category to that 6-category statement
- **THEN** the save is refused with `too_many_categories`
