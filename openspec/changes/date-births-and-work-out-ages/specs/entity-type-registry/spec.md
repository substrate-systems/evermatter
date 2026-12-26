## ADDED Requirements

### Requirement: Entity Types Declare When Their Pages Have No Life Span
An entity type entry MAY set the closed attribute `life_span: false`. The core pack SHALL set it on `organization`, `concept`, `library` and `decision`. A type that does not set it, and an entity type that is not registered, SHALL take life dates. A type SHALL NOT inherit it. Code SHALL decide this from the attribute only, never from a type key.

#### Scenario: A vault's animal type needs no edit
- **WHEN** a vault declared an entity type `horse` before this change, with `concept` as its parent
- **THEN** a page of that type takes a birth date

#### Scenario: A type without a life span
- **WHEN** a caller sets a birth date on an `organization` page
- **THEN** the write is refused before any change, and the message names the type and `life_span`
