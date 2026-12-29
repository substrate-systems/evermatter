## ADDED Requirements

### Requirement: A Short Category Search Names Near Categories
When an exact search through `options.categories`, where the complete list runs, has a `total` below three, its reply SHALL add `near_categories`: at most five entries, each with `category`, `count` and `why`, and its first line SHALL name them with their counts. A search with a `total` of three or more SHALL carry no `near_categories`, and its reply SHALL be unchanged. A restricted caller SHALL get no `near_categories`.

#### Scenario: A search with enough matches is unchanged
- **WHEN** an exact category search finds four matches
- **THEN** its reply carries no `near_categories` and is byte for byte the reply before this change

#### Scenario: A restricted caller gets no counts
- **WHEN** a restricted caller's category search finds no match
- **THEN** its reply carries no `near_categories`

### Requirement: Near Category Counts Fall Within The Request
A near category's `count` SHALL be the store count of the units the same request, with its filters, scope and caller, would match for that category, one per candidate. Where the store cannot count the request exactly, as with query text, `count` SHALL be null and the first line SHALL say so. A zero count SHALL be left out. An asked category SHALL NOT be a near category.

#### Scenario: A project-scoped search promises only its own lines
- **WHEN** `aim` has 12 statements in the vault, 2 of them in project `shop`, and a search for `goal` scoped to `shop` finds nothing
- **THEN** `near_categories` names `aim` with count 2

#### Scenario: A search with query text gets names without counts
- **WHEN** a search for `goal` with the query text `statement` finds nothing
- **THEN** `near_categories` names the candidates with `count` null, and the first line says they were not counted

### Requirement: Near Categories Come From The Categories Statements Carry
Candidates SHALL be categories that current statements carry, registered or not, read from the store's units within the caller's released parents and without the graph. A heading SHALL NOT count as a category unless the registry registers it.

#### Scenario: A heading label no search can name is not a candidate
- **WHEN** a page holds a dated log heading whose label the category parser refuses
- **THEN** that label is never a near category and never in `categories_in_use`, and the search does not fail

#### Scenario: A scaffold heading is not a candidate
- **WHEN** every note keeps its statements under `## Observations`, an index page has `## Counts`, and a search for `goal` finds nothing
- **THEN** neither `observations` nor `counts` is a near category or in `categories_in_use`

#### Scenario: A first search after a start names near categories
- **WHEN** a fresh process's first search for `goal` finds nothing in a vault whose graph is not built
- **THEN** its reply names the near categories with their counts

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
Near categories SHALL be counted on a clock of at most 1.5 seconds, ending the delivery reserve before the request's deadline, bound where no budget is. When it runs out, counted entries SHALL keep their counts, the rest SHALL carry `count` null, and diagnostics SHALL say they were skipped for time. The list of categories in use MAY be cached per store revision, and a cache SHALL NOT change the entries.

#### Scenario: A clock that runs out before any count leaves the field out
- **WHEN** less than the delivery reserve and a stage reserve is left when the counts would start
- **THEN** the reply carries the search results without `near_categories`, and its diagnostics say they were skipped for time

#### Scenario: A clock that runs out part way keeps what it counted
- **WHEN** the clock runs out after the first candidate is counted
- **THEN** that entry keeps its count, the others carry `count` null, and the first line says they were not counted

### Requirement: An Agent Can List The Categories In Use
`search_memory` SHALL accept `list_categories: true` in `options` and count the 64 most used categories in use, or the named ones, within the request, as near categories are counted. `categories_in_use` SHALL list each counted category by count then key, without zero counts, with `categories_beyond_pool` and `categories_not_counted`, null when unknown. Query text, `more` or over 64 named categories SHALL be refused with `INVALID_ARGUMENT`.

#### Scenario: The list stays within the project
- **WHEN** an owner asks `list_categories` scoped to project `shop` with no other filter, where 9 `goal` and 2 `aim` statements sit
- **THEN** the count runs through the complete list, and `categories_in_use` holds `goal` 9 then `aim` 2, and no category used only outside `shop`

#### Scenario: The list says what it did not count
- **WHEN** an owner asks `list_categories` in a vault with more categories in use than the 64 it counts
- **THEN** `categories_beyond_pool` holds how many it did not count, and the first line says to name them in `categories` to count them

#### Scenario: Text has no true count
- **WHEN** a request sets `list_categories` and the query text `oven`
- **THEN** it is refused with `INVALID_ARGUMENT`, naming the query text to leave out

#### Scenario: The list does not page
- **WHEN** a request sets `list_categories` and a `more` value
- **THEN** it is refused with `INVALID_ARGUMENT`, saying that the list has no further page and to name less used categories in `categories` instead

### Requirement: The Category List Follows The Complete List's Rules
The list of categories in use SHALL be served only where the complete list runs; elsewhere the reply SHALL carry no counts and its first line SHALL say why. It SHALL keep to the clock of near categories, and the same request with no write between SHALL give the same bytes.

#### Scenario: A restricted caller gets no counts
- **WHEN** a restricted caller sets `list_categories`
- **THEN** the reply carries no `categories_in_use`, and its first line says that the list is not available to this caller

#### Scenario: The time runs out before the counts finish
- **WHEN** the clock runs out after the first candidate of three is counted
- **THEN** `categories_in_use` holds that candidate, `categories_not_counted` holds 2, the first line says 2 more were not counted, and the diagnostics say the count was skipped for time
