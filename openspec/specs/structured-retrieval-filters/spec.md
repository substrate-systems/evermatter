# structured-retrieval-filters Specification

## Purpose
Accept the governed unit metadata `unit.verdict` as a closed string filter field and `unit.check_by` as a typed date field, so ordered comparisons answer due-by questions and non-date operands are rejected.

## Requirements

### Requirement: Governed Unit Metadata Is Filterable
The structured-filter field registry SHALL accept `unit.verdict` as a closed string field and `unit.check_by` as a closed typed-date field. Both SHALL be evaluated against the same parsed semantic unit as the other `unit.*` fields, and a filter that names a `unit.*` field that the namespaced filter contract does not list SHALL still be rejected as unknown. `unit.verdict` operands SHALL be canonicalized by trimming and casefolding, and SHALL be rejected when they are not strings for the exact and collection operators.

#### Scenario: A verdict predicate compiles and matches
- **WHEN** a filter expression contains `{"unit.verdict": {"$eq": "Refuted"}}`
- **THEN** the plan compiles, carries a unit predicate, and matches a unit whose verdict is `refuted`

#### Scenario: A verdict predicate excludes other verdicts
- **WHEN** the same expression is evaluated against a unit whose verdict is `confirmed`
- **THEN** the unit does not match

#### Scenario: An absent verdict is distinguishable
- **WHEN** a filter expression contains `{"unit.verdict": {"$exists": false}}`
- **THEN** a unit carrying no verdict metadata row matches and a unit carrying one does not

#### Scenario: An unknown unit field stays rejected
- **WHEN** a filter expression names `unit.confidence`
- **THEN** compilation raises an unknown-filter-field error

### Requirement: Check By Answers Due-By Questions As A Typed Date
`unit.check_by` SHALL be typed as a date so ordered comparisons are available, SHALL reject a non-date operand, and SHALL reject `$contains`, matching the existing typed-date field contract. The evaluated runtime value SHALL be a real date rather than the raw authored string, so an ordered comparison against a date operand is decidable.

#### Scenario: A due-by query selects overdue predictions
- **WHEN** a filter expression contains `{"unit.check_by": {"$lte": "2026-11-01"}}`
- **THEN** a unit whose check-by date is `2026-10-01` matches and a unit whose check-by date is `2026-12-01` does not

#### Scenario: A non-date operand is refused
- **WHEN** a filter expression contains `{"unit.check_by": {"$eq": "soon"}}`
- **THEN** compilation raises an invalid-filter-value error

#### Scenario: Substring comparison is refused on the typed date field
- **WHEN** a filter expression contains `{"unit.check_by": {"$contains": "2026"}}`
- **THEN** compilation raises an invalid-filter-operator error

### Requirement: Namespaced Page And Unit Filter Contract
Recall SHALL accept a `filters` JSON object over explicit page and unit namespaces. Reserved page system fields SHALL use fixed names such as `page.status`, `page.project`, `page.updated`, and `page.file_type`. Arbitrary frontmatter SHALL use `page.frontmatter:/<RFC-6901-pointer>` with standard `~0`/`~1` escaping. Pointers SHALL traverse runtime mappings only; arrays SHALL be terminal scalar collections, and encountering an array before exhausting the pointer SHALL make that candidate a nonmatch. Numeric pointer segments SHALL remain valid mapping keys when the runtime value is a mapping. Mappings MAY be traversed or tested for existence but MUST NOT be equality-compared. `unit.<field>` SHALL be restricted to `category`, `category_key`, `kind`, `tags`, `context`, `form`, `verdict`, `check_by`, and `dimension`. Unit results SHALL evaluate the complete expression against one parent/unit pair. Page results SHALL evaluate it existentially over one child unit at a time, with a missing-unit sentinel for page-only branches, so separate units cannot jointly satisfy one expression. A page-only expression SHALL preserve page-level `auto` behavior; any `unit.*` predicate SHALL make `result_level="auto"` resolve to unit level.

#### Scenario: Nested page metadata is filterable
- **WHEN** recall uses `{"page.frontmatter:/priority":{"$gte":3}}`
- **THEN** only pages whose numeric frontmatter priority is at least three are eligible

#### Scenario: Frontmatter keys are unambiguous
- **WHEN** a nested or literal-slash frontmatter key is addressed through an escaped RFC 6901 pointer
- **THEN** the compiler resolves exactly that key and does not reinterpret it as a system field or different nesting

#### Scenario: Pointer traversal is runtime-type deterministic
- **WHEN** `/foo/0` encounters mapping key `"0"` on one page and an array at `foo` on another
- **THEN** the mapping candidate resolves normally, the array candidate is a nonmatch, and no corpus-dependent compile-time interpretation occurs

#### Scenario: Unit predicate changes automatic result level
- **WHEN** recall omits `result_level` and uses `{"unit.category":{"$eq":"rule"}}`
- **THEN** `auto` returns rule units with their parent citations

#### Scenario: Page mode requires one fully matching unit
- **WHEN** page-level recall filters a unit category and unit tag together
- **THEN** a parent is eligible only when the same semantic unit satisfies both predicates

#### Scenario: Page-only OR branch matches a page without units
- **WHEN** a page with no units satisfies the page side of an OR expression whose other side is a unit predicate
- **THEN** the page result may match through the page branch without fabricating a child unit

### Requirement: Typed Bounded Operators And Logic
Leaf predicates SHALL support `$eq`, `$ne`, `$in`, `$all`, `$contains`, `$exists`, `$gt`, `$gte`, `$lt`, `$lte`, and inclusive `$between`; multiple operators on one field SHALL combine with AND. `$eq`/`$ne` SHALL accept scalar or null operands and compare only scalar/null fields with exact type identity. A runtime array or mapping SHALL be a nonmatch for `$eq`/`$ne`; using those operators on a reserved/unit field known to be an array SHALL be a validation error. `$in` SHALL mean scalar membership or scalar-array overlap, `$contains` SHALL mean exact scalar-array membership or substring for an explicitly string-valued field, and `$all` SHALL require every requested scalar in the terminal array; operand order and duplicates SHALL NOT affect these array results. `$in`, `$all`, `$and`, and `$or` arrays SHALL be non-empty, `$between` SHALL contain exactly two ordered values, and `$not` SHALL contain exactly one expression. Ordered comparison SHALL accept only scalar numbers, ISO dates, or timezone-qualified RFC 3339 date-times of the same resolved type; date-times SHALL normalize to UTC and date/date-time types SHALL NOT mix. Every comparison against a missing field or incompatible runtime type, including `$ne`, SHALL be false except `$exists:false`; logical `$not` SHALL remain the true complement. `$and`, `$or`, and `$not` SHALL compose expressions with a maximum nesting depth of four and a maximum of 32 leaf predicates. The encoded `filters` JSON and both structurally normalized and alias-resolved combined filter plans, including compiled shortcuts, SHALL each be at most 16 KiB; each RFC 6901 pointer SHALL be at most 512 UTF-8 bytes and 16 decoded segments; each string operand or shortcut value SHALL be at most 1,024 Unicode code points and 4,096 UTF-8 bytes; each `$in`/`$all` operand and shortcut list SHALL contain at most 64 scalar values and all scalar collection plus shortcut values together at most 256 values; numeric operands SHALL be finite JSON numbers with at most 64 encoded characters. Raw counts SHALL apply before deduplication or alias resolution. Values SHALL NOT be silently coerced, and regex, SQL, scripts, or unknown operators SHALL be rejected. Raw/structural validation and resource limits SHALL run before alias resolution; resolved-size validation SHALL run before backend access or candidate generation.

#### Scenario: Logical composition is deterministic
- **WHEN** a filter combines active status with an OR of two project keys
- **THEN** the normalized expression preserves that grouping and returns only active pages in either project

#### Scenario: Between is inclusive and typed
- **WHEN** recall filters `page.updated` with `{"$between":["2026-01-01","2026-01-31"]}`
- **THEN** both boundary dates are eligible and a non-date value produces a validation error

#### Scenario: Array operators remain distinct
- **WHEN** one page has tags `["auth", "oauth"]`
- **THEN** `$contains:"auth"` and `$all:["auth","oauth"]` match, while `$all:["auth","billing"]` does not

#### Scenario: Scalar equality does not overload array membership
- **WHEN** a heterogeneous frontmatter field is scalar on one page and a scalar array on another and the filter uses `$eq`
- **THEN** exact scalar/null equality is evaluated on the scalar page, the array page is a nonmatch, and callers use `$contains`, `$all`, or `$in` for arrays

#### Scenario: Complexity limits fail before retrieval
- **WHEN** a caller submits a fifth nested logical level or more than 32 leaf predicates
- **THEN** recall fails with a bounded-filter validation code and performs no candidate search

#### Scenario: One leaf cannot hide an unbounded operand
- **WHEN** a filter exceeds the byte, pointer, string, collection, total-value, or numeric limit while remaining under 32 leaves
- **THEN** recall rejects it before alias resolution or candidate work and `explain=true` never echoes the oversized payload

#### Scenario: Missing differs from not-equal
- **WHEN** one page omits `owner`, another has `owner: null`, and another has `owner: sam`
- **THEN** `$ne:"sam"` matches none of those three because missing and null are not same-type unequal strings, `$exists:false` matches only the missing value, and `$eq:null` matches only explicit null

### Requirement: Shortcuts Compile Into The Same Filter Plan
Existing recall shortcuts for types, projects, tags, speakers, file types, dates, categories, and kinds SHALL retain their documented behavior and compile into the same normalized filter plan as `filters`. Every shortcut list and value SHALL obey the same per-list, per-value, combined-value, raw-count-before-deduplication, and normalized-plan bounds as generic collection operands. Values within a shortcut list SHALL remain ORed; independent shortcuts, the generic expression, and query text SHALL combine with AND. Registry category aliases SHALL resolve before comparison. Supplying an empty text query with any valid shortcut or generic filter SHALL perform filtered-most-recent retrieval.

#### Scenario: Shortcut and generic filter intersect
- **WHEN** recall supplies `projects=["alpha"]` and `{"page.status":{"$eq":"active"}}`
- **THEN** only active pages in project alpha are eligible

#### Scenario: Filter-only retrieval needs no dummy query
- **WHEN** query text is empty and the filter selects `page.status="active"`
- **THEN** matching pages are returned in the documented filtered-most-recent order

#### Scenario: Category alias is resolved consistently
- **WHEN** a saved category alias maps `configuration` to `config` and a filter asks for `unit.category="configuration"`
- **THEN** the normalized plan records the resolution and selects canonical `config` units without changing their authored category keys

#### Scenario: Shortcut list cannot bypass resource bounds
- **WHEN** a project, tag, speaker, file-type, category, kind, type, or date shortcut exceeds its list/value limit or pushes the combined plan over its total limit
- **THEN** recall rejects it before alias resolution or candidate work under the same bounded-filter error contract

### Requirement: Invalid Filters Fail Closed And Identically
The filter compiler SHALL validate namespace, RFC 6901 pointer, reserved field, operator, value arity, and resolved value type before candidate generation. Errors SHALL identify the JSON path, stable code, expected shape/type, and remediation. Missing frontmatter values SHALL differ from explicit null and SHALL be testable through `$exists`. Reserved page/unit fields SHALL reuse existing shortcut canonicalization/case semantics; arbitrary frontmatter strings SHALL compare exactly after YAML parsing. Access scope and excluded-subtree policy SHALL apply before caller filters and MUST NOT be weakened by them. Every retrieval backend and facade SHALL consume the same normalized typed filter AST; an unsupported backend capability MUST fail or use a proven equivalent post-filter before ranking and MUST NOT silently broaden results. The file-mode exception is a `unit.dimension` condition with a family member: that reader SHALL check it on the ranked hits after the limit, the result SHALL say that the check ran only on the best matches and that more may exist, and no unit outside the dimension SHALL be returned. Canonical-store catalogue plans SHALL evaluate family membership before ranking and retain the original Boolean expression; this file-mode exception SHALL NOT apply to them.

#### Scenario: Misspelled field does not look like an empty result
- **WHEN** a caller uses the unknown closed unit field `unit.categry`
- **THEN** recall returns an invalid-filter-field error pointing to that path rather than zero hits

#### Scenario: Missing and null remain distinct
- **WHEN** one page omits `owner` and another declares `owner: null`
- **THEN** `$exists:false` matches only the missing field while `$eq:null` matches only the explicit null

#### Scenario: Backend parity is enforced
- **WHEN** the same structured filter runs through lexical, vector, hybrid, graph-enriched, SQLite, and any optional search backend
- **THEN** every lane starts from the same eligible identity set and no backend returns a filtered-out candidate
- **AND** when a served reader checks a `unit.dimension` condition on its ranked hits, every lane starts from the eligible set without that condition, the check applies to every lane's hits alike, and the result says that it ran only on the best matches

#### Scenario: Heterogeneous scalar and array fields stay backend-identical
- **WHEN** equivalent `$eq`, `$in`, `$contains`, and `$all` predicates run over a field that is scalar, array, null, missing, or a mapping on different pages
- **THEN** every backend applies the same exact-type, terminal-array, and nonmatch rules

#### Scenario: Numeric mapping key is not mistaken for array traversal
- **WHEN** the same RFC 6901 pointer segment `0` follows a mapping in one candidate and an array in another
- **THEN** every backend resolves the mapping key and treats continued array traversal as a nonmatch

#### Scenario: Filter cannot bypass excluded scope
- **WHEN** an expression names metadata present only in an excluded subtree
- **THEN** no excluded identity becomes eligible or visible through hits, counts, explanations, or errors

### Requirement: A withheld field reads as missing in every filter

When a field is withheld from the caller for a page, every structured filter SHALL evaluate that field as missing for that page. This includes reserved fields, generic frontmatter-pointer filters and `$exists`. The withholding SHALL be decided per page before the filter is evaluated. A filter on a withheld field SHALL NOT change the result count, the ranking or the error that the caller sees, compared with the same page lacking the field.

#### Scenario: A pointer filter on a withheld position

- **WHEN** a caller who may not read a photo's original filters on that photo's position through a frontmatter pointer with `$exists: true`
- **THEN** the photo does not match
- **AND** the same filter with `$exists: false` matches it

#### Scenario: A lone complement of a withheld position on the managed route

- **WHEN** a caller who may not read a photo's original sends a managed route a filter whose only position test is a complement, such as `$not` over a position range, with no exact bound beside it
- **THEN** the route refuses it with the typed `UNSUPPORTED_FILTER_FIELD` refusal that it gives any shape that no maintained index can evaluate exactly
- **AND** the refusal follows from the filter and the caller alone, so every page gets the same refusal and it reveals nothing about any photo
- **AND** the in-memory evaluation of the same filter still reads the withheld position as missing

### Requirement: The source of a capture date is a filter field

`page.capture_date_source` SHALL be a reserved, indexed scalar page field valued with a `capture-date-sources` key. It SHALL take the equality and membership operators and read as missing for a page with no capture date. For an image or video sidecar with no recorded date it SHALL read as the fallback key beside the derived `page.capture_date`. The in-memory evaluator and the index SHALL derive both from one view of the page.

#### Scenario: Keeping evidence dates only

- **WHEN** a search filters `{"page.capture_date_source": {"$in": ["camera-exif", "matched-original", "file-name"]}}`
- **THEN** a photo whose date is the fallback day is not eligible

#### Scenario: An older index

- **WHEN** a date filter runs against an older store catalogue during its owner pass
- **THEN** a search that can still use the catalogue includes a notice that its rows may reflect the earlier schema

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

### Requirement: Project filters use page membership

The filter `page.project` and the project shortcut SHALL use the project membership rule in `governance-kernel` for direct and indexed reads.
The existence operator SHALL test whether the page declares either field, even when the fields name no projects.
A filter operand for `page.project` SHALL be read by the trim rule that reads the page's names, so a padded operand matches a page that names the project.

#### Scenario: An indexed page declares several projects

- **WHEN** a page declares `project: [alpha, beta]` and `projects: [gamma]`
- **THEN** filtering for any of the three names finds the page in direct and indexed reads

#### Scenario: A padded operand

- **WHEN** a filter names `" alpha "` for `page.project` and a page declares `project: alpha`
- **THEN** the page matches

#### Scenario: An explicit empty declaration

- **WHEN** a page declares `project: []`
- **THEN** its project field exists and matches no project name
- **AND** a page with neither field fails the same existence test

### Requirement: A project filter refuses only while the membership rule is behind

A project-filtered search on a store-mode vault SHALL refuse as warming only while the stored page admission generation differs from the current one.
A parser pass alone SHALL leave it answering through the pass, with the same caveat as any other search.

#### Scenario: A refresh stops between matching pages

- **WHEN** a project-only search runs while the stored admission generation differs from the current one, with matching pages on both sides of the cursor
- **THEN** the search refuses as warming and returns no partial answer
- **AND** after the refresh the same search returns both pages

#### Scenario: A parser pass runs and the membership rule is unchanged

- **WHEN** a project-filtered search runs during a parser pass whose stored admission generation is current
- **THEN** the search answers and does not refuse as warming

### Requirement: A project-filtered search names the matches its filter left out

A search with a non-empty query and a project filter SHALL, on its first page and outside deep search, add a sentence to its `notice` that counts the matches the same request finds by keyword among pages that declare no project, and says to search without the project filter to see them. With no such match, the notice SHALL be unchanged. A request with no query SHALL get no such sentence.

#### Scenario: Session revisions declare no project

- **WHEN** a keyword search for a word, limited to a project, finds two of the project's pages
- **AND** three more pages that declare no project match the same word
- **THEN** the notice says that 3 more matches belong to no project and to search without the project filter to see them

#### Scenario: A listing without a query

- **WHEN** a request with no query lists a project's pages
- **THEN** its notice carries no such sentence

### Requirement: The unfiled-match count says how sure it is

The count SHALL read as exact only for a keyword-mode request whose count is under its limit, and SHALL otherwise read "At least N". A caller from whom a source is withheld, and a request whose count could not run, SHALL be told only that more matches may belong to no project, with no count.

#### Scenario: The count reaches the limit

- **WHEN** the pages that declare no project match at least as many times as the request's limit
- **THEN** the notice says that at least that many more matches belong to no project

#### Scenario: A restricted caller gets no count

- **WHEN** a caller from whom sources are withheld runs a project-filtered search with a query
- **THEN** the notice says only that more matches may belong to no project

### Requirement: Category Filters Match Any Of A Unit's Categories
A filter on `unit.category` or `unit.category_key` SHALL be evaluated over every category of the unit, each as a string. `$eq` and `$in` SHALL match when any category matches, and `$ne` SHALL match when no category equals the operand. `$contains` SHALL keep its substring meaning and match when any category contains the operand. The fields SHALL keep their operator set, so `$all` stays refused, and a filter SHALL give the same result as before for a unit with one category.

#### Scenario: A category filter matches a second category
- **WHEN** recall uses `{"unit.category":{"$eq":"constraint"}}` and a unit carries `[requirement, constraint]`
- **THEN** the unit matches

#### Scenario: Not-equal excludes a unit that has the category anywhere
- **WHEN** recall uses `{"unit.category":{"$ne":"constraint"}}` against the same unit
- **THEN** the unit does not match

#### Scenario: Contains stays a substring test
- **WHEN** recall uses `{"unit.category":{"$contains":"decision"}}` and one unit carries `[design_decision]`
- **THEN** that unit matches, as it did before units could carry several categories
