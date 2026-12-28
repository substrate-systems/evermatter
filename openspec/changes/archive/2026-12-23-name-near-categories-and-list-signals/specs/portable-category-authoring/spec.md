## ADDED Requirements

### Requirement: The Save Tools List The Categories And When To Use Two
The `category` description of `add_observation` SHALL say that one statement can need several categories, that each clause and condition is checked, that a statement which both states something and sets a limit lists the two categories with the primary first, and that each distinct role takes one category. It SHALL list the shipped core categories, read from the category registry, and SHALL point to `schema.inspect` for the vault's own categories. It SHALL name no vault category.

#### Scenario: The description lists the shipped categories
- **WHEN** an agent lists the tools
- **THEN** the `category` description of `add_observation` names every shipped core category, including `goal`, and says when to list two

#### Scenario: The edit tool points to the save tool's text
- **WHEN** an agent lists the tools
- **THEN** the `category` description of `edit_note` points to that of `add_observation` instead of repeating it

#### Scenario: A vault category stays out of the tool description
- **WHEN** a vault registers its own category `oven_rule`
- **THEN** the tool description does not name `oven_rule` and points to `schema.inspect` for the vault's categories

### Requirement: The Save Tools Tell Close Categories Apart
The `category` description SHALL add, for each shipped core category whose registry entry carries a `contrast` attribute, that one line, such as that a goal has an end. The contrast lines SHALL come from the shipped category pack and SHALL NOT be written in code. A vault's `contrast` SHALL NOT enter the tool description.

#### Scenario: A contrast comes from the pack
- **WHEN** the shipped `goal` entry carries the contrast "has an end; a lasting direction is not a goal"
- **THEN** the `category` description carries that line after `goal`, and changing the pack text changes the description with no code change
