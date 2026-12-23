## ADDED Requirements

### Requirement: A Short Category Search Names Near Categories
When a search through `options.categories`, where the complete list runs, has a `total` below three, its reply SHALL add `near_categories`: at most five entries, each with `category`, `count` and `why`, and its first line SHALL name them with their counts. A search with a `total` of three or more SHALL carry no `near_categories`, and its reply SHALL be unchanged. A restricted caller SHALL get no `near_categories`.

#### Scenario: A search with enough matches is unchanged
- **WHEN** an exact category search finds four matches
- **THEN** its reply carries no `near_categories` and is byte for byte the reply before this change

#### Scenario: A restricted caller gets no counts
- **WHEN** a restricted caller's category search finds no match
- **THEN** its reply carries no `near_categories`

### Requirement: Near Category Counts Fall Within The Request
A near category's `count` SHALL be the number of units that the same request, with the same filters, scope and caller, would match for that category. An entry whose count is zero SHALL be left out. Candidates SHALL be categories that current statements carry, registered or not. An asked category SHALL NOT be a near category.

#### Scenario: A project-scoped search promises only its own lines
- **WHEN** `aim` has 12 statements in the vault, 2 of them in project `shop`, and a search for `goal` scoped to `shop` finds nothing
- **THEN** `near_categories` names `aim` with count 2

#### Scenario: A registered word nobody uses is not suggested
- **WHEN** the vault registers `ambition` but no current statement carries it, and a search for `goal` finds nothing
- **THEN** `near_categories` does not name `ambition`

### Requirement: Near Categories Follow Fixed Rules
A candidate SHALL be near by close spelling, with `why` "spelled like" and the asked category, or else by use, with `why` "often used". Close spelling SHALL mean a shared whole underscore-separated part of at least three characters, or an edit distance in code points of at most 1 when the shorter key has at most five characters and at most 2 otherwise. Entries SHALL sort by source, count descending, then key. No model SHALL be used.

#### Scenario: Spelling comes before use
- **WHEN** a vault has 12 `aim` statements, 3 `shop_goal` statements and no `goal` statement, and an exact search asks for `goal`
- **THEN** `near_categories` holds `shop_goal`, count 3, why "spelled like goal", then `aim`, count 12, why "often used"

#### Scenario: The same request gives the same entries
- **WHEN** the same short search runs twice with no write between, on a warm and on a cold process, and both finish within the request's time budget
- **THEN** both replies carry the same `near_categories`, byte for byte

### Requirement: Near Categories Stay Within The Request's Time
Near categories SHALL be computed within the request's remaining time budget. When the budget runs out first, the reply SHALL carry no `near_categories` and its diagnostics part SHALL say that they were skipped for time. The list of categories in use MAY be cached per store revision, and a cache SHALL NOT change the entries.

#### Scenario: A slow count leaves the field out
- **WHEN** the request's time budget runs out before the counts finish
- **THEN** the reply carries the search results without `near_categories`, and its diagnostics say they were skipped for time
