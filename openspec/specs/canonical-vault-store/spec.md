# canonical-vault-store Specification

## Purpose

In store mode, the vault's pages, their derived rows and their admission facts live canonically in one collection store rather than in projected files. Governed writes commit that state atomically, and governed reads answer from the store at one snapshot, saying what lags instead of trusting stale or partial derivatives.

## Requirements

### Requirement: A stored page has a scope-set row in its own derived table

In store mode, the derivation of each stored page SHALL write that page's scope set in a derived table that is separate from the page admission facts. The row SHALL hold the path, the page hash, the membership epoch, a state of resolved or unresolved, a reference to a deduplicated set of scope ids. No recall-exclusion value SHALL be stored. A part or a frame SHALL also hold its parent's path and the hash of the parent bytes it read, if any.

#### Scenario: A commit stores the scope set with the page

- **WHEN** a governed write commits a simple page whose scope set under the current policy is non-empty
- **THEN** the derivation stores the page's scope set in the same transaction
- **AND** the scope set equals what the membership evaluation returns for that page's bytes

### Requirement: The scope-set table leaves the page admission facts unchanged

The scope-set tables SHALL be a new owner object. The page admission facts and their version SHALL NOT change. Store-mode rollback SHALL drop the tables with the other store-mode objects.

#### Scenario: An older build ignores the table

- **WHEN** a build from before this change opens a store that holds the table
- **THEN** it treats the newer owner version as current and never reads the table
- **AND** the page admission facts keep serving, so a git revert leaves an ignored table

### Requirement: One membership evaluation computes the scope set

The derivation SHALL compute the scope set with the unchanged membership evaluation: a simple page's row from its own subject, and a part's or frame's row from the evaluation that reads its parent. No copy of a scope's selectors SHALL exist outside it. Unresolved membership SHALL be stored as unresolved, never as empty. The derivation SHALL write no row under a blocked policy, write rows under a conflicted policy and never read the access file.

#### Scenario: A blocked policy writes no row

- **WHEN** a page is derived while the policy is blocked
- **THEN** the store holds no scope-set row for the page
- **AND** no reader reads the missing row as an empty scope set
- **AND** the store queues the page for the scope-set pass, so the pass derives the page once the policy recovers, also when recovery returns an epoch that the pass already finished

#### Scenario: A fail-closed access file changes no row

- **WHEN** a page is derived while the access file is fail-closed
- **THEN** the store holds the row that it holds otherwise
- **AND** the access file's recovery moves no epoch and changes no row

#### Scenario: A conflicted policy keeps its rows

- **WHEN** a synchronisation conflict copy is present and the last good compile serves
- **THEN** the derivation writes rows under the unchanged epoch
- **AND** filtering callers read as before

#### Scenario: A selector change needs no second edit

- **WHEN** a scope selector kind changes behaviour in the membership evaluation
- **THEN** the stored scope sets follow that evaluation after the release's re-derivation pass
- **AND** no SQL, view or reader holds its own copy of the selector

### Requirement: A scope set answers only under its currency proof

A row SHALL answer a request only while its path and hash match the page at the request's snapshot, its epoch equals the request's epoch, which the request takes from the same basis that wrote the rows, over the resolved vault root, its parent hash matches the parent's current hash, and its path is not in the scope-set queue. Under a policy with a sensitivity selector, the further requirement on sensitivity proofs SHALL also hold. A stale row SHALL never answer.

#### Scenario: A parent change re-derives its children

- **WHEN** a commit changes the bytes of a parent that a part or frame inherits scope from
- **THEN** the parent's derivation adds the children's paths to the scope-set queue and queues no derivation intent
- **AND** a filtering caller finds the children absent until the scope-set pass re-derives their rows

#### Scenario: A parent derived again from unchanged bytes keeps its children answering

- **WHEN** a registry, owner or parser pass derives a parent again and the parent's bytes did not change
- **THEN** the parent's derivation adds no child whose row was derived against those bytes to the scope-set queue
- **AND** each child's row answers as it did before the pass

### Requirement: A row under a sensitivity policy also proves its generation

Under a policy with a sensitivity selector, a row SHALL answer only while its sensitivity generation equals the page's published generation and the page lies outside the pending lineage set.

#### Scenario: The terms keep the meaning that the sensitivity change gives them

- **WHEN** a reader applies the proof above
- **THEN** a sensitivity selector is a scope selector over a page's effective sensitivity class, and the published generation is the page's generation in `page_sensitivity`, which rises whenever its effective value changes
- **AND** the pending lineage set holds the pages that a commit marks pending under the requirement "A commit marks affected lineage pending" of the sensitivity propagation change

#### Scenario: A sensitivity publication re-derives the row

- **WHEN** a derivation publication changes a page's effective sensitivity under a policy that selects by sensitivity
- **THEN** the same transaction re-derives that page's row with the new generation
- **AND** no request reads the page's old scope set with its new sensitivity

#### Scenario: A parent's class rises with no byte change

- **WHEN** a derivation publication raises a parent's effective class under a sensitivity policy and the parent's bytes do not change
- **THEN** the same transaction adds the parent's scope children to the scope-set queue
- **AND** a filtering caller finds a part absent until the scope-set pass re-derives its row

### Requirement: The stale route covers only a simple page whose epoch moved

The stale route SHALL apply only to a simple page, one whose admission fact `simple` is 1, whose admission facts are current and whose row fails only the epoch check, under a policy with no sensitivity selector. It SHALL evaluate the stored subject through the membership evaluation and recompute no recall-exclusion flag. It SHALL read no page and run no SQL.

#### Scenario: A policy-document edit starts a background pass

- **WHEN** an edit to a scopes, rules or grants document moves the membership epoch of a store-mode vault
- **THEN** the store thread re-derives every page with no current resolved row in bounded batches, outside the warm-up
- **AND** a simple page takes the stale route and gives the per-path chain's answer, and a part or frame is absent until the pass re-derives it

#### Scenario: A part does not take the stale route

- **WHEN** a part's row fails the epoch check
- **THEN** the stale route does not evaluate the part from its own subject
- **AND** the part is absent until the scope-set pass re-derives its row

#### Scenario: A blocked or unresolved row is retried

- **WHEN** a page was derived under a blocked policy, or holds an unresolved row, or was derived before its parent
- **THEN** the scope-set pass derives it again, an unresolved row on one doubling delay for the vault that stops at ten minutes and resets on a queue entry for any page or an epoch move
- **AND** the page stays absent until a row resolves, and a transient cause does not wait for an edit
- **AND** a cause that does not clear keeps the page absent until the page changes or the epoch moves

#### Scenario: A page with no row by design is visited once for each epoch

- **WHEN** the scope-set pass visits a page that gets no row by design
- **THEN** the pass records the page as visited under the watermark of that epoch
- **AND** the pass does not visit it again until the epoch moves, the page changes, or the parent that a part or frame would inherit from becomes a simple page or is removed

#### Scenario: A part or frame without a row gets one when its parent becomes simple

- **WHEN** a part or frame holds no row because its parent is not a simple page, and a commit makes that parent a simple page
- **THEN** the parent's derivation adds the child's path to the scope-set queue
- **AND** the scope-set pass derives the row that the membership evaluation gives the child

#### Scenario: A page in pending lineage is absent on every route

- **WHEN** a page is in the pending lineage set
- **THEN** it is absent for a filtering caller
- **AND** the stale route never evaluates it

#### Scenario: A grant or tombstone applies without a rebuild

- **WHEN** a caller uses a session grant bound to a path and a fingerprint, presents another purpose or audience, or reads after a tombstone
- **THEN** the next request builds its admitted view with that change and the result follows it
- **AND** no stored row changes and no pass starts

### Requirement: A page without an answering row is a named exception or absent

A page that the stale route does not cover SHALL be a named exception, decided by the per-path chain before the request's first governed statement, or absent for a filtering caller until the store derives its row. A named exception's level SHALL replace any row level for that page. No governed view SHALL release a page that has no current row unless the page is a named exception for the caller.

#### Scenario: Three cases are absent until derived

- **WHEN** a filtering caller reads a page with a pending derivation intent, a page in the pending lineage set, or a part, frame or inheriting page whose row fails its proof
- **THEN** the page is absent until the store derives its row
- **AND** a RAW-marked page is absent for a caller that is not the owner, unless it has RAW authority or a release grant that names the path

#### Scenario: A RAW-marked page has no row

- **WHEN** a page that carries a RAW marking and has no scope parent is derived
- **THEN** the store holds no scope-set row for it
- **AND** a filtering caller sees it only through its named exception, at the exception's level, and never at a row's level

#### Scenario: The named exceptions are the per-path chain's pages

- **WHEN** a filtering caller reads a page that is a named exception
- **THEN** the per-path chain decides it
- **AND** the named exceptions are bridges, paths that an active session grant names, RAW-marked paths for a caller with RAW authority or a release grant that names the path, container children, collection layers, payload trees, frontmatter disagreements, a part or frame whose parent is not a simple page for any reason, any other page whose facts are not simple except a single-level part or frame whose parent is simple, and failed intents. A non-Markdown artifact SHALL be decided by the per-path chain only when a caller names it.

#### Scenario: A page with a pending derivation is absent

- **WHEN** a page's derivation intent is pending at the snapshot and a filtering caller reads
- **THEN** the page is absent until it is derived
- **AND** its absence depends on no other page's state

#### Scenario: A child of a parent that is not simple is an exception

- **WHEN** a part's or frame's parent is not a simple page, for example because it itself inherits scope from another page or is a collection layer
- **THEN** the child has no answering row and is decided by the per-path chain
- **AND** the chain evaluates the parent as it does today

### Requirement: A request builds one admitted view and binds it to each connection

A request SHALL keep one admitted view per caller and purpose. Each view holds filter and blocked states, scope-set and named-exception levels, tombstones, the sensitivity flag and parsed access configuration with its fail-closed state. A blocked policy, unresolved principal or unavailable connector boundary SHALL give a filtering caller no rows.

#### Scenario: A nested read uses its own caller and purpose

- **WHEN** a request reads for another caller or purpose
- **THEN** it uses that view and restores the previous binding when done

#### Scenario: A blocked caller gets no rows

- **WHEN** the policy is blocked, or the principal is unresolved, and a filtering caller reads through a governed view
- **THEN** the view returns no rows
- **AND** the egress sites refuse first, as they do today

### Requirement: Recall exclusion is a function of the admitted view, not a stored value

A reader that filters recall exclusion SHALL call `_excluded_under` through a SQL function, not declared deterministic because its answer follows the request's binding, registered on the bound connection. The function SHALL read the admitted view's access configuration and SHALL memoize its answers for the request. While the access file is fail-closed, it SHALL exclude every path.

#### Scenario: A fail-closed access file excludes every path for the reader that filters recall

- **WHEN** the access file is fail-closed and `find` or embedding reads
- **THEN** the function excludes every path, as the vault refuses today
- **AND** a reader that does not filter recall exclusion is unaffected

#### Scenario: An access-file edit needs no pass

- **WHEN** the access file's excluded tier changes
- **THEN** the next request's function answers from the new configuration
- **AND** no stored row changes and no epoch moves

### Requirement: The snapshot binds the admitted view to each connection

Every place that installs a request scope SHALL bind the admitted view. The snapshot SHALL bind it to every connection that it opens for the request, and unbind it on release. On a connection with no binding, a governed view's predicate SHALL raise an error and SHALL NOT return empty results.

#### Scenario: A detached Records command reads through the governed views

- **WHEN** a detached Records command reads pages and links for a filtering caller
- **THEN** it reads them through the governed views with the caller's admitted view bound
- **AND** a connection that holds no binding fails the statement with an error and returns no row

#### Scenario: A worker thread sees the caller's admitted view

- **WHEN** a reader runs a statement on an inherited-context worker connection of the request
- **THEN** the statement reads the admitted view that the snapshot bound to that connection
- **AND** a connection with no binding fails the statement with an error and returns no row

### Requirement: Governed views filter rows and expose one line of context

Converted store readers SHALL use governed views where no trusted access rule applies. A governed view SHALL expose only identity and metadata. `released_inbound` SHALL expose the link line and `raw_target` if the source reaches the release floor. `named_pages` and `notice_pages` SHALL expose path and level only. An edge SHALL require release of both ends and its author page.

#### Scenario: An overview reports the folders its filtering caller can see

- **WHEN** a filtering caller requests a store overview
- **THEN** folder counts and depth come from folders containing admitted files
- **AND** skipped folders do not disclose names
- **AND** the managed root marker uses admitted pages that the overview walk can count

#### Scenario: A hub reads its admitted owned rows in one statement

- **WHEN** a restricted caller counts links from thousands of owned pages to one page
- **THEN** one statement reads the hub's admitted owned rows through the governed views, with no per-link decision for ordinary owned rows
- **AND** eligible unowned sources and failed intents contribute through their admission decisions
- **AND** the count equals that of the vault without the caller's withheld pages

#### Scenario: An inbound line follows its source page's level

- **WHEN** a restricted caller lists the inbound links of a page, and one source page is named but below the release floor
- **THEN** the list holds no line of that source page and does not count its link
- **AND** each listed link shows its source line, as the inbound list does today

#### Scenario: An inbound link counts as today

- **WHEN** a restricted caller counts inbound links, and one page links the target by a prior path and another by a frontmatter title that differs from the target's basename
- **THEN** the prior-path link counts and the title link does not
- **AND** a link by the target's basename counts only when the basename is unique among released pages

#### Scenario: A container child follows its parent

- **WHEN** a restricted caller reads a child of a container whose parent drops below full disclosure, or whose parent bytes change
- **THEN** the per-path chain does not release the child
- **AND** it is released again only while its bound parent has full disclosure and the bound hash

#### Scenario: An edge needs its author

- **WHEN** a restricted caller reads an edge between two released pages that a withheld page authored
- **THEN** the edge is not released
- **AND** it does not join the two pages in any graph read

### Requirement: The inbound list keeps its reader-side target gate

The target gate of `op_list_inbound_links` SHALL stay a reader-side check. A target that the caller cannot see and a missing target SHALL return the same empty result. A reader of `released_inbound` SHALL apply the target gate first.

#### Scenario: An unseen target lists nothing

- **WHEN** a restricted caller lists the inbound links of a target that it cannot see, or that does not exist
- **THEN** both return the same empty result
- **AND** no source line or `raw_target` of any link is shown

#### Scenario: An eligible unowned inbound source and competitor count

- **WHEN** a released unowned source links to a target that the caller can see
- **THEN** the source contributes its line and count
- **AND** a released unowned page with that basename prevents a false unique match

### Requirement: Link candidates resolve for each view

Each view SHALL resolve links as the wikilink resolver does with that view's visibility. A reader SHALL keep homonym-group re-resolution unless it proves equivalent resolution from ranked store rows. With that proof, the store SHALL record each candidate with its rank, keyed by the link's name key. One released candidate at the lowest rank resolves the link. Several are ambiguous. A link with zero released candidates is unresolved.

#### Scenario: A withheld homonym changes the winner

- **WHEN** a restricted caller reads a link whose first candidate is withheld from that caller
- **THEN** the link resolves among the released candidates in the resolver's order, or is ambiguous or unresolved by the rule above
- **AND** the result equals the resolver run on the vault without the withheld page

#### Scenario: The wikilink resolver can select an unowned root path

- **WHEN** the wikilink resolver's input contains a released unowned exact-path match and a released managed relative-path match
- **AND** no higher-precedence prior claim applies
- **THEN** the resolver returns the released root-path page

#### Scenario: An unresolved link follows the reader's placeholder rule

- **WHEN** no candidate of a link is released to the caller
- **THEN** a reader that reads placeholders gets a placeholder
- **AND** a reader that drops placeholders gets nothing

#### Scenario: A new homonym adds one row

- **WHEN** ranked store rows serve link resolution and a new page shares a name with pages that other pages already link
- **THEN** the store adds one candidate row for that name
- **AND** it does not rewrite the rows of the pages that link the name

### Requirement: The authorizer checks protected reads against approved views

On a guarded request connection, the SQLite authorizer SHALL allow SELECT, READ, FUNCTION, RECURSIVE, TRANSACTION and a closed list of reader PRAGMAs. It SHALL allow `busy_timeout` to set the connection's wait. It SHALL deny every other action. A protected read SHALL use one of the connection's inner governed views or trusted views. The authorizer SHALL record or deny a violation according to the rollout stage. Its rules SHALL NOT depend on the request.

#### Scenario: A cached statement stays valid across requests

- **WHEN** a statement that reads a governed view runs in two requests with different callers
- **THEN** the authorizer allows it in both without a new rule
- **AND** each request's rows follow its own admitted view

#### Scenario: A view name from a CTE is refused

- **WHEN** a statement defines a CTE with the name of a public view and reads a protected table through it
- **THEN** the authorizer refuses the read
- **AND** a recursive walk over the real governed views still works

### Requirement: The authorizer is introduced in stages

CI SHALL run the authorizer in record mode and fail on a protected read outside a governed or trusted view. Production SHALL deny direct reads of a table family only after its last reader has converted. A mapped table SHALL be protected once its readers convert. The authorizer is not a security boundary and does not cover the full-text tables.

#### Scenario: Each batch protects its own tables

- **WHEN** a batch converts the readers of a table family
- **THEN** that batch protects the tables of the family: the page, admission, identity and scope-set tables in batch 2, the unit, relationship, graph, link-candidate and inbound tables in batch 4, and the lexical tables of the store file in batch 5, which also adds each sidecar file that its readers use to the schema-walk check
- **AND** a table that holds no page text and only the builder or the writer reads stays unprotected

#### Scenario: CI fails on a skipped view

- **WHEN** a registered read reads a protected table outside a governed or trusted view
- **THEN** the record-mode run fails and names the read
- **AND** no production behaviour changes before the family is denied

#### Scenario: Write-path existence checks see withheld pages

- **WHEN** a filtering writer creates a case-variant sibling of a withheld page, or writes to a spelling that a withheld page holds
- **THEN** the collision, spelling and folder-steering checks see the withheld page, as they do today
- **AND** the write either lands at that spelling through folder steering, or is refused for a leaf collision
- **AND** the change keeps this existence signal on purpose, because a store must not hold two case variants, and the refusal returns no withheld page's content

#### Scenario: A denied family refuses an unconverted reader

- **WHEN** production denies a table family and a reader of that family still reads it directly
- **THEN** SQLite refuses the statement with an error
- **AND** no row reaches the reader

### Requirement: A schema-walk registry classifies every table of the store file

The guard SHALL cover the vault store database file and no sidecar file. One registry in code SHALL map each table of the store file to governed or trusted views, or exclude it with a reason. A CI schema-walk check SHALL list the tables with `PRAGMA table_list`, let an FTS5 shadow table follow its virtual table, fail on any table with no entry, and decide nothing by column names.

#### Scenario: CI fails on a table with no registry entry

- **WHEN** a migrated store holds a table that the registry does not list, whatever its columns
- **THEN** the schema-walk check fails and names the table
- **AND** a table in a sidecar file that no batch has added is not walked

### Requirement: A sidecar reader takes the page cut

A sidecar file that a batch adds SHALL get its own registry and the same schema-walk check. Its registry SHALL classify each table as cut at a floor or excluded with a reason. A filtering caller's reader of that file SHALL apply the request's page cut instead of an authorizer.

#### Scenario: A sidecar reader cuts withheld pages before it ranks

- **WHEN** a filtering caller's semantic or activation read reaches the embedding sidecar, the working-set index or the context catalogue
- **THEN** the reader applies the request's page cut before any top-k, count or ranking statistic
- **AND** a passage search serves only a caller with whole-namespace content authority, so no caller with a withheld page ranks passages

#### Scenario: A new sidecar table needs a registry entry

- **WHEN** a sidecar file that a batch added holds a table that its registry does not list
- **THEN** the schema-walk check fails and names the table

### Requirement: A restricted request takes one page cut per floor

A filtering caller's store-mode request SHALL decide each stored page by membership in one page cut per floor (D9). A kept cut SHALL serve only while every input it was read from is unchanged. A restricted reader SHALL instead keep its per-path filter, and answer as before this change, while admission rows are behind, when the caller's view withholds every page, or while a writer is bound.

#### Scenario: A kept cut is read again after any input changes

- **WHEN** one input of a kept cut changes, such as a commit, a scope-set pass, a policy edit or another caller term
- **THEN** the next request reads the cut again instead of reusing it

#### Scenario: A stored page costs no release decision of its own

- **WHEN** a filtering caller's `find`, unit lane, activation or listing reads pages that the store holds
- **THEN** no stored page is decided one by one before the terminal postfilter

#### Scenario: A reader keeps its per-path filter in the three fallback cases

- **WHEN** a filtering caller reads while admission rows are behind, or its view withholds every page at once, or a writer is bound
- **THEN** the reader decides each page with its per-path filter and takes no cut
- **AND** its answer equals the answer it gave before this change

### Requirement: A restricted caller reads the generated listings without withheld pages

A filtering caller SHALL read a generated listing without entries that name a withheld page or no page, with counts of released pages only, under the hash of that text (D9).

#### Scenario: A withheld page leaves no trace in a restricted caller's listing

- **WHEN** a restricted caller reads the top index, whose recent activity names a withheld page as inline code, and its Notes counts include withheld pages
- **THEN** the answer holds no entry for the withheld page and counts only released pages
- **AND** it holds no entry that names a folder holding only withheld pages, in backticks or as plain text
- **AND** its hash differs from the stored listing's, so a write that guards on it does not overwrite the stored listing

#### Scenario: A moved page's old name stays out

- **WHEN** a listing entry names a page under a name that no page answers to any more
- **THEN** a restricted caller's listing omits the entry

### Requirement: StoreSnapshot methods read by their use

Governance, builders, writer checks and reads of caller-named paths MAY use trusted views. `children`, `page_paths` and `page_bodies_before` SHALL use trusted views. Shared listings SHALL keep trusted views for writers and builders. Caller-facing trusted reads SHALL filter each page before returning or counting it. A caller-facing listing SHALL read a trusted view and decide each stored page from the caller's `released_pages` cut (task 6.4).

#### Scenario: A listing counts only pages the caller can see

- **WHEN** a filtering caller lists pages or folder counts through `StoreSnapshot`
- **THEN** the listing filters its rows before it counts or returns any page
- **AND** the listing reads a trusted view and decides each stored page from the caller's `released_pages` cut, with no release decision of its own for that page

### Requirement: Limits and cuts depend on no withheld row

A row limit on a governed view SHALL count released rows only. When a time deadline cuts a filtering caller's read, the read SHALL refuse with a retry outcome and serve no partial result. The refusal SHALL tell the caller to retry once, then to narrow the read. The terminal postfilter SHALL keep deciding each path that a result names, and its cost SHALL depend on the result size and not on stored scope sets.

#### Scenario: A limit skips withheld rows

- **WHEN** a restricted caller reads a governed view with a limit while withheld rows sort first
- **THEN** the caller receives the first released rows up to the limit
- **AND** no withheld row uses a place in the limit
