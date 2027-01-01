## MODIFIED Requirements

### Requirement: Exact-title lookup returns matching Records rows

`query_records` SHALL accept a title, with optional collection, limit and continuation. It SHALL use a declared title index or, for the unrestricted owner, the name index. The latter SHALL ignore letter case, spacing, accents and apostrophes. A match SHALL carry its title, fully released identifying details and released collection and row provenance. The owner's name lookup SHALL include natural-key fields, including lists and objects. Distinct matching rows SHALL remain distinct.

#### Scenario: Two collections hold the same title

- **WHEN** a caller looks up an exact title found in two eligible collections
- **THEN** one reply returns both matches with their provenance and admitted details

#### Scenario: The collection declares no title lookup

- **WHEN** the unrestricted owner looks up "the lanterns hour", and a collection without a title declaration stores "The Lantern's Hour" in a text field
- **THEN** the reply returns that row with its title as stored

#### Scenario: A declared title in another letter case

- **WHEN** the unrestricted owner looks up a title in lower case, and a collection with a title declaration stores it with capitals
- **THEN** the reply returns that row

#### Scenario: A long title or a title of digits

- **WHEN** the unrestricted owner looks up "1984", or a stored title of twelve words
- **THEN** the reply returns the row that holds it

#### Scenario: A declared title made of signs

- **WHEN** the unrestricted owner looks up "!!!", and a collection with a declared title index stores it
- **THEN** the lookup returns the row, as it does without the index of names

#### Scenario: A title is looked up right after its save

- **WHEN** a row was just saved in a collection with a declared title index, and the index of names has not read it yet
- **THEN** the lookup returns the row with its declared details

#### Scenario: A title whose form without the article is shared

- **WHEN** six rows hold "Long Night", one row holds "The Long Night", and the owner looks up "The Long Night"
- **THEN** the reply returns that one row, and names the shared value with a count of seven, which includes it, and the filter that lists the seven

#### Scenario: Some rows hold the title without its article

- **WHEN** one row holds "The Lantern's Hour", another holds "Lantern's Hour", and the owner looks up "the lanterns hour"
- **THEN** the reply returns both, the row with the whole title first

#### Scenario: The exact spelling fills the page

- **WHEN** exact matches fill the page
- **THEN** the lookup seeks other forms of the title only if needed to establish that there is a continuation, and stops at the first other match

#### Scenario: Many rows hold the value

- **WHEN** more than five rows hold the value in a field that is neither key nor declared title
- **THEN** the reply names the collection, the field and the count, and the filter that lists the rows

#### Scenario: Two rows differ only in a list in their natural key

- **WHEN** two matching rows have the same title and scalar key values, and one key lists a different set of markings
- **THEN** the matches show their stored lists as distinct identifying details

#### Scenario: The caller lists or queries Records without an exact title

- **WHEN** the caller omits the exact title
- **THEN** the existing catalogue and named-collection queries keep their normal behavior

#### Scenario: A lookup supplies filters or sorting

- **WHEN** a caller combines an exact title with arguments outside title mode
- **THEN** the reply names the conflicting arguments for the caller to remove

### Requirement: Exact-title lookup reports admitted coverage

The lookup SHALL prove collection-wide row admission before seeking titles, independently of current rows or holds. Coverage SHALL distinguish complete, partial and unavailable reads of visible native Records collections. Not fully checked are those stored as files, for the owner those outside the current name index, for others those without a readable declaration. A reply that no retry can change SHALL name the change that would. Ownership intake SHALL be bounded before manifests are read.

#### Scenario: A visible collection has mixed row access

- **WHEN** a visible title-declared collection needs row-specific admission and another is eligible
- **THEN** the reply returns matches from the eligible collection and reports partial coverage

#### Scenario: A visible collection is not set up for title lookup

- **WHEN** a visible native Records collection has no title declaration, and the index of row names does not answer for this caller
- **THEN** the reply reports partial coverage and the number of collections not set up, or, when no collection is set up, names the declaration that would set one up

#### Scenario: The index of names is behind in a declared collection

- **WHEN** the unrestricted owner looks up "the lanterns hour", the declared index holds "The Lantern's Hour", and the index of names has not read the last commit
- **THEN** the reply reports partial coverage, says that the title can still be stored, and advises to try again

#### Scenario: A collection cannot supply its matches

- **WHEN** a match cannot be verified, or a matching row or shared-value filter exceeds the reply bound
- **THEN** the lookup answers from other collections, names up to three affected collections with the direct search that can still find the row and counts the others, and carries the omission through its continuation

#### Scenario: A collection has a damaged projection

- **WHEN** the store cannot read the projection of one collection
- **THEN** the lookup answers from other collections and counts it as not fully checked, and when it found nothing names it for a direct search, which gives the error of the store

#### Scenario: The index of names is damaged

- **WHEN** a lookup of the unrestricted owner meets a damaged page of the index of names
- **THEN** the same request answers from the declared title indexes and reports the rest as not fully checked, and after one pass the index is whole again

#### Scenario: The named collection does not exist or is withheld

- **WHEN** the caller names a collection that it cannot see as a native Records collection
- **THEN** the lookup refuses with the same not-found answer for both cases

#### Scenario: A collection or title field is withheld

- **WHEN** a withheld collection or an unreadable title could otherwise supply a match
- **THEN** matches, order, limits and provenance reflect only the values the caller may read

#### Scenario: No searched collection has a matching title

- **WHEN** the lookup returns zero matches
- **THEN** coverage shows whether the requested scope was fully checked, partly checked, or unavailable, and a partly checked scope is worded as a title that can still be stored, never as one that is absent

#### Scenario: The canonical ownership catalogue exceeds the bound

- **WHEN** the bounded identifier read finds more collections than it can certify
- **THEN** the lookup returns unavailable without loading the manifest bodies or releasing matches
