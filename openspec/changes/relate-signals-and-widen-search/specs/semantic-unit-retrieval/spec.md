## ADDED Requirements

### Requirement: Category Search Is Exact Unless Widened
A category search SHALL stay exact, as "Exact Category And Kind Filtering" states, unless the request sets `widen_categories`. A request without `widen_categories`, or with `widen_categories: false`, SHALL get the reply it got before category ties existed, and `false` SHALL NOT enter the request digest.

#### Scenario: A tie does not change an exact search
- **WHEN** `aim` is tied as related to `goal` and a search asks `categories=["goal"]` without `widen_categories`, finding five `goal` units
- **THEN** no `aim` unit is returned and the reply is byte for byte the reply without the tie

#### Scenario: Widen set to false is an exact search
- **WHEN** an exact category search is sent with `widen_categories: false`
- **THEN** its reply and its continuation are byte for byte those of the same search without the option

### Requirement: A Widened Category Search Runs Once Over The Expanded Categories
`search_memory` SHALL accept `widen_categories: true` in `options`. With it, the categories of `options.categories` SHALL be expanded through the accepted category ties before the search plan is built, and the search SHALL run once over the expanded set. `widen_categories` without `options.categories` SHALL be refused with `INVALID_ARGUMENT`, naming both fixes. A `unit.category` clause in `filters` SHALL NOT be expanded.

#### Scenario: One search covers the expanded set
- **WHEN** `menu_direction` is a kind of `direction` and a search asks `categories=["direction"]` with `widen_categories`
- **THEN** units in `direction` and `menu_direction` are eligible, and the plan runs one candidate read

#### Scenario: Widening needs the categories option
- **WHEN** a search sets `widen_categories` and gives categories only as `{"unit.category":{"$eq":"goal"}}` in `filters`
- **THEN** it is refused with `INVALID_ARGUMENT` naming `options.categories`, and no search runs

### Requirement: A Tie Adds Categories By Its Direction And Reach
A `directed` and `transitive` tie SHALL add every category that reaches an asked category by following such ties from narrower to broader, to any depth, and SHALL NOT add a broader category. A `symmetric` and `one_step` tie SHALL add each category that one such tie joins to an asked category. A category added through a tie SHALL NOT bring further categories through a tie of another tie kind.

#### Scenario: A narrower kind is added to any depth
- **WHEN** `menu_direction` is a kind of `direction`, `seasonal_menu` is a kind of `menu_direction`, and a widened search asks for `direction`
- **THEN** units in `direction`, `menu_direction` and `seasonal_menu` are eligible

#### Scenario: A broader kind is not added
- **WHEN** the same ties hold and a widened search asks for `menu_direction`
- **THEN** `seasonal_menu` units are eligible and `direction` units are not

#### Scenario: Related is one step
- **WHEN** `goal` is related to `vision`, `vision` is related to `mission`, and `bakery_vision` is a kind of `vision`
- **THEN** a widened search for `goal` adds `vision` and neither `mission` nor `bakery_vision`

### Requirement: The Widened Set Is Bounded And Safe Against Cycles
Tie endpoints SHALL resolve through the category aliases. The walk over ties SHALL end on a cycle. The expanded set SHALL keep every asked category, however many are asked, and SHALL add tied categories by depth and key only while it holds fewer than 64 categories. Only added categories SHALL be cut, and a cut SHALL be said in the reply.

#### Scenario: A cycle ends the walk
- **WHEN** `a` is a kind of `b` and `b` is a kind of `a`
- **THEN** a widened search for `a` adds `b` once and terminates

#### Scenario: A large expansion is cut and said
- **WHEN** 80 categories are kinds of `goal` and a widened search asks for `goal`
- **THEN** the search runs over 64 categories and its first line says that some tied categories were left out

#### Scenario: Asked categories are never cut
- **WHEN** a widened search asks for 70 categories that have ties
- **THEN** it runs over the 70 asked categories, adds none, and its first line says that the tied categories were left out

### Requirement: Widened Results Rank Exact Hits Before Related Hits
In a widened search, a unit SHALL be in the exact tier when any of its categories is an asked category, and in the related tier otherwise. The final order SHALL be the exact tier, then the related tier, each in the order the request would have without widening. A related hit SHALL NOT take a page slot while an exact hit remains.

#### Scenario: Related hits never push exact hits off a page
- **WHEN** a widened search for `goal` has 3 exact and 200 related matches and `limit` is 2
- **THEN** the first page holds two exact hits, and the second page holds the third exact hit before any related hit

#### Scenario: Each tier keeps the order of its own exact search
- **WHEN** a widened search in keyword mode has the text `oven` and matches in both tiers
- **THEN** exact hits appear in the order of the exact search for the asked categories, then related hits in the order of the exact search for the added categories

### Requirement: A Related Hit Says Why It Was Added
Each related hit SHALL carry `related_reason`: the label of the tie kind that added its category, followed by the asked category it was added for. An exact hit SHALL carry no `related_reason`.

#### Scenario: A kind-of hit names the asked category
- **WHEN** a widened search for `direction` returns a `menu_direction` unit
- **THEN** that hit carries `related_reason` "a kind of direction"

#### Scenario: A related hit names the asked category
- **WHEN** a widened search for `goal` returns a `vision` unit through a `related` tie
- **THEN** that hit carries `related_reason` "related to goal"

### Requirement: A Widened Search Keeps The Complete List
Where the complete list of a unit filter search runs, a widened search SHALL keep it: `total` SHALL count both tiers, pages SHALL continue past 100 through `more`, and a changed list SHALL be said as for an exact search. The tier SHALL be part of the widened order, so a unit that moves between tiers changes the list.

#### Scenario: A widened list pages past 100
- **WHEN** a widened search finds 40 exact and 130 related matches with `limit` 100
- **THEN** the first page carries `total` 170 and a continuation, and the next page shows matches 101 to 170

#### Scenario: A tie saved between pages is said
- **WHEN** a tie is saved between the first and second page of a widened search and adds matches
- **THEN** the second page carries `list_changed` and says that a match saved or edited since the first page may be missing

### Requirement: A Widened Reply Counts Each Tier
A widened reply SHALL add `tiers` with the `exact` and `related` counts, whose sum is `total`, and its first line SHALL state both counts.

#### Scenario: The first line counts both tiers
- **WHEN** a widened search with `limit` 15 finds 12 exact and 5 related matches
- **THEN** the reply carries `total` 17, `tiers` `{"exact": 12, "related": 5}` and a continuation, and its first line says "Found 15 of 17 matches: 12 exact, 5 related."

### Requirement: A More Value Continues Only Its Own Kind Of Search
A widened `more` value SHALL carry the tier of the last unit shown, and an exact `more` value SHALL keep its bytes. The request digest SHALL include `widen_categories` only when it is true, so a `more` value SHALL NOT continue a search that differs in it.

#### Scenario: An exact more value does not continue a widened search
- **WHEN** a widened search is sent with the `more` value of the same search without `widen_categories`
- **THEN** it is refused with `INVALID_CONTINUATION`, naming the arguments to keep the same

#### Scenario: An exact more value is unchanged
- **WHEN** an exact category search returns a continuation
- **THEN** the continuation is byte for byte the one the same search returned before this change

### Requirement: A Widened Request Is Served Exactly Where Widening Cannot Run
For a restricted caller, the projected path, a query in any mode but keyword or its next page, a page search, a relation, person or dimension check, or a grouping, a widened request SHALL run once as an exact search, decided before it runs. Its first line SHALL say in one clause that related categories were not added and why. A restricted caller SHALL NOT be served a tie.

#### Scenario: A relation check keeps the search exact
- **WHEN** a widened search for `goal` also checks the relation `supports`
- **THEN** it returns exact `goal` hits with no `related_reason`, and its first line says related categories were not added because of the relation check

#### Scenario: A search ranked by its text stays exact
- **WHEN** a widened search for `goal` has the text `oven` in hybrid mode
- **THEN** it runs one exact search, returns exact `goal` hits with no `related_reason`, and its first line says related categories were not added because a search ranked by its text has no complete list, and to set mode to keyword to add them

### Requirement: A Tie Comes First Among Near Categories
Where near categories are served, which is only on an exact search, a category that an accepted tie would add to an asked category SHALL be a near category before any spelling or use entry, and a proposed tie SHALL add none,, with `why` the tie kind's label and the asked category, and the first line SHALL then say to search again with `widen_categories`.

#### Scenario: A related word is named first
- **WHEN** `aim` is related to `goal`, a vault has 12 `aim` and 3 `shop_goal` statements and no `goal` statement, and an exact search asks for `goal`
- **THEN** `near_categories` holds `aim`, why "related to goal", before `shop_goal`, and the first line says to search again with `widen_categories`

### Requirement: A Widened Search Names No Near Categories
A widened search SHALL return no `near_categories`, whatever its total, because its ties already add the tied categories; near categories SHALL be served only on an exact search.

#### Scenario: A short widened search names none
- **WHEN** a widened search for `goal` returns 1 match
- **THEN** the reply carries no `near_categories` and its first line names no nearby category

### Requirement: A Category List Is Never Widened
A request that names `options.categories` and sets both `widen_categories` and `list_categories` SHALL be refused with INVALID_ARGUMENT before any search runs (without `options.categories`, the refusal that `widen_categories` needs categories comes first), and the refusal SHALL name both fixes: leave out `widen_categories`, or leave out `list_categories` to search the tied categories too.

#### Scenario: Both options are refused
- **WHEN** a request names `goal` in `options.categories` and sets `widen_categories` true and `list_categories` true
- **THEN** it is refused with INVALID_ARGUMENT naming both fixes, and no search runs
