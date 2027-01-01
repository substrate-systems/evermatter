## REMOVED Requirements

### Requirement: Compiled and Evidence writes may return one advisory Records routing hint

**Reason**: It let shared words alone suggest a collection, and words cannot say that a page belongs.

**Migration**: The requirements below keep the advisory's fields, its limits, its capture method and its dispositions. A collection that relied on shared words declares `claims.match`.

## ADDED Requirements

### Requirement: A saved page suggests a collection only by the collection's declaration

When a compiled note or an Evidence artifact commits, the system SHALL compare the page with the `claims.match` of every routing-target collection that the caller may read. A collection that declares none SHALL NOT be suggested, whatever words the page shares with it. A collection whose whole declaration holds SHALL win as `strong`, with its sorted `matched_predicates`. Of several, the one with the most predicates wins, then the one that shares more claim words, and a tie SHALL stay silent.

#### Scenario: A preserved artifact names its collection
- **WHEN** an Evidence artifact tagged `example-platform` is preserved, and exactly one collection declares `match: {tags: [example-platform]}`
- **THEN** the write commits unchanged, and the compact response carries one `records_routing` advisory that names that collection

#### Scenario: A failure note routes by declared membership
- **WHEN** a compiled note with `type: failure` and `projects: [example-product]` is written and exactly one collection declares `match: {type: [failure], project: [example-product]}`
- **THEN** the advisory names that collection with strength `strong` and its matched predicates, even when no word is shared

#### Scenario: Shared words alone name no collection
- **WHEN** a note about a parcel shares its title words and tags with the declared words and the row values of a collection that declares no `match`
- **THEN** the response contains no `records_routing` key

#### Scenario: Ties and misses stay silent
- **WHEN** two whole declarations hold equally on a page, or no declaration holds in whole or in part
- **THEN** the response contains no `records_routing` key

#### Scenario: The narrower declaration wins
- **WHEN** a failure note satisfies one collection declaring `type` and `project` and another declaring only `type` that shares more words with it
- **THEN** the advisory names the collection holding two predicates, and two collections holding as many predicates with equal coverage stay silent

### Requirement: A page's facets decide a declaration

The facets of a saved page SHALL be its `type`, its categories, its projects (`project` and `projects`) and its tags. Categories SHALL include those of the page's units. A tag on a unit SHALL NOT count. An Evidence artifact's facets SHALL be those that its sidecar carries. A declared key holds when the page carries any one of the listed values. The layer type `source` satisfies a declaration that lists it, and otherwise SHALL count as no type.

#### Scenario: A declared layer type holds
- **WHEN** an Evidence artifact with the sidecar `type: source` and the tag `tide-table` is preserved, and a collection declares `match: {type: [source], tags: [tide-table]}`
- **THEN** the advisory names that collection with strength `strong` and both matched predicates

#### Scenario: A unit's category satisfies a declared category
- **WHEN** one unit of a note has the category `lamp-reading`, and a collection declares `match: {category: [lamp-reading]}`
- **THEN** the advisory names that collection with strength `strong`

#### Scenario: Another product's note does not reach this product's collection
- **WHEN** a note with `type: failure` and `project: gadget` is written, and a collection that declares `match: {type: [failure], project: [widget]}` claims its words
- **THEN** no advisory names that collection

### Requirement: A declaration held in part suggests only for a silent page

When no whole declaration holds, a collection SHALL be a candidate when the page holds at least one declared key, carries no value for every other declared key, and its title, tags, unit tags and an artifact's description share the minimum number of words with the declared claims. Words of row values SHALL NOT count. The candidate with the most keys held wins, then the one that shares more claim words, and a tie is silent. The route SHALL be `moderate` and SHALL carry no `matched_predicates`.

#### Scenario: A note that lost its project may still belong
- **WHEN** a note with `type: failure` and no project shares two declared words with a collection that declares `match: {type: [failure], project: [widget]}`
- **THEN** the advisory names that collection with strength `moderate`

#### Scenario: A page that states another value does not belong
- **WHEN** a note with `project: lighthouse` and the category `decision` shares declared words with a collection that declares `match: {project: [lighthouse], category: [lamp-reading]}`
- **THEN** no advisory names that collection

#### Scenario: A row's values do not support a part
- **WHEN** a note with `type: failure` and no project shares two words with the rows of a collection that declares `type` and `project`, and none with its declared claims
- **THEN** no advisory names that collection

### Requirement: The suggestion is one bounded advisory

A successful write SHALL carry at most one `records_routing` advisory, as a bounded top-level field of the default compact response. It SHALL hold the collection's manifest path and title, at most six sorted matched words, the names of its natural-key fields, and a `strength` of `strong` or `moderate`. It SHALL NOT hold a numeric confidence. When nothing qualifies, the field SHALL be absent, not null.

#### Scenario: A compiled note's advisory has the same shape as an artifact's
- **WHEN** a compiled note satisfies exactly one collection's declaration
- **THEN** the response carries the same fields as for an Evidence artifact

### Requirement: The suggestion never changes the write

The advisory SHALL NOT alter `status`, `mutated`, `path`, `warnings_count`, the mutation's identity or its replay. A failure to compute it SHALL cost the caller the advisory and never the write. The runtime SHALL NOT append a record because of it. It SHALL name no page except a manifest that the caller may read, and that manifest's capture method page when the caller may read it.

#### Scenario: A withheld collection is never named
- **WHEN** the only covering collection is withheld from the caller
- **THEN** the response contains no `records_routing` key and the write is unchanged

#### Scenario: Advisory failure leaves the write committed
- **WHEN** the routing computation raises
- **THEN** the mutation remains committed with its existing terminal and no `records_routing`, warning or error is produced

### Requirement: A suggested collection names its capture method

When the suggested collection declares `capture.method` and the caller may read that page, the advisory SHALL carry `method` with a bounded `title` and a `read_ref`. Otherwise `method` SHALL be absent, and a missing page and a withheld page SHALL look the same. A failure to resolve the method SHALL cost only the method. An instruction to act or to ask SHALL tell the agent to read `method.read_ref` and to follow it when it acts.

#### Scenario: A routed collection names its capture method
- **WHEN** a note routes, `strong` or `moderate`, to a collection whose manifest declares `capture.method` naming a page the caller may read
- **THEN** the advisory carries `method` with that page's title, without link markup, and a `read_ref` the caller can read
- **AND** a `file`, `append_occurrence` or `ask` instruction tells the agent to read `method.read_ref` and follow it when it acts, while a `hold` instruction does not

#### Scenario: An unresolved or withheld method costs only the method
- **WHEN** the declared page does not exist, or exists and is withheld from the caller
- **THEN** the advisory has the same collection, strength and disposition as without a declaration, carries no `method`, and does not differ between the two cases

#### Scenario: A malformed method is dropped whole
- **WHEN** the advisory carries a `method` with an unknown key, an empty or oversized title or reference, or a non-mapping value
- **THEN** the compact terminal carries no `records_routing` and the write is unchanged

### Requirement: Only a whole declaration carries a disposition

A route that carries `matched_predicates` SHALL carry a disposition that the effective capture prominence chooses, whatever the page's type or category. A route without `matched_predicates` SHALL carry none.

#### Scenario: Maximal prominence files a declared route
- **WHEN** a route with `matched_predicates` commits at effective capture prominence `maximal`
- **THEN** the compact advisory carries `disposition: file`, an instruction to perform it without asking, and a `record_memory` append payload for the named collection whose item is filled from the note where the manifest's fields map and cites the note in `sources`; performing that payload through `record_memory` succeeds under ordinary governance

#### Scenario: Balanced prominence asks once
- **WHEN** the same route commits at `balanced`
- **THEN** the advisory carries `disposition: ask` and one precomposed yes/no question without system vocabulary, and a later write of the same signal version carries `disposition: hold` and no question

#### Scenario: Light and off hold
- **WHEN** the route commits at `light` or `off`
- **THEN** the advisory carries `disposition: hold` with no payload and no question, and the observation remains in the review surfaces

#### Scenario: A recurrence appends an occurrence
- **WHEN** the observation matches an existing item of the same collection by natural-key value or by a bounded symptom overlap
- **THEN** the disposition is `append_occurrence` carrying a complete `record_memory` update, with the item's key, its sources extended by the note and both hash guards, not a new item; performing that payload exactly as returned adds the occurrence

#### Scenario: Editing a filed note does not act again
- **WHEN** a note that a record already cites, or whose entry the owner dismissed or snoozed, is edited
- **THEN** the advisory carries no `file`, `append_occurrence` or `ask` disposition, and no item citing the note is proposed as its recurrence; an edited note whose entry is still open and untriaged keeps its disposition

#### Scenario: An oversized disposition costs only itself
- **WHEN** the question or payload a disposition would carry exceeds the compact terminal's bounds
- **THEN** the advisory is delivered without a disposition, and nothing is recorded as asked

#### Scenario: A moderate route keeps the plain advisory
- **WHEN** a failure note reaches a collection by a part of its declaration, at any prominence
- **THEN** the advisory carries no disposition

#### Scenario: A declared route acts whatever the note's type
- **WHEN** a note of a type no failure vocabulary names fully satisfies a collection's `match` and commits at `maximal`
- **THEN** the advisory carries `disposition: file` and the ready `record_memory` payload for that collection, and the same note at `balanced` carries `disposition: ask`

#### Scenario: A malformed disposition is dropped whole
- **WHEN** the advisory carries an unknown disposition, a payload for another collection or action, an oversized payload or question, or an unknown key
- **THEN** the compact terminal carries no `records_routing` and the write is unchanged
