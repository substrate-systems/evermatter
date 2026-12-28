## MODIFIED Requirements

### Requirement: Limited Exact Unit Recall Bounds Parent Work

For an empty-query semantic-unit request with a finite limit and a complete exact category/kind plan that needs no structured post-filter, the system SHALL read candidates in stable catalog order through a leading prefix bounded by a function of the limit, apply access policy and selected-parent validation, and open a number of parents independent of matching-category cardinality while leading candidates are eligible. A continued page of a complete list SHALL take the same bounded prefix after its cursor's catalog key.

#### Scenario: Broad category opens only a bounded leading window

- **WHEN** at least 128 current accessible semantic units share one exact category, the normalized query is empty, and `limit=3`
- **THEN** the three newest units are returned in the established deterministic order
- **AND** no more than eight candidate parents are validated or hydrated
- **AND** no Markdown scope walk occurs

#### Scenario: A continued page opens only a bounded window after its cursor

- **WHEN** a complete list of a broad exact category continues from a `more` value deep in the list
- **THEN** the page's units are the ones that follow the cursor in the established order
- **AND** the parents opened are bounded by the page size, not by the units before the cursor or the category's size

#### Scenario: Inaccessible leading candidates do not false-empty

- **WHEN** the newest exact category candidates are excluded by canonical access policy and a later candidate is accessible
- **AND** an ordinary catalog writer deletes or reorders a leading row between prefix reads
- **THEN** ordered retrieval recomputes a complete expanded prefix until the accessible candidate is returned or the catalog is exhausted
- **AND** excluded content is never returned

#### Scenario: Expansion recomputes the prefix instead of paging by offset

- **WHEN** canonical checks reject leading candidates of a bounded prefix
- **THEN** the prefix grows geometrically and is read again whole, never through a moving offset across separate catalog transactions
- **AND** the read stops after the requested number of eligible hits or at catalog exhaustion
- **AND** catalog readiness, exact DNF correlation, scope and final ordering are unchanged

#### Scenario: Page post-filter remains correctness-first

- **WHEN** an exact category seed is combined with a page predicate and more than one bounded window of newer candidates fails that predicate
- **THEN** the system evaluates candidates beyond those windows before applying the result limit
- **AND** it returns the first canonically eligible result rather than an empty list

#### Scenario: Incomplete catalog never becomes an authoritative empty result

- **WHEN** a limited exact unit request encounters a stale, transient, unsupported, or fatal catalog outcome
- **THEN** it preserves the typed incomplete exact-recall behavior
- **AND** it does not return or cache an authoritative empty hit list

## ADDED Requirements

### Requirement: A Complete Unit List Counts Without Opening Parents

The total of a complete list read through the bounded exact unit read SHALL come from one count statement over the same candidate predicate and the caller's released parents, inside the same transaction as the page's rows. It SHALL open no parent, and its cost SHALL NOT include interpreting or validating any candidate.

#### Scenario: The count opens no parent

- **WHEN** a complete list of a broad exact category returns its first page
- **THEN** the total is counted in the catalogue on the page's snapshot
- **AND** the parents opened are only those of the page's bounded prefix
