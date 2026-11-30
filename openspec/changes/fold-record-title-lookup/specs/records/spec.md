## MODIFIED Requirements

### Requirement: Exact-title lookup returns matching Records rows

`query_records` SHALL accept a work title, with optional collection, limit and continuation. The lookup SHALL match a stored title regardless of letter case and runs of whitespace, through an index derived from `title_lookup`. A match SHALL carry its title as stored, released scalar identifying details, and collection and row provenance. Distinct rows SHALL stay distinct, and ordinary equality SHALL stay exact.

#### Scenario: Two collections hold the same title

- **WHEN** a caller looks up a title found in two eligible collections
- **THEN** one reply returns both matches with their provenance and admitted details

#### Scenario: The caller types a title with different case or spacing

- **WHEN** a caller looks up "the glass harbor" or "The  Glass Harbor " and a collection stores "The Glass Harbor"
- **THEN** the reply returns that row with its title as stored

#### Scenario: Titles differ in more than case or spacing

- **WHEN** a caller looks up "Strasse" and a collection stores only "Straße"
- **THEN** the reply returns no match from that collection

#### Scenario: The caller lists or queries Records without an exact title

- **WHEN** the caller omits the title
- **THEN** the existing catalogue and named-collection queries keep their normal behavior

#### Scenario: A lookup supplies filters or sorting

- **WHEN** a caller combines a title with arguments outside title mode
- **THEN** the reply names the conflicting arguments for the caller to remove

### Requirement: Exact-title lookup reports admitted coverage

The lookup SHALL prove collection-wide row admission before seeking titles. Coverage SHALL distinguish complete, partial and unavailable reads, counting as not checked a collection that is undeclared, still building its title index, or stored as files. The store SHALL build each declared title index without a manifest change. An unretryable reply SHALL name the needed change. Ownership intake SHALL be bounded before manifest bodies are read.

#### Scenario: A visible collection has mixed row access

- **WHEN** a visible title-declared collection needs row-specific admission and another is eligible
- **THEN** the reply returns matches from the eligible collection and reports partial coverage

#### Scenario: A visible collection is not set up for title lookup

- **WHEN** a visible native Records collection has no title declaration
- **THEN** the reply reports partial coverage and the number of collections not set up, or, when no collection is set up, names the declaration that would set one up

#### Scenario: A title index is still being built

- **WHEN** a title-declared collection's title index has not finished building
- **THEN** the reply counts that collection as not yet set up, answers for the other collections, and the collection's ordinary queries keep working

#### Scenario: The named collection does not exist or is withheld

- **WHEN** the caller names a collection that it cannot see as a native Records collection
- **THEN** the lookup refuses with the same not-found answer for both cases

#### Scenario: A collection or title field is withheld

- **WHEN** a withheld collection or an unreadable title could otherwise supply a match
- **THEN** matches, order, limits and provenance reflect only the values the caller may read

#### Scenario: No searched collection has a matching title

- **WHEN** the lookup returns zero matches
- **THEN** coverage shows whether the requested scope was fully checked, partly checked, or unavailable

#### Scenario: The canonical ownership catalogue exceeds the bound

- **WHEN** the bounded identifier read finds more collections than it can certify
- **THEN** the lookup returns unavailable without loading the manifest bodies or releasing matches
