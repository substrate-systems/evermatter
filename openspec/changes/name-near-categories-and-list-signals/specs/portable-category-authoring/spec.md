## ADDED Requirements

### Requirement: The Save Tools List The Categories And When To Use Two
The `category` description of `add_observation` and `edit_note` SHALL say that one statement can need several categories, that each clause and condition is checked, that a statement which both states something and sets a limit lists the two categories with the primary first, and that each distinct role takes one category. It SHALL list the shipped core categories, read from the category registry, and SHALL point to `schema.inspect` for the vault's own categories. It SHALL name no vault category.

#### Scenario: The description lists the shipped categories
- **WHEN** an agent lists the tools
- **THEN** the `category` description of `add_observation` names every shipped core category, including `goal`, and says when to list two

#### Scenario: A vault category stays out of the tool description
- **WHEN** a vault registers its own category `oven_rule`
- **THEN** the tool description does not name `oven_rule` and points to `schema.inspect` for the vault's categories
