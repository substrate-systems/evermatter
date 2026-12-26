## ADDED Requirements

### Requirement: Entity Types Declare Whether Their Pages Have A Life Span
An entity type entry MAY set the closed attribute `life_span: true`. The core pack SHALL set it on `person`. A vault type MAY set it, and a type whose parent sets it SHALL inherit it. Code SHALL decide whether a page may carry a life date from this attribute only, never from a type key.

#### Scenario: A vault type with a life span
- **WHEN** a vault overlay adds an entity type `horse` with `life_span: true`
- **THEN** a page of that type may carry a birth date

#### Scenario: A type without a life span
- **WHEN** a caller sets a birth date on an `organization` page
- **THEN** the write is refused before any change, and the message names the type and the attribute `life_span`
