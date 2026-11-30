## ADDED Requirements

### Requirement: Exact-title lookup returns matching Records rows

`query_records` SHALL accept an exact work title, with optional collection, limit and continuation. The lookup SHALL use the declared string field and typed equality index. A match SHALL carry its title, fully released scalar identifying details, and released collection and row provenance. Distinct matching rows SHALL remain distinct.

#### Scenario: Two collections hold the same title

- **WHEN** a caller looks up an exact title found in two eligible collections
- **THEN** one reply returns both matches with their provenance and admitted details

#### Scenario: The caller lists or queries Records without an exact title

- **WHEN** the caller omits the exact title
- **THEN** the existing catalogue and named-collection queries keep their normal behavior

#### Scenario: A lookup supplies filters or sorting

- **WHEN** a caller combines an exact title with arguments outside title mode
- **THEN** the reply names the conflicting arguments for the caller to remove

### Requirement: Exact-title lookup reports admitted coverage

The lookup SHALL prove collection-wide row admission before seeking titles, independently of current rows or holds. Coverage SHALL distinguish complete, partial and unavailable reads of the visible native Records collections, counting a visible collection without a readable title declaration, or one stored as files, as not checked. A reply that a retry cannot change SHALL name the change that would. The system SHALL bound ownership intake before reading manifest bodies.

#### Scenario: A visible collection has mixed row access

- **WHEN** a visible title-declared collection needs row-specific admission and another is eligible
- **THEN** the reply returns matches from the eligible collection and reports partial coverage

#### Scenario: A visible collection is not set up for title lookup

- **WHEN** a visible native Records collection has no title declaration
- **THEN** the reply reports partial coverage and the number of collections not set up, or, when no collection is set up, names the declaration that would set one up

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

### Requirement: Exact-title pages bind their searched scope

The lookup SHALL apply its page limit after admission and produce deterministic pages. Each continuation SHALL bind the title to the searched scope and its release proof. The reply SHALL verify that proof before releasing results, including coverage for collections with no matches.

#### Scenario: A title lookup reaches its result limit

- **WHEN** the requested page is smaller than the admitted matches
- **THEN** the reply returns a deterministic page and a continuation under the same scope and release rules

#### Scenario: The searched scope changes before release

- **WHEN** a collection's admission or relevant indexed values change after lookup, including in a collection with no matches
- **THEN** the reply rechecks the current scope before releasing matches or a continuation
