## MODIFIED Requirements

### Requirement: Units Filter By Epistemic Dimension
The structured-filter field registry SHALL accept `unit.dimension` as a closed field that takes a dimension key or a label in any language, with `$eq` for belonging to a dimension, `$in` for belonging to one of several, and `$ne` for not belonging to one. It SHALL reject every other operator and every operand that is not a string. A name that no dimension entry holds SHALL be rejected with the keys that exist. Membership SHALL come from the one membership rule of the dimension registry, so a dimension that a vault adds is filterable with no code change. A unit SHALL be an end of each edge that its own relation row starts and of each edge whose anchored link ends at it. An edge that starts or ends at a whole page, such as one written in frontmatter, in a page's relations section or as a link with no anchor, SHALL make every unit of that page an end. A dimension whose membership depends on typed edges SHALL read those edges in one graph read for the units it tests, SHALL admit an edge only when the caller may read both of its pages, and SHALL raise the typed warming outcome while the graph is missing or stale, never an empty answer. A served reader SHALL answer the field without a corpus scan. For a dimension without family members, the index SHALL propose occurrences from member kinds and authored governed-key presence. Selected interpretation SHALL decide actual carried-key membership against the original filter before each lane cap and the final limit. This SHALL hold under Boolean composition, including `$or`, `$not` and `$ne`, and SHALL fill the limit when enough eligible matches exist within the per-pass bound on exact checks defined below. Authored presence SHALL never substitute for a parsed value or become an unsafe complement. Registry edits SHALL require no corpus rebuild. The lexical owner SHALL derive, replace, delete and verify the same neutral row-key projection in file mode and store mode. The file-mode reader SHALL check dimensions with family members on its hits, with one graph read for the hit set. It SHALL accept such a predicate only as a top-level condition of the filter, alone or under a top-level `$and`, and SHALL refuse it under `$or` or `$not` with `UNSUPPORTED_FILTER_FIELD` and a message that says to move it to the top level. Because the limit applies before the check, the result's leading outcome SHALL say when the check dropped hits from a full ranking, and that more units in the dimension may exist.

Canonical-store catalogue plans SHALL propose family candidates through indexed neutral endpoints and authored target dependencies.
They SHALL decide exact membership before every lexical or vector candidate cap and the final limit, including Boolean composition.
The author's admitted registry SHALL determine terminal replacement, family and display behaviour before folding unit or page endpoints.
The original filter SHALL remain authoritative, and the same eligible identities SHALL reach both lanes.
Selected target resolution SHALL use complete zero/one-owner proofs or two admitted ambiguity witnesses, without claiming an exact ambiguity count.
Incomplete proofs or incomplete required owner projections SHALL return the existing typed warming outcome, including under negation.
Proposals consuming no family inputs SHALL NOT wait for that projection.
The normalizer keys and ordinary-body witnesses SHALL remain neutral, maintained by the common lexical and graph owners.
Registry changes SHALL require no corpus rebuild, and an endpoint outside the result's page filter SHALL still count when readable.

A ranked lexical scan into which a query with content pushes a dimension predicate, whether its members are kinds, keys or families, in file mode or store mode, SHALL check each proposed row exactly within a per-pass work bound.
The bound SHALL be eight times the pass's candidate window. The window derives from the requested limit, and it doubles each time the search widens, so each widened pass gets a doubled bound.
Two exact-check paths remain unbounded: a dimension predicate joined under `$and` to a `unit.kind` or `unit.category` seed, which reads every eligible seeded row, and a request without query text, which widens its prefix until it fills the limit.
The bound SHALL count the proposed rows that fail the filter, and the scan SHALL stop when that count reaches it.
For a restricted caller, whose lexical lane ranks by admitted statistics, a unit with several eligible aliases SHALL be checked before scoring, outside the bound.
The vector lane's read of a dimension's newest members SHALL count against the same bound, and SHALL stop at the first page boundary after the bound, so its cost stays within the bound plus one page.
A stop SHALL mark the result as partial coverage, never as a failed search method. The stop SHALL NOT keep the result out of the result cache, a cached result SHALL keep its marker, and the stop SHALL NOT count as a degradation.
Each partial-coverage marker SHALL have its own notice. The marker of this stop SHALL carry the notice that the dimension filter ran on the best matches only, so more matches in it may exist.
A keyword result, which keeps the scan's recency order, SHALL carry that notice when its scan stopped and the result that release keeps holds fewer units than the caller's limit, not counting units of superseded pages when the request prefers active ones. Release SHALL decide this on its final hits, because an active policy or a tombstoned page makes the search fetch more than the caller's limit.
A hybrid result SHALL carry it when its lexical scan stopped and its vector lane did not rank every member, or when its vector lane ranked the newest members and that read stopped.
A vector result SHALL carry it when its vector lane ranked the newest members and that read stopped, or when it fell back to a lexical scan that stopped.

#### Scenario: Stored family members fill the requested limit before ranking
- **WHEN** fewer better-ranked nonmembers than the bound on exact checks precede enough admitted family members in a canonical-store catalogue request
- **THEN** keyword, hybrid and vector results fill the requested limit with exact members
- **AND** nested `$or`, `$not` and `$ne` keep the original predicate before candidate caps

#### Scenario: Author-specific replacement meaning survives a query instance
- **WHEN** two admitted instances define the same extension key under different core parents
- **THEN** stored family filtering and display marks use each author's terminal replacement meaning
- **AND** explicit core-qualified relations and selected fragments retain their unit or page grain

#### Scenario: A withheld title competitor reveals an incoming edge
- **WHEN** withholding one title competitor leaves one ordinary admitted target for an authored incoming relation
- **THEN** indexed dependency lookup discovers that relation and resolves it from stored selected structures
- **AND** family preparation parses no unreturned author page and acquires no complete resolver namespace
- **AND** a retired collection alias supplies no ordinary existing endpoint

#### Scenario: A parser upgrade never becomes an exact empty answer
- **WHEN** stored semantic rows reflect another parser version and a filtered request depends on those rows
- **THEN** the request returns the units of re-derived parents and marks its answer partial, never an exact empty answer or a cached miss
- **AND** a parent whose stored summary predates the running parser contributes no unit (`live-index-freshness`, "A stale parent returns only as a page hit")
- **AND** the existing bounded job restarts older generation cursors and qualifies the parser only after its final full batch
- **AND** raw pages, path lists and complete inbound links remain available while semantic counts remain unknown

#### Scenario: Filtering by a dimension a vault added
- **WHEN** a vault dimension `regulation` has the kinds `constraint` and `requirement` as members, and a request filters units by `{"unit.dimension": {"$eq": "regulation"}}`
- **THEN** the request returns the units of those kinds and no others, with no code change

#### Scenario: A label resolves to its dimension
- **WHEN** a request filters by the label `Regulation` of that dimension
- **THEN** it returns the same units as the key does

#### Scenario: An unknown dimension is refused
- **WHEN** a request filters by a name that no dimension entry holds
- **THEN** the request fails with an invalid-value error that lists the existing dimension keys

#### Scenario: A missing file-mode graph never reads as no edges
- **WHEN** a file-mode request filters by a dimension that has a family member, and the graph sidecar is missing
- **THEN** the request raises the typed warming outcome and returns no hits as an answer

#### Scenario: An edge counts at the unit that carries it
- **WHEN** a page holds three claims and only the first carries a `supersedes` relation row, and a request filters units by `{"unit.dimension": {"$eq": "currency"}}`
- **THEN** the first claim is returned and the other two are not, while every unit of the superseded page is returned, because the row's link names that page with no anchor

#### Scenario: An edge between two units of one page counts
- **WHEN** a decision on a page carries `supersedes: [[#before]]`, which names an earlier decision on the same page
- **THEN** a request filtering by the same dimension returns both decisions

#### Scenario: A served reader rewrites an indexed dimension
- **WHEN** a served request filters by a dimension that has no family member, under `$or` or `$not` or at the top level
- **THEN** the request returns the units the offline reader returns for the same filter, and no corpus scan runs

#### Scenario: Governed-key members fill the requested limit
- **WHEN** fewer better-ranked nonmembers than the bound on exact checks precede enough units with valid member rows, including rows carried by an admitted vault kind
- **THEN** keyword, hybrid and vector retrieval return the requested number of eligible units without a corpus scan
- **AND** authored rows with invalid values consume no lane slot

#### Scenario: A broad dimension ranks its newest members within a bound
- **WHEN** a hybrid or vector request filters by a dimension with more members than the bound, and other units of their pages outrank every member
- **THEN** the vector lane ranks the newest members within that bound and the result fills the requested limit
- **AND** the result carries the partial-coverage notice and no failed search method

#### Scenario: A sparse family bounds its exact checks
- **WHEN** each page of a canonical-store vault holds eight units with the query word and one family member without it, and a request filters by that family's dimension
- **AND** the bound is set to one candidate window, so both corpus sizes exceed it
- **THEN** the request makes the same number of exact checks on 8 pages and on 24 pages, for an owner and for a restricted caller
- **AND** the hybrid result fills its limit with members, and the keyword result is empty, because no member holds the query word
- **AND** both results carry the partial-coverage notice and no failed search method
- **AND** an owner's repeat of a request that asks for no dimension groups is served from the cache with that notice

#### Scenario: One long page cannot hide its members from the vector lane
- **WHEN** one page holds 300 units with the query word before three family members without it, and a hybrid request filters by that family's dimension with a limit of two
- **THEN** the vector lane reads that page's members in one read and the result fills its limit with members
- **AND** the result carries no partial-coverage notice, because the vector lane ranked every member

#### Scenario: A keyword stop that leaves the limit filled carries no notice
- **WHEN** an active policy makes release fetch more than the caller's limit, and a keyword scan filtered by a family's dimension stops after enough members for that limit
- **THEN** the result holds the newest members, as a scan without a bound returns them, and carries no partial-coverage notice
- **AND** when units of superseded pages take places in the released result, the result carries the notice

#### Scenario: A complement keeps an invalid authored row
- **WHEN** a served filter negates a governed-key dimension and an authored member row has no valid selected value
- **THEN** the unit remains eligible through `$not` and `$ne`, as the offline reader decides

#### Scenario: A registry edit changes membership without rebuilding the corpus
- **WHEN** a dimension changes its kinds or keys while the catalogue remains unchanged
- **THEN** the next served filter uses the new membership

#### Scenario: An owner upgrade restarts an older cursor
- **WHEN** a stored rederivation cursor belongs to an older owner generation or records no generation
- **THEN** the new owner pass derives every page from the start before it stamps its generation current
- **AND** an interruption within the same generation resumes after its committed cursor

#### Scenario: Partial row-key upgrades cannot answer exact filters
- **WHEN** a compiled proposal consumes row-key presence and the current owner generation has not finished deriving it
- **THEN** the request returns the existing typed retrieval warming outcome, including for negative and Boolean filters
- **AND** unrelated recall and proposals simplified to kinds alone remain available
- **AND** inbound links already complete for their introduction generation remain available during a later row-key upgrade
- **AND** after the final owner stamp the dependent filter answers exactly

#### Scenario: A file-mode reader checks an edge dimension on its hits
- **WHEN** a served file-mode request filters by a dimension that has a family member, at the top level of the filter
- **THEN** the request returns only the ranked units that belong to the dimension, with one graph read for the hits and no corpus scan
- **AND** when the check dropped units from a full ranking, the reply's leading outcome says that the dimension filter ran only on the best matches, how many of them it kept, and that more may exist, and names no count of the matches the server checked

#### Scenario: A file-mode reader refuses an edge dimension under a logical operator
- **WHEN** a served file-mode request names a dimension that has a family member under `$or` or `$not`
- **THEN** the request is refused with `UNSUPPORTED_FILTER_FIELD`, its message says to move the predicate to the top level of the filter, and no corpus scan runs

#### Scenario: Another partial-coverage marker does not bring the notice of the dimension filter
- **WHEN** a category search without a dimension predicate is marked as partial because one statement has no vector yet
- **THEN** `search_memory` says that some statements could only be matched by their words, and does not name the dimension filter
