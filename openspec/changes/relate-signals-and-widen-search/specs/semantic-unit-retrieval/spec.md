## ADDED Requirements

### Requirement: Category Search Is Exact Unless Widened
A category search SHALL stay exact, as "Exact Category And Kind Filtering" states, unless the request sets `widen_categories`. A request without `widen_categories` SHALL get the reply it got before category ties existed, except for the near categories of a short search.

#### Scenario: A tie does not change an exact search
- **WHEN** `aim` is tied as related to `goal` and a search asks `categories=["goal"]` without `widen_categories`, finding five `goal` units
- **THEN** no `aim` unit is returned and the reply is byte for byte the reply without the tie

### Requirement: A Widened Category Search Runs Once Over The Expanded Categories
`search_memory` SHALL accept `widen_categories: true` in `options`. With it, the categories of `options.categories` SHALL be expanded through the category ties before the search plan is built, and the search SHALL run once over the expanded set. `widen_categories` without `options.categories` SHALL be refused with `INVALID_ARGUMENT`, naming both fixes: put the categories in `options.categories`, or leave out `widen_categories`. A `unit.category` clause in `filters` SHALL NOT be expanded.

#### Scenario: One search covers the expanded set
- **WHEN** `menu_direction` is a kind of `direction` and a search asks `categories=["direction"]` with `widen_categories`
- **THEN** units in `direction` and `menu_direction` are eligible, and the plan runs one candidate read

#### Scenario: Widening needs the categories option
- **WHEN** a search sets `widen_categories` and gives categories only as `{"unit.category":{"$eq":"goal"}}` in `filters`
- **THEN** it is refused with `INVALID_ARGUMENT` naming `options.categories`, and no search runs

### Requirement: A Tie Adds Categories By Its Direction And Reach
A `directed` and `transitive` tie SHALL add every category that reaches an asked category by following such ties from narrower to broader, to any depth, and SHALL NOT add a broader category. A `symmetric` and `one_step` tie SHALL add each category that one such tie joins to an asked category. A category added through one tie SHALL NOT bring further categories through another.

#### Scenario: A narrower kind is added to any depth
- **WHEN** `menu_direction` is a kind of `direction`, `seasonal_menu` is a kind of `menu_direction`, and a widened search asks for `direction`
- **THEN** units in `direction`, `menu_direction` and `seasonal_menu` are eligible

#### Scenario: A broader kind is not added
- **WHEN** the same ties hold and a widened search asks for `menu_direction`
- **THEN** `seasonal_menu` units are eligible and `direction` units are not

#### Scenario: Related is one step
- **WHEN** `goal` is related to `vision`, `vision` is related to `mission`, and `bakery_vision` is a kind of `vision`
- **THEN** a widened search for `goal` adds `vision` and neither `mission` nor `bakery_vision`

### Requirement: The Other Two Tie Kind Shapes Are Defined
A `directed` and `one_step` tie SHALL add its narrower end only. A `symmetric` and `transitive` tie SHALL add the connected component of the asked category. No shipped tie kind uses either shape.

#### Scenario: A one-step directed tie stops after one step
- **WHEN** a vault tie kind `variant_of` is `directed` and `one_step`, `rye_loaf` is a variant of `loaf`, and `dark_rye` is a variant of `rye_loaf`
- **THEN** a widened search for `loaf` adds `rye_loaf` and not `dark_rye`

### Requirement: The Widened Set Is Bounded And Safe Against Cycles
Tie endpoints SHALL resolve through the category aliases. The walk over ties SHALL end on a cycle. The expanded set SHALL hold at most 64 categories, asked ones first and then added ones by depth and key, and a cut SHALL be said in the reply.

#### Scenario: A cycle ends the walk
- **WHEN** `a` is a kind of `b` and `b` is a kind of `a`
- **THEN** a widened search for `a` adds `b` once and terminates

#### Scenario: A large expansion is cut and said
- **WHEN** 80 categories are kinds of `goal` and a widened search asks for `goal`
- **THEN** the search runs over 64 categories and its first line says that some tied categories were left out

### Requirement: Widened Results Rank Exact Hits Before Related Hits
In a widened search, a unit SHALL be in the exact tier when any of its categories is an asked category, and in the related tier otherwise. The final order SHALL be the exact tier, then the related tier, each in the order the request would have without widening. A related hit SHALL NOT take a page slot while an exact hit remains.

#### Scenario: Related hits never push exact hits off a page
- **WHEN** a widened search for `goal` has 3 exact and 200 related matches and `limit` is 2
- **THEN** the first page holds two exact hits, and the second page holds the third exact hit before any related hit

#### Scenario: Each tier keeps the ranked order
- **WHEN** a widened search has the text `oven` and matches in both tiers
- **THEN** exact hits appear in their ranked order, then related hits in their ranked order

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
- **THEN** the second page carries `list_changed` and says that a match may repeat or be missing

### Requirement: A Widened Reply Counts Each Tier
A widened reply SHALL add `tiers` with the `exact` and `related` counts, whose sum is `total`, and its first line SHALL state both counts.

#### Scenario: The first line counts both tiers
- **WHEN** a widened search with `limit` 15 finds 12 exact and 5 related matches
- **THEN** the reply carries `total` 17, `tiers` `{"exact": 12, "related": 5}` and a continuation, and its first line says "Found 15 of 17 matches: 12 exact, 5 related."

### Requirement: A More Value Continues Only Its Own Kind Of Search
A widened `more` value SHALL carry the tier of the last unit shown, and an exact `more` value SHALL keep its bytes. The request digest SHALL include `widen_categories`, so a `more` value SHALL NOT continue a search that differs in it.

#### Scenario: An exact more value does not continue a widened search
- **WHEN** a widened search is sent with the `more` value of the same search without `widen_categories`
- **THEN** it is refused with `INVALID_CONTINUATION`, naming the arguments to keep the same

#### Scenario: An exact more value is unchanged
- **WHEN** an exact category search returns a continuation
- **THEN** the continuation is byte for byte the one the same search returned before this change

### Requirement: A Widened Request Is Served Exactly Where Widening Cannot Run
Where the complete list does not run, for a restricted caller, the governed projected path, a page search, a relation, person or dimension check on the hits, or a grouping, a widened request SHALL run as an exact search. Its first line SHALL say in one plain clause that related categories were not added and why. A restricted caller SHALL NOT be served a tie.

#### Scenario: A relation check keeps the search exact
- **WHEN** a widened search for `goal` also checks the relation `supports`
- **THEN** it returns exact `goal` hits with no `related_reason`, and its first line says related categories were not added because of the relation check

### Requirement: A Short Category Search Names Near Categories
When a search through `options.categories`, where the complete list runs, has a `total` below three, its reply SHALL add `near_categories`: at most five entries, each with `category`, `count` and `why`. Its first line SHALL name them with their counts and, when an entry comes from a tie, SHALL say to search again with `widen_categories`. A search with a `total` of three or more SHALL carry no `near_categories`, and its reply SHALL be unchanged. A restricted caller SHALL get no `near_categories`.

#### Scenario: A search with enough matches is unchanged
- **WHEN** an exact category search finds four matches
- **THEN** its reply carries no `near_categories` and is byte for byte the reply before this change

#### Scenario: A restricted caller gets no counts
- **WHEN** a restricted caller's category search finds no match
- **THEN** its reply carries no `near_categories`

### Requirement: Near Categories Come From Statements In Use
A near category SHALL be a category that current statements carry, counted by one grouped count over the existing unit rows, across every category of each unit, for current parents only. No stored row SHALL be added. An asked or already searched category SHALL NOT be a near category, and neither SHALL a category that no current statement carries.

#### Scenario: A registered word nobody uses is not suggested
- **WHEN** the vault registers `ambition` but no current statement carries it, and an exact search for `goal` finds nothing
- **THEN** `near_categories` does not name `ambition`

### Requirement: A Near Category Says How It Is Near
A candidate SHALL be near through, in this order: a category tie that would add it, with `why` the tie kind's label and the asked category; a close spelling (a fixed similarity floor, or a whole underscore-separated part shared with the asked key), with `why` "spelled like" and the asked category; or a close meaning, with `why` "close in meaning to" and the asked category. A candidate reached in several ways SHALL keep the first. Entries SHALL sort by source, count descending, then key.

#### Scenario: A missing word names the words in use
- **WHEN** a vault has 12 `aim` statements, 3 `shop_goal` statements and no `goal` statement, `aim` is related to `goal`, and an exact search asks for `goal`
- **THEN** the reply carries `near_categories` with `aim`, count 12, why "related to goal", then `shop_goal`, count 3, why "spelled like goal"
- **AND** the first line names both with their counts and says to search again with `widen_categories`

### Requirement: Meaning Closeness Uses Only A Loaded Model
The meaning source of near categories SHALL run only when an embedding encoder is already loaded in the serving process. It SHALL NOT load a model, wait for one, or call a paid model, and SHALL embed at most 64 uncached words per request.

#### Scenario: No model is loaded for a hint
- **WHEN** embeddings are disabled and a short category search runs
- **THEN** no model is loaded and `near_categories` holds tie and spelling entries only
