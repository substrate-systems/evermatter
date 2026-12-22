## ADDED Requirements

### Requirement: A short reply keeps the turn's own skills

When a default connector reply has no room for the catalogue, it SHALL drop the general list whole and keep in `turn_items` the items that fit the turn: those that the engine named for it, then, within `skills_turn_max_chars`, those whose page the turn reached or that share its words. The rest SHALL become a count in `note` with the call that lists them and the call that finds one. An own item SHALL NOT yield to the general list.

#### Scenario: A listed skill fits the turn

- **WHEN** the owner asks about a price in lower case, one of many listed skills is about prices, and the reply has no room for the list
- **THEN** `turn_items` holds that skill with its `ref`, and `note` counts the others

#### Scenario: A fitting skill is known by name only

- **WHEN** the catalogue could give a fitting skill by name alone
- **THEN** `turn_items` holds its kind and name, and `names_advice` says how to open it

#### Scenario: No skill fits the turn

- **WHEN** no listed or named item fits the turn
- **THEN** the block holds the count and the two calls
