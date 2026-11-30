## MODIFIED Requirements

### Requirement: Exact-title lookup returns matching Records rows

`query_records` SHALL accept a work title, with optional collection, limit and continuation. The lookup SHALL match a stored title regardless of letter case and runs of whitespace, through the folded index derived from `title_lookup`. A match SHALL carry its title as stored, fully released scalar identifying details, and released collection and row provenance. Distinct matching rows SHALL remain distinct, and ordinary equality SHALL stay exact.

#### Scenario: Two collections hold the same title

- **WHEN** a caller looks up an exact title found in two eligible collections
- **THEN** one reply returns both matches with their provenance and admitted details

#### Scenario: The caller types a title with different case or spacing

- **WHEN** a caller looks up "the glass harbor" or "The  Glass Harbor " and a collection stores "The Glass Harbor"
- **THEN** the reply returns that row with its title as stored

#### Scenario: Titles differ in more than case or spacing

- **WHEN** a caller looks up "Strasse" and a collection stores only "Straße"
- **THEN** the reply returns no match from that collection

#### Scenario: The caller lists or queries Records without an exact title

- **WHEN** the caller omits the exact title
- **THEN** the existing catalogue and named-collection queries keep their normal behavior

#### Scenario: A lookup supplies filters or sorting

- **WHEN** a caller combines an exact title with arguments outside title mode
- **THEN** the reply names the conflicting arguments for the caller to remove

## ADDED Requirements

### Requirement: The store maintains each declared title index

The store SHALL build the folded title index of every title-declared native collection without a manifest change. It SHALL leave collections without `title_lookup` unchanged. Until the index is ready, title lookup SHALL count the collection as not checked and SHALL say whether a retry or a named change is needed.

#### Scenario: A title index is being prepared

- **WHEN** a title-declared collection's folded index is building or waiting to build
- **THEN** the lookup counts it as being prepared, tells the caller to retry shortly, and the collection's ordinary queries keep working

#### Scenario: A title index build failed

- **WHEN** a title-declared collection's folded index build failed
- **THEN** the lookup counts it as not checked and states the recorded cause and the change that clears it

#### Scenario: A collection has no title declaration

- **WHEN** the store upgrades a collection without `title_lookup`
- **THEN** that collection keeps its projection and does not rebuild
