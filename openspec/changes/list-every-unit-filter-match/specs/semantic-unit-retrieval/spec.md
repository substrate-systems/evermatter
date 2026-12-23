## ADDED Requirements

### Requirement: An Exact Unit Filter Search Lists Every Match

An owner's `search_memory` search whose hits are units through a complete exact category, kind or unit filter plan, with an empty query or in keyword mode, SHALL give a complete list: the reply SHALL carry `total` and `total_exact`, and, while more matches follow, `continuation` and `next_action`. Every match SHALL be reachable page after page, past 100, with at most 100 hits on a page and no unit on two pages of one walk.

#### Scenario: A cut first page says how many match in all

- **WHEN** 172 units match an exact category filter with an empty query and `limit=25`
- **THEN** the reply holds the 25 newest units, the same as the search without a complete list
- **AND** `total` is 172, `continuation` is present, and `next_action` names `more`

#### Scenario: Every match is fetched past 100

- **WHEN** 230 units match and the agent follows each reply's `continuation` with `limit=100`
- **THEN** it receives 100, 100 and 30 units, each once, in the search's order
- **AND** each continued page carries `offset`, the number of matches before it
- **AND** the last page has no `continuation` and `total_exact` true

#### Scenario: An unchecked count says so

- **WHEN** the first page's read stopped before the end of the list
- **THEN** `total` is the catalogue's count of candidates, never fewer than the matches, and `total_exact` is false
- **AND** `total_exact` is true once a page has checked every remaining candidate and the memory did not change during the walk

### Requirement: A Unit List's First Line Is An Outcome

The `user_summary` of a complete list SHALL be a sentence the agent can repeat to the user: "Found N matches." when the page holds them all, "Found S of T matches." on a cut first page, and "Showing matches A to B of T." on a continued page, where T reads "up to T" while `total_exact` is false. The call for the next page SHALL be in `next_action`, not in `user_summary`: a move with state `more_results` and tool `search_memory`, shaped like every other move.

#### Scenario: The count is in the first line and the call is not

- **WHEN** a cut first page of 172 unchecked candidates is returned with `limit=25`
- **THEN** `user_summary` is "Found 25 of up to 172 matches."
- **AND** only `next_action` mentions `more`: its `state` is `more_results`, its `tool` is `search_memory` and its `say` names the continuation

### Requirement: Ranked And Restricted Unit Searches Get No Count

A hybrid or vector search, a restricted caller, a governed projected search, the `find` tool, and a search with a relation, person or dimension check or a dimension grouping on its hits SHALL get no `total` or `total_exact` and no unit list `continuation`. An owner's hybrid or vector `search_memory` search with none of those checks SHALL page as a ranked search, as the change `page-through-search-results` specifies; the others keep their reply.

#### Scenario: A ranked search gives no count

- **WHEN** an owner searches an exact category filter with a query in hybrid or vector mode, and the page is full
- **THEN** the reply carries no `total` or `total_exact`
- **AND** it says "more may match" and carries a ranked page's `continuation`, whose next page repeats no hit of the first

#### Scenario: A guest gets no count

- **WHEN** a caller that may be withheld pages runs an exact category search
- **THEN** the reply carries no `total` or `continuation`

### Requirement: A Unit List Continues Only Its Own Search

A `more` value SHALL continue only the search that returned it. A value from a search with other query, filters, categories, kinds, scope, mode or limit SHALL be refused with `INVALID_CONTINUATION`, and its remediation SHALL say to send the same arguments as the first call. A value that `search_memory` did not return, including a malformed, deeply nested or oversized one, SHALL be refused with `INVALID_CONTINUATION` saying so, and SHALL NOT raise any other error.

#### Scenario: A value from another search is refused

- **WHEN** a `continuation` of a `goal` search is sent with a `rule` filter
- **THEN** the search is refused with `INVALID_CONTINUATION`, saying to send the same arguments as the first call

#### Scenario: A crafted value is refused cleanly

- **WHEN** `more` holds a value whose payload is deeply nested JSON or inflates past its bound
- **THEN** the search is refused with `INVALID_CONTINUATION` saying the value is not one `search_memory` returned

### Requirement: A Continued Unit List Says When The Memory Changed

A continued page SHALL start after the last unit shown. When the memory changed since the first page of the walk, the reply SHALL carry `list_changed: true`, `user_summary` SHALL say that a match saved or edited since then may be missing, and `next_action` SHALL say to search again without `more`: inside the `more_results` move while a `continuation` follows, else as a move with state `list_changed`.

#### Scenario: A save between pages is said, not hidden

- **WHEN** a page of the list moves to the top of the order after the first page was returned, and the agent sends that page's `continuation`
- **THEN** the next page starts after the last unit shown and repeats none
- **AND** the reply carries `list_changed: true` and says that a match saved or edited since then may be missing
- **AND** a last page with no `continuation` carries the move `list_changed`, which says to search again without `more` to include it
