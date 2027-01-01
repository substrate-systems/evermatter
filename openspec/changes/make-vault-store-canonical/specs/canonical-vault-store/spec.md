## Purpose

In store mode, the vault's pages, their derived rows and their admission facts live canonically in one collection store rather than in projected files. Governed writes commit that state atomically, and governed reads answer from the store at one snapshot, saying what lags instead of trusting stale or partial derivatives.

## ADDED Requirements

### Requirement: One canonical store per vault
In store mode, each vault SHALL have one SQLite database, the per-vault collection store database, that is the single source of truth for every page a governed write commits: Markdown pages, navigation indexes, logs, compiled history and the governed schema overlay. The database SHALL hold each such file's exact bytes, its parsed frontmatter, the structured collection tables, the lexical catalogue rows, the epistemic graph rows, an audit trail and a projection manifest. Binary media, and machine-readable settings files outside the schema overlay such as the selected-packs manifest and the access policy file, SHALL stay files that the store references by path and content hash, and the file on disk SHALL stay the authority for their bytes. Dataset files that the structured-collections contract keeps file-canonical, and vault content outside the managed root, SHALL stay outside the store.

#### Scenario: A page has one authoritative copy
- **WHEN** a reader asks for a page in a store-mode vault
- **THEN** Exomem answers from the store's bytes for that page
- **AND** no answer depends on the Markdown file on disk

#### Scenario: Binary media stays on disk
- **WHEN** a governed write preserves a binary Evidence file
- **THEN** the file stays on disk and is durable before the transaction that records its path and content hash commits
- **AND** the store records that path and hash in the same transaction as the page that cites it

#### Scenario: A settings file stays canonical on disk
- **WHEN** setup saves the selected knowledge packs in a store-mode vault
- **THEN** the manifest file on disk holds the saved bytes, and the store records its path and content hash
- **AND** the store holds no page for that path
- **AND** a reader of the saved packs reads the file on disk

#### Scenario: A governed move of a binary records it, then renames it
- **WHEN** a delete, a move or a recovery in store mode moves a binary file
- **THEN** one transaction moves the binary's record to its new path, bound to the old record as read and to an empty new path, and queues a move intent there that names the old path
- **AND** the writer renames the file right after the transaction, so the caller finds it at its new path on return
- **AND** a refused transaction moves no file

#### Scenario: A lifecycle write killed around its transaction converges
- **WHEN** the process is killed while a store-mode trash, move or recovery runs, before its transaction, inside it, or after it and before the writer's last rename
- **THEN** a fresh start finds every page and binary of the write on one side, its old paths or its new ones, with each binary's record naming the file at its path, whether the projector or the importer runs first
- **AND** the projector renames each binary whose move is queued, and never unlinks or replaces a binary to finish a move
- **AND** the importer records no file at the old path of a queued binary move
- **AND** once the projector has drained, the folders on disk are those that file mode leaves: a folder trash or recovery has removed the moved folder's own tree and nothing above it, a single file's write has removed no folder, and no folder that holds anything has gone
- **AND** a file or folder that the store does not own may stay at its old path, with none of its bytes lost
- **AND** the next write through the served door succeeds

### Requirement: One transaction per governed write
A governed write in store mode SHALL commit every file it changes, one audit row per file, one projection intent per file and one derivation intent per file in one `BEGIN IMMEDIATE` transaction, and SHALL acknowledge only after that transaction is durable. That transaction SHALL also commit any governed relationship and history changes and their canonical unit IDs. A relationship-only write SHALL audit the change and queue projection for both affected pages. Lexical, graph, derived page identity, inbound-link, prior-path, and page-fact rows SHALL follow the derivation intents. The vault mutation boundary of a governed write SHALL hold only the checks that bind the write and that transaction. The number of statements the transaction runs SHALL NOT grow with a page's units or links, with the pages that link to it or with the size of the vault. A request that the store thread serves SHALL acknowledge once that transaction is durable, before the store thread derives its intents. A governed trash or recovery, an upload and a request that the store thread does not serve SHALL derive their own intents after they release the boundary and before they acknowledge; when that derivation fails or passes its deadline, the write SHALL acknowledge with its derived state `pending` or `failed`. The full-detail reply of a store-mode governed write SHALL carry the writer's result under `diagnostics.leaf_result`, the state of its lexical, identity and graph rows under `diagnostics.derived_components` and the derived state as `derived_sync` under `diagnostics.operational`, the shape of file mode's derived acknowledgement; its compact reply SHALL NOT change. On a running install, the 99th-percentile boundary hold of a store-mode governed write SHALL be at most 100 ms over a day; the latency contract's `governed-write-hold` bar measures it from the holds that the service released.

#### Scenario: The boundary hold does not grow with derivation
- **WHEN** a governed write runs once with an instant derivation and once with a derivation slowed by seconds
- **THEN** the two boundary holds differ by less than half the added derivation time
- **AND** the slow write's rows are derived after it releases the boundary

#### Scenario: A hold that passes the bar is named
- **WHEN** a service's store-mode governed writes released at least 100 boundary holds within a day and the 99th percentile passes 100 ms
- **THEN** `doctor` reports a latency breach for `governed-write-hold` that names the operations that held longest
- **AND** a background, graph or reserved-state hold, and a hold in a file-mode vault, is not among those holds

#### Scenario: A full reply says where the derived rows stand
- **WHEN** a store-mode delete returns at full detail
- **THEN** its trash path is under `diagnostics.leaf_result`
- **AND** `diagnostics.derived_components` names the lexical, identity and graph rows with their state

#### Scenario: A page's size reaches the commit only through its bytes
- **WHEN** one governed write stores a page with one unit and another stores a page with 400 units and 400 links
- **THEN** both run the same number of statements while they hold the vault mutation boundary

#### Scenario: A hard kill loses no derivation
- **WHEN** the process is killed at any point while a governed write or its derivation runs
- **THEN** after restart every file of that write shows all of its old state or all of its new state, in page bytes, audit rows, projection intents and derivation intents together
- **AND** each page whose derived rows are older than its bytes has a derivation intent, which the store thread derives before it starts other work, with no rebuild, repair or reconcile

#### Scenario: Derived rows match file mode exactly
- **WHEN** the same sequence of page bytes is written once in file mode and once in store mode from the same starting vault, and store mode has derived every intent
- **THEN** the lexical page rows, semantic unit rows, graph nodes, graph edges, graph dependencies and parent references are equal, apart from columns that record write time or write order

#### Scenario: A governed page's trash keeps its tombstone and receipt around the transaction
- **WHEN** a store-mode delete or recovery moves a page that a governance policy restricts
- **THEN** the receipt intent and the tombstone are written under the governance folder before the transaction, and the receipt settles after it from the store's rows and the vector and CLIP sidecars
- **AND** reconcile settles a kill on either side of the transaction from the store, never from the Markdown projection

### Requirement: Derived rows follow their page's derivation intent
In store mode, the store thread SHALL derive the rows of each path that an intent names, from its stored bytes or unowned file, with file mode's code. Each transaction SHALL take up to 32 pages in revision order, whole revisions where they fit and larger ones only as the next requirement allows, delete their intents, re-derive the graph rows of pages whose links they re-resolve, and advance the store revision. Due intents SHALL derive before other work, outside the vault mutation boundary.

#### Scenario: An intent that failed before runs apart from a later write
- **WHEN** an intent whose derivation failed before falls due beside the intents of a later write
- **THEN** it derives in a transaction of its own
- **AND** the later write's pages derive without it, together in one transaction when they fit in one

#### Scenario: A write can cite the page that the write before it created
- **WHEN** a governed write creates a Source and the next governed write cites it by its reference
- **THEN** the second write resolves the Source and commits

#### Scenario: A new title resolves earlier links in its derivation
- **WHEN** a governed write creates a page whose title other pages already link to
- **THEN** the transaction that derives the page also writes the edges from those pages to it

#### Scenario: No canonical commit copies the write-ahead log
- **WHEN** the store's write-ahead log passes the size at which SQLite would copy it into the store
- **THEN** the store thread copies it between its work
- **AND** no governed write's commit runs that copy

### Requirement: A drain splits only a revision larger than a slice
A drain SHALL keep one or two fresh pending paths of a revision together. Failed intents and resumable dependency work SHALL run individually. It MAY split larger revisions only above one full slice's estimated capacity. Otherwise it SHALL start a fresh stretch if needed and take the revision whole. It SHALL keep an upload’s or governed transition’s own revision whole, all revisions through an offline commit’s own, and every revision without a deadline.

#### Scenario: A two-path move is first after a restart or an expensive page
- **WHEN** the next revision contains only the two fresh paths of one move and the estimate allows only one page
- **THEN** the store thread derives both paths in one transaction on a fresh turn

#### Scenario: A move also updates a log and links
- **WHEN** a background drain meets a move whose revision includes other paths and exceeds a full slice's capacity
- **THEN** it may derive the source and destination on separate turns
- **AND** readers see the committed bytes and apply the pending-page rules to paths that still await derivation

#### Scenario: A save that fits a slice but not the time left waits for the next turn
- **WHEN** a turn has derived one save and the next save fits in one slice but not in the time left
- **THEN** the turn stops before that save
- **AND** the next turn derives that save in one transaction

#### Scenario: A request queued behind a large revision is served before the revision is derived
- **WHEN** the store thread derives one revision with more pages than one slice derives
- **THEN** it derives that revision over several turns
- **AND** a request queued meanwhile is served while pages of that revision are still due

#### Scenario: A stop meets a partly derived revision
- **WHEN** the service stops while the store thread has derived part of a revision
- **THEN** the stop applies the same sizing rules to the remaining paths and finishes the transaction in progress
- **AND** it starts no further batch past its deadline and leaves pending paths due for the next start

### Requirement: A stretch of derivation fits its slice
A timed drain SHALL size each batch from the last batch's selection and derivation time per page. A new writer SHALL estimate one page. The whole-revision rules take precedence. An ordinary turn starting with time left SHALL take at least one due page. After selection, a stop SHALL defer even its first batch if time expired. Individual retries SHALL wait if the failed batch exhausted the deadline.

#### Scenario: A turn after a start derives one slice of a large backlog
- **WHEN** the store thread starts with due intents that take many slices to derive, one of them failed before
- **THEN** each turn sizes its transactions to the remaining time, except for work it must keep whole
- **AND** later turns derive the rest, and the failed intent runs alone

### Requirement: Link and identity reads do not trust rows that lag their page
While a page's derivation intent is pending or failed, every store-mode read of inbound-link or identity rows SHALL take that page's rows from its stored bytes by the rule that its derivation applies, in place of the rows that the store holds for it. No link check, link rewrite or reference resolution then trusts a row that the page no longer gives.

#### Scenario: A link from a page whose derivation did not land blocks a delete
- **WHEN** a committed page links to another page and its derivation failed or waits with `no_room`
- **AND** a delete of the other page runs without `force_orphan`
- **THEN** the delete refuses with `INBOUND_LINKS` and names the linking page, as when the page's rows are derived

#### Scenario: A reference names where a moved page is while its rows lag
- **WHEN** a page is moved and the derivation of that move failed
- **THEN** a memory reference to the page resolves to its new path

### Requirement: Derivation lag is visible and bounded
Each path SHALL have one intent with its oldest queue time. A failed derivation SHALL keep its intent, retry with backoff, then be marked failed with a reason code, and SHALL NOT hold back others. Status SHALL report `current`, `behind`, `failed` or `unknown`, with counts and the oldest age. A reader with unfinished intents in its snapshot SHALL tell a caller that may see one of their pages, naming no path. A clean stop or handoff SHALL derive due intents within its bound.

#### Scenario: A failed derivation keeps the page and says so
- **WHEN** the derivation of a committed page fails
- **THEN** the page's bytes stay stored and a read by path returns them
- **AND** status reports `failed` with the count and the reason code, and names no path
- **AND** a later retry or the next start derives the page

#### Scenario: An original's derived rows wait for room above the upload floor
- **WHEN** a stored original's page fits above the vault's upload floor and the rows derived from it do not
- **THEN** the write commits the page and acknowledges with its derived state `pending`
- **AND** the derivation writes none of those rows and keeps the intent with the reason code `no_room`
- **AND** a retry after room returns derives them

#### Scenario: A reader during a drain is told what lags
- **WHEN** a search's snapshot holds a committed page's pending derivation intent once any wait for it has ended
- **THEN** the search answers from its snapshot's rows with the derived-behind notice, the pending count and the oldest intent's age
- **AND** the notice names no path

#### Scenario: A clean stop leaves no due intent
- **WHEN** the service stops cleanly with committed pages whose intents are due
- **THEN** the stop derives them within its bound before it publishes the replica
- **AND** the next start finds none of them due

#### Scenario: A drain that keeps failing does not spin
- **WHEN** a drain step raises on each attempt
- **THEN** the store thread retries it no sooner than its retry delay
- **AND** it warns once until a drain succeeds

#### Scenario: A governed trash settles in its request
- **WHEN** a governed page is trashed or recovered in store mode
- **THEN** the request derives the transition's intents after it releases the boundary, then settles the receipt in a second short hold that reads their state
- **AND** the receipt settles without a reconcile, and the boundary hold does not grow with the derivation

#### Scenario: A governed trash whose rows stay underived says so
- **WHEN** a governed trash's rows are still pending or failed when its request settles it
- **THEN** its reply carries the not-exact warning and the content stays tombstoned until reconcile

### Requirement: A read reflects the writes acknowledged before it, or says what lags
While a store thread in its process derives rows, a store-mode read SHALL wait at its door, holding no store connection, for at most one second and half its budget, until no intent at or below the revision it first read is pending. If intents stay pending, a ranked read SHALL answer with the derived-behind notice (for a restricted caller, only when a page that it may see waits), and an unrestricted caller's direct page read that finds no page SHALL refuse with `VAULT_STORE_DERIVED_BEHIND`.

#### Scenario: Search and graph see the write after acknowledgement
- **WHEN** a governed write that adds a page and a link returns success and a lexical search for a term in the page starts after that
- **THEN** the search returns the page and the graph returns the new edge
- **AND** neither depends on a watcher event or repair

#### Scenario: A write replies before its rows are derived
- **WHEN** a governed write that the store thread serves runs once with an instant derivation and once with a derivation slowed by seconds
- **THEN** the two replies differ by less than half the added derivation time
- **AND** each reply says that its derived state is `pending`

#### Scenario: A slow derivation is reported, not hidden
- **WHEN** a governed write's derivation has not finished when a later search's wait ends
- **THEN** the search answers with the derived-behind notice, its counts and its age, and with no path, title or content
- **AND** a read of the new page's path, reference or short id returns the page from its stored bytes, with the page's own reference and short id, not a missing page
- **AND** the owner's read of a moved page's old path refuses with `VAULT_STORE_DERIVED_BEHIND`, not as a missing page

#### Scenario: The lag tells a restricted caller nothing about withheld pages
- **WHEN** a restricted caller reads a withheld page and an absent one while derivation intents are pending
- **THEN** both reads answer `NOT_FOUND` alike, as they do with no intent pending

#### Scenario: A recall during the lag answers and says what lags
- **WHEN** a recall's wait ends before a save's rows are derived, and its conversation cites the new page's short id or a ref that names no page
- **THEN** the recall returns its packet with the derived-behind notice
- **AND** no ref, hint, brief seed or anchor refuses for the lag

#### Scenario: A read with no drainer answers at once
- **WHEN** derivation intents are pending and no store thread in the reader's process derives them
- **THEN** the read answers at once with the derived-behind notice

#### Scenario: A waiting reader holds no store connection
- **WHEN** a search waits for the derivation of an earlier write
- **THEN** it holds no store connection while it waits

#### Scenario: A failed derivation holds no reader back
- **WHEN** a page's derivation failed and waits for its retry
- **THEN** a read does not wait for it

#### Scenario: A reader does not wait for later writes
- **WHEN** a write commits after a read began
- **THEN** the read does not wait for that write's derivation

#### Scenario: A write and a drain never wait for rows
- **WHEN** a write, a drain, the store thread or an internal read such as a warm-up or a cache build reads the store while derivation intents are pending
- **THEN** it reads at once, without waiting for any derivation intent

### Requirement: Markdown is a byte-exact projection
In store mode, Exomem SHALL write each committed file to the vault as a byte-exact projection after the transaction commits. A projector SHALL make the projected file durable before it records the file's hash, size, modification time and revision in the projection manifest. At startup the projector SHALL remove its own unfinished temporary files and SHALL project every intent still queued. Several revisions of one file that queue before projection MAY coalesce into the latest one.

#### Scenario: Projection catches up after a kill
- **WHEN** the process is killed while projection intents are still queued
- **THEN** after restart the projector writes every queued file
- **AND** every projected file's bytes equal the store's bytes for that file, apart from one managed relations block
- **AND** no temporary projection file remains

#### Scenario: A watcher sees a projected block before its manifest commit
- **WHEN** a queued write installs a page with a managed relations block and stops before recording its hash
- **AND** the file matches the complete rendering of the still queued write
- **THEN** the watcher, rollback preview and projector recognise that file without holding it
- **AND** a self-consistent block alone never proves that Evermatter wrote the file

#### Scenario: Exomem's own projection is not an outside edit
- **WHEN** the watcher or reconcile sees a file whose hash equals the manifest hash
- **THEN** Exomem treats the file as unchanged and imports nothing

#### Scenario: Projection lag is visible
- **WHEN** projection intents are queued
- **THEN** status reports the number of queued files and the age of the oldest one

#### Scenario: A clean stop projects the queue, bounded
- **WHEN** the service stops cleanly with projection intents queued
- **THEN** the projector works through the queue for a bounded time before the service releases the vault
- **AND** an intent that it did not reach in that time stays queued, and the next start projects it
- **AND** a service on an HTTP transport that its supervisor stops with SIGTERM does the same and hands back the writer lease, also when the SIGTERM arrives while its startup runs, once that startup has finished; the stdio transport is unchanged

#### Scenario: Only a process that can record a projection writes it
- **WHEN** a replica without the vault's writer lease runs a projector and projection intents are queued
- **THEN** its projector writes no projection file and records nothing, and its pass ends as at a busy boundary, with no failure logged
- **AND** once that replica takes the writer lease, its next pass projects the queued intents

#### Scenario: A lifecycle write leaves the folders that file mode leaves
- **WHEN** a store-mode trash, move or recovery has committed and the projector has drained
- **THEN** a single file moved or trashed out of a folder has removed no folder, not even its emptied parent
- **AND** a folder trash or recovery has removed the moved folder's own tree at its source, and nothing above it
- **AND** a folder that holds something no queued intent moved stays

### Requirement: Outside edits return through a base-revision check
In store mode, Evermatter SHALL recognise the exact complete rendering of a queued page write even before the manifest records its hash.
For other files, Evermatter SHALL treat a manifest mismatch or a new managed text file as an outside edit. When the store revision of that file equals the manifest revision and no projection intent is queued for it, Exomem SHALL import the file as a governed write with outside-editor provenance. Otherwise Exomem SHALL keep the outside bytes as a held correction for review and SHALL NOT overwrite either version. An outside delete of a page SHALL become a held deletion, never a silent delete of canonical content. A binary file is canonical on disk and the store records only its hash and size, so an outside change, delete or rename of a binary SHALL import as an audited record change; Exomem SHALL hold a binary only when an Exomem delete of it is queued and the file differs.

#### Scenario: A clean outside edit imports
- **WHEN** a person edits a projected page in Obsidian and no Exomem write to that page is pending
- **THEN** the next watcher event or reconcile imports the new bytes in one transaction with their derived rows
- **AND** the audit row names the outside editor as the origin

#### Scenario: A concurrent outside edit is held
- **WHEN** a person edits a page on disk while a newer store revision of that page is not yet projected
- **THEN** Exomem keeps the person's bytes as a held correction
- **AND** the projector does not overwrite the person's file until the correction is resolved

#### Scenario: An outside delete is held
- **WHEN** a projected page disappears from disk without an Exomem delete
- **THEN** the store keeps the page and records a held deletion for review

#### Scenario: A held deletion clears when the page returns
- **WHEN** a person restores the file of a held deletion with the bytes that Exomem last projected
- **THEN** the held deletion is removed and nothing is imported

#### Scenario: An outside delete of a binary imports
- **WHEN** a binary file disappears from disk without an Exomem delete
- **THEN** the store removes the binary's record in an audited import, and holds nothing
- **AND** a binary renamed outside Exomem keeps its record under the new path, paired by its hash

#### Scenario: An outside media file gets its derived rows from the store thread
- **WHEN** a media file appears, changes or is renamed outside Exomem
- **THEN** the importer records the binary, and the sidecar page that media processing derives for it commits on the store thread with that page's lexical and graph rows, while the hash of the whole file stays on the importer's thread
- **AND** a media job's result that arrives later commits on the store thread, never from the media worker's thread

#### Scenario: The media store's eviction and restore are no outside change
- **WHEN** the media store evicts an original from disk and later restores it
- **THEN** the importer imports nothing, holds nothing, and leaves the binary's record and the sidecar page unchanged
- **AND** a missing stored original reads as evicted and keeps its record, as in file mode, while a person's rename of it pairs by hash and moves the record

### Requirement: A held item is resolved by an explicit choice
In store mode, an agent SHALL be able to list every held item and to resolve each one on request with the choice keep-mine or keep-store. Listing SHALL show the person's file as it is now and the store's current revision. A resolve SHALL refuse, and change nothing, when the held record, the file or the store page differs from what the listing showed. Keep-mine SHALL make the person's current file the stored page without overwriting a store change newer than the hold, and SHALL NOT queue a projection. Keep-store SHALL save the person's file bytes durably outside the vault before it queues the store's version, and SHALL NOT delete or overwrite an earlier saved copy. A resolve SHALL need the same write authority as a governed write of the bytes it commits, and SHALL refuse with `WRITE_REFUSED`, before it saves or commits anything, when the caller lacks it. A resolve SHALL NOT depend on the body kept in the held record. The listing SHALL leave out, without a count, a held item whose page the caller may not read, and SHALL decide that in one order. The owner with unrestricted access sees every held item. Any other caller is judged on the stored page's bytes, not on the person's file or the path alone. When the store holds no page, the person's file is judged the same way. When neither exists, and for a binary, the path alone decides. The listing SHALL mark a held binary, and a held file above 64 MiB, as not yet resolvable with no choices and with a sentence that names why. A resolve SHALL refuse a binary and SHALL name that it stays held until a later release resolves binaries, and SHALL refuse a file above 64 MiB with `VAULT_STORE_HELD_TOO_LARGE`. The listing SHALL mark a held page whose file is also the file of its stored case twin as not yet resolvable with no choices, and a resolve SHALL refuse it with `CASE_COLLISION`. A governed move of that page to a name of its own SHALL end that hold, SHALL keep both pages' bytes, and SHALL leave the twin's file in place.

#### Scenario: Keep mine adopts the person's file
- **WHEN** an agent resolves a held edit with keep-mine and the store page is still at the revision the hold saw
- **THEN** the stored page equals the person's current file bytes with one valid relations block removed, and no write to the file is queued
- **AND** the held record is gone and the audit row names the choice

#### Scenario: Keep mine refuses after a newer Exomem change
- **WHEN** the store page changed after the edit was held and an agent resolves it with keep-mine
- **THEN** the resolve refuses with a conflict and the stored page keeps Exomem's newer bytes

#### Scenario: Keep store saves the person's file first
- **WHEN** an agent resolves a held edit with keep-store
- **THEN** the person's exact bytes are saved under a dated folder in the vault's state folder before the store's page is queued for projection
- **AND** a second resolve of the same path on the same day saves to a new name

#### Scenario: A held item changed since it was listed
- **WHEN** the person edits the file again after an agent listed the held item
- **THEN** a resolve with the earlier listing refuses and names the list to read again

#### Scenario: A held delete is resolved
- **WHEN** an agent resolves a held deletion with keep-mine
- **THEN** the page leaves the store with no write to the vault
- **AND** a resolve with keep-store writes the store's page back to the file

#### Scenario: A held item the caller may not read is not listed
- **WHEN** a policy restricts the folder of a held page and a caller outside that policy lists the held items
- **THEN** the list leaves the item out and gives no count of left-out items
- **AND** a resolve by that caller refuses as if nothing were held for the path

#### Scenario: A tag scope decides a held item on the stored page
- **WHEN** a policy restricts pages by a tag, a held page's stored bytes carry no such tag and the person's file does
- **THEN** the owner and a caller outside that policy both see the item and the owner can resolve it
- **AND** when the stored bytes carry the tag, the caller outside the policy sees nothing and the owner still sees and resolves the item

#### Scenario: A held edit of a page that the store deleted is the owner's
- **WHEN** Exomem deleted a page while the person's edit of its file stayed, and a policy restricts the page's folder
- **THEN** the owner sees the item and resolves it with keep-store
- **AND** a caller outside the policy sees nothing, and under a tag scope that caller sees the item exactly when the person's file does not carry the tag

#### Scenario: A held binary is not resolved yet
- **WHEN** a held item is a binary and an agent lists or resolves it
- **THEN** the list marks it not yet resolvable and offers no choice
- **AND** a resolve refuses and says that binaries stay held until a later release resolves them
- **AND** under a tag scope the owner still sees the held binary, and a caller outside the policy does not

#### Scenario: A held file that is too large is not resolved
- **WHEN** a held file is above 64 MiB and an agent lists or resolves it
- **THEN** the list marks it not yet resolvable, offers no choice and says why
- **AND** a resolve refuses with `VAULT_STORE_HELD_TOO_LARGE`

### Requirement: Semantic units are first-class store rows
In store mode, derived unit rows and the page summary SHALL support selection and reference binding. The summary SHALL keep candidate spans as code-point offsets into the parsed body. The identity SHALL follow the existing semantic unit identity rule: the authored anchor when the page carries one, otherwise the fingerprint-bound reference. The store SHALL derive the identity facts from the page bytes, and a reader SHALL bind the reference from those facts under the page's selected registries. The store itself SHALL write an anchor only into a unit that carries no anchor and becomes either end of its first stored relationship, in the governed write that adds that relationship. For the same bytes, the unit rows SHALL reproduce file mode's lexical semantic-unit rows and graph unit nodes. Typed edges SHALL be able to start or end at a unit as well as at a page. A governed write that changes a unit SHALL commit its page bytes with the derivation intent. The derived unit row SHALL follow that intent.

#### Scenario: A link reaches the exact unit
- **WHEN** a page links to another page's unit by the anchor that unit carries
- **THEN** the graph edge ends at that unit, not only at its page

#### Scenario: Refuting one claim changes one unit
- **WHEN** a governed write marks one claim on a page as refuted
- **THEN** the page bytes and derivation intent commit together
- **AND** a later read sees the new verdict or reports derivation lag
- **AND** the other units keep their verdicts and anchored identities
- **AND** anonymous units with the same signature can receive new occurrence-bound references

#### Scenario: A unit without an anchor keeps today's identity
- **WHEN** a governed write adds a unit that carries no authored anchor and no stored relationship
- **THEN** the unit's identity is its fingerprint-bound reference
- **AND** the committed page bytes are exactly the bytes the write supplied

### Requirement: Typed relationships are stored rows
In store mode, a governed operation SHALL add, retire or supersede typed relationships from a unit to a unit or page in stored rows. Types SHALL come from the relation registry. A unit SHALL support any number of relationships. Answers SHALL read only stored rows, in bounded pages with a keyset cursor and an exact visible total. If the count exceeds the read budget or an admitted endpoint is stale, the answer SHALL report unavailable and omit the total.

#### Scenario: A first stored relationship pins the unit's identity
- **WHEN** a governed operation adds the first stored relationship to a unit that has no anchor
- **THEN** the same transaction writes an anchor in that unit's own anchor form and stores the relationship against that unit's store-assigned id
- **AND** a later edit of the unit's text keeps the relationship attached

#### Scenario: The far end of a first relationship is pinned too
- **WHEN** a governed operation adds the first stored relationship whose far end is a unit without an anchor on another page
- **THEN** the same transaction writes an anchor in that far-end unit's own anchor form on its own page
- **AND** when the caller may see but not write that page, the operation refuses with `RELATIONSHIP_END_NOT_WRITABLE` and changes nothing
- **AND** when the caller may not see that page, the answer is the same as for an absent far end

### Requirement: A stored relationship keeps its history and two-ended visibility
Each stored relationship SHALL record who added it, when and why, and what retired or superseded it. A caller SHALL see a stored relationship only when it may see both of its ends, and an operation SHALL answer a far end the caller may not see exactly as an absent one.

#### Scenario: A restricted caller sees only relationships between visible ends
- **WHEN** a restricted caller reads a unit whose relationship points at a page withheld from it
- **THEN** that relationship is absent from the answer, as the withheld page is
- **AND** the page read it receives holds no relations block

### Requirement: Stored relationships project beside their page
A page's projected file SHALL carry one bounded managed relations block that the page bytes never hold, and a relations file beside it SHALL list every stored relationship whose source unit is on that page. The importer SHALL remove the block before it imports and SHALL read relationship edits from the relations file. A rebuild from Markdown SHALL read the relations files, and a rollback to file mode SHALL project them first.

#### Scenario: A unit carries more relationships than its page shows
- **WHEN** a unit carries 500 stored relationships
- **THEN** the page's relations block shows counts per type and a bounded number of relationships
- **AND** the relations file beside the page lists all 500
- **AND** a reader that pages through the unit's relationships receives all 500 and an exact total of 500

#### Scenario: Adding a relationship leaves the page bytes unchanged
- **WHEN** a governed operation adds a relationship between two units that already carry anchors
- **THEN** the stored page bytes of both pages are unchanged
- **AND** the same transaction queues both pages' projection intents
- **AND** the projector updates the relations block and the relations file after the commit

#### Scenario: Removing a unit keeps its stored relationships
- **WHEN** an outside edit, a governed edit or a trash removes a unit that carries stored relationships
- **THEN** the store keeps the relationships
- **AND** opens a review item that names the lost unit

### Requirement: The relations block never enters the stored bytes
From stage 2, a page's projection MAY add one managed relations block, the one exception to a byte-exact projection. Import, keep-mine, the held listing and migration SHALL remove one valid block before they compare or adopt a page. An edit that leaves the block invalid SHALL be held, and the listing SHALL show that block only to the unrestricted owner. A rollback to file mode SHALL project pages without the block, and a migration SHALL load the relations files beside the pages.

#### Scenario: An edit inside the relations block is held
- **WHEN** a person edits a line inside a page's relations block outside Exomem
- **THEN** the edit becomes a held correction and the stored page bytes are unchanged

#### Scenario: Fresh migration preserves a verified authored locator
- **WHEN** a rolled-back page has an authored line that matches a generated relationship locator
- **THEN** migration preserves the line when the page bytes match the digest in the page's relations file
- **AND** the same proof applies to a page with incoming relationships only

#### Scenario: Fresh migration preserves a page with an ambiguous locator
- **WHEN** a line outside the managed block matches a projected relationship line or locator
- **AND** the page bytes do not match a canonical digest from its relations file
- **THEN** migration refuses activation and leaves the original files intact
- **AND** the refusal explains how to retain authored text and remove generated residue

#### Scenario: Stored relationships survive a rollback and a re-migration
- **WHEN** a store-mode vault with stored relationships reverts to file mode and is migrated back
- **THEN** the reverted pages carry no relations block and the relationship history is exported
- **AND** the export keeps complete current rows and endpoint IDs when no source relations file can carry them
- **AND** after re-migration every current stored relationship is present again
- **AND** a relationship with a missing unit or page endpoint remains orphaned for review
- **AND** an endpoint with a different stable page reference does not take its place

### Requirement: Held relations items resolve without leaking or storing the block
Keep-mine on a held page whose relations block is not valid SHALL remove the block by its markers, and SHALL refuse and name keep-store when the markers are not intact. A held relations file SHALL be listed to, and resolved by, the owner with unrestricted access only. Migration verification SHALL remove one relations block before it compares a projection with its source.

#### Scenario: Keep mine on an edited relations block keeps the block out
- **WHEN** an agent resolves with keep-mine a held page whose person's file has an edited relations block with intact markers
- **THEN** the stored page equals the person's file with the block removed by its markers
- **AND** the next projection carries exactly one relations block

#### Scenario: A restricted caller cannot see a held relations file
- **WHEN** a caller without unrestricted access lists held items while a relations file is held
- **THEN** the listing leaves that item out without a count

### Requirement: Originals record their canonicity
In store mode, once stage 2 ships, every stored file SHALL carry a canonicity record with its origin, content hash, size, format and derivation: either original, or derived from a named content hash by a named transform. A governed write SHALL be able to supersede a file recorded as original with the true original. After it, the earlier file SHALL remain stored as derived from the true original, citations SHALL resolve to the true original, and the audit trail SHALL record the change.

#### Scenario: A compressed copy filed as original is corrected
- **WHEN** a compressed copy was filed as an original and the true original arrives later
- **THEN** one governed write records the true original as original and the copy as derived from it
- **AND** pages that cited the copy resolve to the true original
- **AND** the copy's bytes stay available

#### Scenario: A withheld true original leaves the copy's read unchanged
- **WHEN** a citation names a superseded copy whose true original is withheld from the caller
- **THEN** the read serves the copy exactly as it is stored
- **AND** it carries no resolution field that would reveal the original

#### Scenario: Every original says how it is known to be original
- **WHEN** a reader inspects a stored file
- **THEN** it sees the file's origin, hash, size, format and derivation

### Requirement: Migration into the store is verified and reversible
Until file mode retires (design D15), a migration SHALL be reversible by rollback; after that, a backup restore is the undo. Exomem SHALL migrate a file-mode vault into store mode offline. The migration SHALL load every page's exact bytes, bring a present lexical index up to the files and copy its rows, and stage the graph and reference rows from one fresh derivation of the files, in the derivation's row order and with its row ids. It SHALL verify before activation that every staged row equals that derivation, that a projection of every page reproduces the original bytes, and that no loaded file changed since it was loaded. Before it writes anything, it SHALL refuse a page whose managed relations block counts more relationships of one anchor, type and direction than the vault's relations files hold for that page, and a page where removing that block would join two authored lines, and the refusal SHALL name the page and what a person can do. A block whose counts are held but whose rows name another end that this page no longer has SHALL NOT refuse the migration. Nor SHALL the block of a copy: a page in the same folder as another page, whose name without the suffix is that page's name, compared without case, and then more text that starts with neither a letter nor a digit, where the relations files hold every count of the block for that one other page. Nor SHALL the block of a page that a person renamed, moved or deleted: the relations files hold every count of the block for one path where no page is left, and an other end that the block names. The store SHALL keep those relationships at that path. In all three cases the migration SHALL report how many pages have such a block and name the first of them. It SHALL report how many graph rows were present in only one of the graph sidecar and the derivation, with the first differing keys, and SHALL NOT refuse for that difference. It SHALL report the same for the reference rows and the reference sidecar, and SHALL NOT refuse for that difference. It SHALL neither refuse nor fail when the graph or the reference sidecar is absent, unreadable, without a version stamp or at another schema version, and its result SHALL then say that this sidecar was not checked and why. Reverting to file mode SHALL first project every queued intent, including a full projection when projection was off. It SHALL refuse while held corrections or held deletions remain, unless they are exported for review. Exporting a held item SHALL move the person's held bytes into the export and project the store's version of that file, so the rebuild does not apply the held edit. A file that the revert replaces SHALL first move to a named slot beside it, and the store's version SHALL be written only where no file stands, so a save that lands while the revert runs stays in the export or on its path. It SHALL export the audit trail, the canonicity records and the stored relationships' history, which file mode has no tables for. After those steps, stopping the store and rebuilding the file-mode sidecars from the projected Markdown SHALL restore file mode with the same pages. A revert SHALL compact the store before it drops the recorded store id, so that no text of a dropped page stays in the store file or in its write-ahead log; a stop before the end of that clean-up SHALL be finished by the same command and by a hosted cell's next start. A clean-up that fails SHALL NOT keep a vault from serving its files. It SHALL NOT keep the store id either, except when the command lost its writer lease, because only the lease's holder can change the recorded id. A compaction that fails for want of room SHALL give back the room that its log took before the store id is dropped. The clean-up SHALL NOT compact the store without the writer lease. The command SHALL say that it is owed, and the same command and each later start of a hosted cell SHALL try it again. The commit that leaves store mode SHALL record in the store that the clean-up is owed, and only a compaction and a log checkpoint that both succeeded SHALL remove that record.

#### Scenario: Migration preserves every page byte
- **WHEN** a vault is migrated and then fully projected to an empty directory
- **THEN** every projected file is byte-identical to the file it was migrated from, apart from one managed relations block

#### Scenario: A relations block without its relations file refuses the migration
- **WHEN** an operator migrates a file-mode vault where a page carries a managed relations block and the relationships that the block counts are not in the vault's relations files
- **THEN** the dry run and the migration refuse, name the page, and say to bring back the relations files or to remove the block
- **AND** the vault stays in files, and the page keeps its bytes
- **AND** a block that counts fewer relationships than the relations files hold does not refuse the migration
- **AND** the relationships of other pages do not account for the block, so a copy in another folder refuses the migration until its block is removed
- **AND** a plan made beside a running service asks this of the pages whose indexed text shows a block, and the migration asks it of every page before anything moves

#### Scenario: A relations block that is out of date does not refuse the migration
- **WHEN** a page's managed relations block names the other end of a relationship by the path or the anchor it had before, or the page is a copy that lies beside the page it was copied from, has a name that extends that page's name, and still carries its block, or a person renamed, moved or trashed the page and its relations files stayed with the former path
- **THEN** the dry run and the migration go on, and both report the number of such pages and the first page names
- **AND** the store holds each page without the block
- **AND** the store holds the relationships of a page that is gone at the path that it had

#### Scenario: A relations block that keeps two authored lines apart refuses the migration
- **WHEN** a page has text directly below its managed relations block, and removing the block would join that text to the last line above it
- **THEN** the migration refuses before it writes anything, names the page, and says where to add an empty line

#### Scenario: A late or older lexical index does not refuse the migration
- **WHEN** a vault is migrated whose lexical index misses the last edit of a page, or holds a row that an earlier release wrote without its body offset
- **THEN** the migration repairs those rows from the files and installs
- **AND** a row that still differs from a page's unchanged file refuses the migration

#### Scenario: A stale graph sidecar does not refuse the migration
- **WHEN** an operator migrates a file-mode vault whose graph sidecar keeps a page's edges to a page that has left the catalogue
- **THEN** the migration installs, and the store's graph rows equal a fresh derivation from the files
- **AND** the result reports how many graph rows were present in only one of the sidecar and the derivation, with the first differing keys
- **AND** a dry run says that it did not check the sidecar against the files, and the apply will

#### Scenario: A stale reference sidecar does not refuse the migration
- **WHEN** an operator migrates a file-mode vault whose reference sidecar holds an identity row that its page no longer gives
- **THEN** the migration installs, and the store's reference rows equal a fresh derivation from the files
- **AND** the result reports how many reference rows were present in only one of the sidecar and the derivation, with the first differing keys
- **AND** a dry run says that it did not check the sidecar against the files, and the apply will

#### Scenario: A vault that moves inside an update brings the last release's graph sidecar
- **WHEN** a vault is migrated whose graph sidecar is absent, unreadable or at an earlier schema version
- **THEN** the migration installs, and the store's graph rows equal a fresh derivation from the files
- **AND** the result says that the graph sidecar was not checked, and why

#### Scenario: An absent reference sidecar neither refuses nor fails the migration
- **WHEN** an operator migrates a file-mode vault whose reference sidecar is absent or at another schema version
- **THEN** the migration installs, and the store's reference rows equal a fresh derivation from the files
- **AND** the result says that the reference sidecar was not checked, and why

#### Scenario: Reverting rebuilds file mode from the projection
- **WHEN** an operator reverts a store-mode vault with no queued intents and no held items to file mode
- **THEN** the audit trail, the canonicity records and the relationship history are exported as files
- **AND** file mode rebuilds its lexical catalogue and graph from the projected Markdown
- **AND** search and graph answers match the store's page-derived answers
- **AND** file-mode graph answers omit canonically stored relationships until re-migration

#### Scenario: Reverting refuses while held edits are unexported
- **WHEN** an operator reverts a store-mode vault that holds an unreviewed outside edit
- **THEN** the revert refuses and names the held items
- **AND** no file-mode rebuild applies the held bytes

#### Scenario: Reverting projects what a stopped service left queued
- **WHEN** an operator reverts a store-mode vault whose projection queue holds intents that no service projected
- **THEN** the revert projects them offline, with no service, before it exports or drops anything
- **AND** a dry run lists them, counts no file of Exomem's earlier bytes as a person's edit, and changes no file
- **AND** a file that a person changed at a queued path is held, so the revert refuses until it is exported
- **AND** a revert killed while it projects is finished by the next run

#### Scenario: Reverting keeps a save that lands while it runs
- **WHEN** a person saves a file after the revert read it and before the revert puts the store's version there
- **THEN** the export holds the saved bytes beside the held edit, `export.json` names the page, and the file has the store's version
- **AND** a file that a person saves after the old one moved away keeps its path, and the export holds the store's version
- **AND** bytes that a program still writes into the moved file stay in the slot that `export.json` names
- **AND** a page that cannot be written stops the revert in store mode, with its file back in place

#### Scenario: A revert that stopped in its clean-up finishes it
- **WHEN** a revert stops after it left store mode, before or while it compacts the store, and the same command runs again or the hosted cell starts again
- **THEN** the vault is in file mode, and no text of a dropped page is in the store file or in its write-ahead log

#### Scenario: A store that cannot be compacted does not stop the vault
- **WHEN** the compaction of a revert fails, such as on a full disk
- **THEN** the vault serves its files, no store id is recorded, and the command's result says that text can still be in the store file and what to do
- **AND** the same command, or a hosted cell's later start, compacts the store once there is room, also when later saves of the collections took the free pages

#### Scenario: A compaction that finds the store damaged asks for no room
- **WHEN** the compaction of a revert fails because the store file is damaged
- **THEN** the vault serves its files, and the command's result says that the pages need no restore, that a copy of the store's files is to be kept, and that only a backup made after the revert may be restored

#### Scenario: A revert that loses its writer lease in its clean-up says what is owed
- **WHEN** a revert left store mode and compacted the store, and its writer lease is gone before the clean-up ends
- **THEN** the vault serves its files, and the command's result says that the clean-up is owed and what to do
- **AND** the same command, or a hosted cell's next start, finishes the clean-up and drops the store id

#### Scenario: A finished clean-up is not repeated
- **WHEN** the clean-up of a revert succeeded, and later saves of the collections free pages in the store file
- **THEN** a hosted cell's start does not compact the store, and the same command refuses because nothing is owed

#### Scenario: Reverting survives a power loss with its export
- **WHEN** the revert writes into an export directory that did not exist, and the power fails after it replaced a page's file
- **THEN** the export and every folder that the revert made for it are on disk, because each was flushed before the file was replaced

#### Scenario: Reverting keeps a changed file whose page the store removed
- **WHEN** an operator reverts with `--export-held` a vault where a person changed a file whose page the store has since removed or moved
- **THEN** the revert moves that file into the vault trash by one rename, never a copy and a removal, and the export names where it went
- **AND** a move that is refused stops the revert before the vault leaves store mode, and names the file

### Requirement: Migration catches up queued file-mode index work
Before it stages, the migration SHALL drain, for a bounded time, the graph repair that a stopped file-mode service left queued. It SHALL NOT refuse when the drain stops early, and its result SHALL name the receipts left and why the drain stopped. A dry run SHALL report the queue's depth and oldest age, and SHALL drain nothing.

#### Scenario: Migrate catches up queued file-mode index work before it stages
- **WHEN** an operator migrates a file-mode vault whose stopped service left graph repair queued
- **THEN** the migration drains that queue into the graph index before it stages
- **AND** a drain that stops early or fails does not refuse the migration, and the result names the receipts left and why the drain stopped
- **AND** a dry run reports the queue's depth and age and drains nothing

### Requirement: Knowledge writes share the store's availability
In store mode, knowledge writes SHALL take the collection store's writer lease and transaction owner. When the store cannot accept writes, because its engine is unsupported, its sync is pending, it has diverged or its custody is unknown, a store-mode knowledge write SHALL refuse with the store's reason. Store mode SHALL refuse to start or activate while multi-host writer-lease coordination is configured, because file replication does not carry the store. The collection store's in-vault replica SHALL NOT include page, lexical, graph or derivation-intent tables; the Markdown projection is the in-vault copy of pages.

#### Scenario: An unavailable store refuses knowledge writes
- **WHEN** the store reports that it cannot accept writes
- **THEN** a store-mode knowledge write refuses with that reason
- **AND** no Markdown file changes

#### Scenario: The in-vault replica carries collections only
- **WHEN** the collection store publishes its in-vault replica in a store-mode vault
- **THEN** the replica holds the collection tables and no page, lexical, graph or derivation-intent table

#### Scenario: A store-mode service starts on a store that its writer has not yet migrated
- **WHEN** a release whose collection-store schema is newer starts the service of a store-mode vault whose store is at an earlier schema that this release can still read pages from
- **THEN** the service starts and serves page reads from the store before its writer migrates the store
- **AND** a knowledge write runs only after the writer holds the lease and has migrated the store

### Requirement: Store mode admits no enrolled governance catalog
Store mode SHALL admit no vault whose governance store is at schema v4 or newer: `store-mode migrate` and a store-mode start SHALL refuse it with `VAULT_STORE_GOVERNANCE_CATALOG`, and a store locked past the read's wait with the retryable `VAULT_STORE_GOVERNANCE_BUSY`. A store-mode write SHALL prepare and publish no catalog, except on a store that reached v4 after the start (design D8). The `governance-schema` migration commands SHALL refuse a store-mode vault.

#### Scenario: The migration refuses a vault with an enrolled catalog
- **WHEN** an owner runs `store-mode migrate --apply` on a file-mode vault whose governance store is at schema v4
- **THEN** the migration refuses with `VAULT_STORE_GOVERNANCE_CATALOG`
- **AND** the vault stays in file mode and no vault byte changes

#### Scenario: A start refuses to serve a store-mode vault with an enrolled catalog
- **WHEN** the service starts on a store-mode vault whose governance store is at schema v4
- **THEN** the start refuses with `VAULT_STORE_GOVERNANCE_CATALOG`
- **AND** the refusal names `store-mode rollback` first and `governance-schema downmigrate` as a destructive alternative

#### Scenario: A start refuses a governance store at a newer schema
- **WHEN** the service starts on a store-mode vault whose governance store is at a schema newer than the release reads
- **THEN** the start refuses with `VAULT_STORE_GOVERNANCE_CATALOG`
- **AND** the refusal tells the owner to start the release that wrote the store, or to run `store-mode rollback`

#### Scenario: A start refuses a governance store that a lock keeps unreadable
- **WHEN** the service starts on a store-mode vault whose governance store a lock keeps unreadable past the read's wait
- **THEN** the start refuses with `VAULT_STORE_GOVERNANCE_BUSY`
- **AND** the refusal asks to run the same command again once the command that holds the store ends

#### Scenario: A vault with a v3 policy is admitted
- **WHEN** a store-mode vault's governance store is at schema v3 and a policy restricts a page that a write trashes
- **THEN** the vault starts and the trash commits
- **AND** the trash prepares and publishes no catalog

#### Scenario: The governance schema migration refuses a store-mode vault
- **WHEN** an owner runs `governance-schema commit-migration` on a store-mode vault
- **THEN** it refuses with `VAULT_STORE_CLI_REFUSED` and names `governance-schema status`

### Requirement: The service imports a file collection on a store-mode vault
A store-mode vault SHALL import a collection that still lives in files through the service. `inspect_memory` operation `maintenance.collections` SHALL preview the import and refuse every input that the import refuses. `manage_memory` with that operation, the preview's `plan_id` and a `why` SHALL run it as a maintenance job that rolls forward and never withdraws rows. An import gap SHALL stay visible until the owner acknowledges it, and the code SHALL NOT delete its records.

#### Scenario: The service imports a file collection
- **WHEN** a store-mode vault holds a file collection and the owner runs `manage_memory` operation `maintenance.collections` with the preview's `plan_id`
- **THEN** the collection's rows enter the store, its measures equal those of the staged proof, and no page changes
- **AND** the job's report names each collection's state

#### Scenario: Reads go on and writes wait while an import finishes
- **WHEN** an import has committed its first hold and has not readmitted
- **THEN** a page read and a read of another collection succeed, and a write refuses as busy with a retry hint that names the import
- **AND** the owner's read of the pending collection refuses with `COLLECTION_IMPORT_PENDING` until the import readmits, and another caller's page or item read answers `NOT_FOUND`

#### Scenario: A reader that never pauses does not fail an import
- **WHEN** a client reads the store continuously while an import runs
- **THEN** the job completes with every collection in the store

#### Scenario: An interrupted import finishes on a later tick
- **WHEN** the import's second hold fails after its first commit, and the person edits, deletes and adds files in the collection's folder before readmission
- **THEN** the store thread finishes the import
- **AND** each edit, deletion and new file is held with the person's bytes, and no byte is lost

#### Scenario: The preview blocks what the import refuses
- **WHEN** a file collection's history repeats a transition that the store already holds, or its staged import does not read back as the rows it proved
- **THEN** the preview reports it as blocked with the reason that the import gives

#### Scenario: An import gap stays until it is acknowledged
- **WHEN** an import leaves held files on disk that it did not import
- **THEN** the attention queue, `store-mode status`, `doctor` and the preview name the files
- **AND** after the owner acknowledges the gap, the attention item clears and both records remain

#### Scenario: The CLI names the service operation
- **WHEN** an owner runs `collections migrate --apply` on a store-mode vault
- **THEN** it refuses in one line with `VAULT_STORE_CLI_REFUSED` and names `maintenance.collections`

#### Scenario: Store mode does not wait for file collections
- **WHEN** an owner runs `store-mode migrate` on a file-mode vault that has a collection store and holds a file collection
- **THEN** the vault enters store mode, and the result's `file_collections` names the collection and `maintenance.collections`

#### Scenario: The default migration does not wait for a blocked collection
- **WHEN** the default migration runs on a file-mode vault that has no collection store, and one file collection fails its proof
- **THEN** the vault enters store mode with a collection store that routes no collection
- **AND** the `collections` report names the blocked collection with its failed check, and the result names each file collection and `maintenance.collections`

#### Scenario: The owner's store-mode migration creates the collection store that it needs
- **WHEN** an owner runs `store-mode migrate --apply` on a file-mode vault that has no collection store
- **THEN** the vault enters store mode, and the result's `collections` report names each collection that stays in files

### Requirement: A change to the schema overlay settles the registry state in the background
A store commit that may change page rows through a schema overlay or access rule SHALL record its revision and return. The store thread SHALL derive pages again in bounded batches without taking the vault mutation boundary, only when no derivation intent is due. Each batch and cursor SHALL commit together and resume after interruption. The last batch SHALL record the reflected revision. Status SHALL count overlay paths awaiting projection or held.

#### Scenario: A policy change returns before its rows and the job then settles them
- **WHEN** a commit changes the access policy of a store-mode vault
- **THEN** the commit returns while status reports `rebuilding` with that commit's revision as the target
- **AND** when the job finishes status reports `current`, and every derived table equals a fresh derivation from the stored bytes with the new policy

#### Scenario: A kill inside a batch leaves the rows behind the store
- **WHEN** the process is killed inside a batch of the job
- **THEN** no derived row is ahead of the recorded overlay revision
- **AND** the next start resumes the job on the store thread without adding a thread and ends with the rows of a fresh derivation

#### Scenario: The recorded revisions decide status
- **WHEN** the store checks its overlay against the revision its rows reflect
- **THEN** status reports `current` when caught up, `rebuilding` with the target revision when behind, and `unknown` when the reflected record is missing or either record is unreadable

#### Scenario: A write does not wait for the job
- **WHEN** a governed write commits between two batches of the job
- **THEN** the write commits at once, and the job derives that page with the policy that the vault holds when it finishes

#### Scenario: A store from an older build gains this build's derived tables
- **WHEN** this build opens a store-mode vault whose store an older build set up without the inbound-link tables
- **THEN** status reports `unknown` with `owner_schema` as `behind`, and `list_inbound_links` and the inbound check of a move or delete refuse with `VAULT_STORE_DERIVED_BEHIND` until the job finishes, between its batches as well, instead of an empty or partial list
- **AND** after the job finishes, status reports `current`, the tables equal a fresh derivation, and a rollback drops them

### Requirement: Adding unused relations leaves the page rows and structural corpus current

A save that only adds relations SHALL keep both overlay revisions and the structural corpus when the store proves that no row can change. The proof SHALL preserve all existing definitions, inherited behaviours, aliases, directions and field bindings. It SHALL exclude uses of new spellings in raw parser candidates, bound fields, stored relationships and collection links. The writer transaction SHALL check the proof without scanning pages. Any doubt SHALL keep the background pass.

#### Scenario: An unused relation inherits sensitivity
- **WHEN** a save adds a relation that carries sensitivity and the store proves its spellings unused
- **THEN** the store carries the current sensitivity proof forward and starts no page pass
- **AND** the structural corpus advances past the save, its history and its log without reading every page again

#### Scenario: A new spelling gives an old bullet meaning
- **WHEN** a new key or alias matches an old bullet after normalisation, even on a page without graph rows
- **THEN** the store runs the pass and the rows match a cold derivation

#### Scenario: The proof cannot cover the change
- **WHEN** an alias changes, a parent changes, the save also edits a note or an access rule, or the proof is incomplete or stale
- **THEN** the store records the overlay change and keeps the background pass

### Requirement: Semantic saves use the published structural corpus

With worker writes and caching enabled the structural key SHALL include access rules, note types and the store audit point, and exclude both registry revisions. Write verdicts SHALL still check both. A semantic save on the store thread SHALL first advance a corpus that is behind, within the bounded limit. If none is current then, it SHALL request a build and refuse before building a resolver. Publication and a registry commit SHALL request writer enrichment off the store thread.

#### Scenario: A refused edit keeps the version that it meant
- **WHEN** an edit without a content hash is refused because the corpus is behind, and another save then changes the page
- **THEN** the kept edit is refused as changed when it is redeemed, and the later text stays
- **AND** an edit of a missing page, or with a stale content hash, hears that instead of `MUTATION_WARMING`
- **AND** so does an edit of text that the page does not hold, unless the page's links must first be read by title

#### Scenario: Another page landed in between
- **WHEN** an edit finds the corpus a few pages behind and the last advance was declined
- **THEN** the edit advances the corpus, lands, and reads only the changed pages

#### Scenario: A save arrives before publication
- **WHEN** an edit requires the corpus and no advance makes one current
- **THEN** the store thread reports `MUTATION_WARMING` without reading pages to build a resolver
- **AND** a caller that only needs the resolver can still use it

#### Scenario: A relation gives an old page new meaning
- **WHEN** the registry commit changes interpretation and the background page pass finishes
- **THEN** the worker keeps the parsed corpus across both revision changes
- **AND** the next edit uses the prepared interpretation after checking its dependencies

### Requirement: Store-mode graph and link reads answer at the request's snapshot
In store mode, every reader of graph rows SHALL read the store's rows through the request's one snapshot, and SHALL NOT open the file-built graph sidecar, prove its readiness or schedule a rebuild. The snapshot revision and the registry state SHALL be the whole readiness model. Each derivation SHALL write the inbound-link rows of the pages its commit gave bytes to or removed by the scan rule of file mode's inbound-link index, so `list_inbound_links`, the inbound check of a move or delete, and the commit's guard on the linking pages answer by one rule. A page that only the store holds SHALL count as a linking page and as a link target, whether or not its file exists. While the registry job runs or its state is unknown, a graph or link reader SHALL serve its snapshot's rows with the registry notice, except that a link reader SHALL refuse with `VAULT_STORE_DERIVED_BEHIND` while the store's owner-object version is behind this build's. For the same page bytes, a store-mode graph or link reader SHALL match file mode's page-derived answers for the owner and for a restricted caller. Stored relationships extend the graph answers in store mode after Stage 2 activates. An inbound list SHALL not count them: it SHALL hold the links of the page text, the same in both modes, which store mode lists in path order and file mode in the order of its walk. A typed link to a page path that the store holds no page at SHALL derive as unresolved, even while a removed page's file waits for the projector.

#### Scenario: A graph read never touches the sidecar or a projected file
- **WHEN** a store-mode vault's graph sidecar is replaced by unreadable bytes and every projected page is damaged
- **THEN** `ask_memory` with the graph, `graph_context`, a relation filter, the correction context and `list_inbound_links` answer as file mode answered for the same bytes
- **AND** each tool call reads one store snapshot, and no stored page's file is read or stat'd

#### Scenario: A link from a page that has no file yet blocks a delete
- **WHEN** a store-mode commit stores a page that links to another page and the projector has not written it
- **THEN** `list_inbound_links` for the other page names it with its line and context
- **AND** a delete of the other page that read its links before that commit is refused by the commit's guard

### Requirement: A store-mode vault says so beside the vault
Activation SHALL record its store-mode claim in the collection store's `store_meta` and publish it before the transaction that installs the store's rows, and rollback SHALL remove it in the transaction that records file mode. Every decision to enter or leave store mode SHALL carry a number that is one above the largest number that the deciding root sees, under the lease, in its own store and in the replica under the vault; the larger number SHALL be the newer decision, a tie SHALL go to the replica's copy, and the marker SHALL follow the newest decision. A takeover SHALL decide nothing: it SHALL merge the replica's decision into the new tenure's store so that the newest decision wins whichever root made it, it SHALL carry a replica decision that it cannot read as it stands, and it SHALL keep the claim of the root that it runs on, never the replica's. A root SHALL force the hand-back to copy the replica under the vault when its own decision is newer than the replica's, because store mode changes no collection head. `exomem store-mode migrate` SHALL check, after it takes the lease and merges the replica, that no other root's store claim stands, SHALL record and publish its claim and read it back from the replica before it installs any row, and SHALL leave the vault in file mode and remove its claim when the replica does not carry it. `exomem store-mode release --apply --claim ID --why TEXT` SHALL decide file mode over the named claim of another root, on a file-mode root while no service holds the lease, and SHALL refuse when this root holds the claim, when no store claim stands or when the id is not the standing claim; a store marker with no decision SHALL be the claim `legacy`. A holder whose claim was released or superseded SHALL read as displaced and SHALL NOT reassert it. A file-mode service on another state root SHALL read the marker from the replica, whatever store schema wrote it, when it starts and SHALL refuse with a named code, the reason and the remediation, which names the release command and the claim id, when the replica says store. An absent or unreadable replica SHALL NOT block a file-mode start, and a vault that never migrated SHALL start as before. A state root whose own store carries a newer decision than the replica's, or whose claim the replica carries, SHALL start. A decision that cannot be read, or that disagrees with the marker, SHALL leave the order unknown: it SHALL refuse on a store marker, SHALL NOT force a copy, and a takeover SHALL carry an unknown replica decision as it stands, so no publication drops it. `exomem store-mode status` and the doctor SHALL show the standing decision and whether this root holds, is displaced from or is refused by it.

A store-mode root SHALL refuse to serve when its claim is displaced or the decision order is unknown. The refusal SHALL name the offline rollback with `--export-held`. An unknown decision SHALL direct the owner to a compatible build first.

#### Scenario: Another state root refuses a store-mode vault
- **WHEN** a vault is migrated into store mode and a file-mode service starts on another state root over the same vault
- **THEN** the service refuses to start with `VAULT_STORE_ELSEWHERE` and names the rollback and the release command with the claim id

#### Scenario: Rollback releases the vault
- **WHEN** the vault is rolled back to file mode
- **THEN** the replica no longer says store and the file-mode service on the other state root starts

#### Scenario: A rollback that stopped before the replica said so finishes under its own command
- **WHEN** a rollback stops after it left store mode and before the replica under the vault says so, and the same command runs again, or the service starts
- **THEN** the replica no longer says store, also where the stop left no replica under the vault

#### Scenario: A replica that cannot be read does not block a file-mode vault
- **WHEN** the replica is absent or unreadable
- **THEN** a file-mode service starts, and status names the unreadable replica

#### Scenario: The newest decision wins at a takeover
- **WHEN** a root rolled back and its clear replica was not published, and another root then takes the lease from a replica that still says store, whether it adopts the replica or continues from its head
- **THEN** the root that rolled back starts, and its next hand-back publishes the clear replica, after which the other root starts

#### Scenario: A rollback that published does not undo a later claim
- **WHEN** a root rolled back and published the clear replica, another root then migrated, and the first root takes the lease again
- **THEN** the replica that it publishes still says store, and the first root refuses to start

#### Scenario: An old replica does not lock out a root that saw the newer decision
- **WHEN** a sync restores a replica that says store, older than a rollback that a root already merged
- **THEN** that root starts

#### Scenario: A second root does not migrate a vault that another root holds
- **WHEN** the replica says store and a root that does not hold the store runs `exomem store-mode migrate --apply`, even when its preflight read a replica that had not yet gained the claim
- **THEN** the command refuses with `VAULT_STORE_ELSEWHERE` and the vault stays in file mode on that root

#### Scenario: A claim that no replica carries installs nothing
- **WHEN** the publication of a migration's claim fails
- **THEN** the root stays in file mode, another root's migration succeeds, and one root holds the vault

#### Scenario: The owner releases a claim whose holder is gone
- **WHEN** the owner runs `exomem store-mode release --apply` on a refused root with the claim id that the refusal names, and no service holds the lease
- **THEN** the replica says file, the root starts, and a wrong claim id refuses without a change

#### Scenario: A holder that returns after a release is displaced
- **WHEN** the released holder starts or reports its status
- **THEN** the service refuses with `VAULT_STORE_CLAIM_DISPLACED` and status shows it displaced
- **AND** its offline rollback decides nothing over the release

#### Scenario: The active store cannot read the standing decision
- **WHEN** a store-mode root starts and either decision cannot be ordered
- **THEN** the service refuses with `VAULT_STORE_CLAIM_UNKNOWN` and names a compatible build

#### Scenario: A replica that has the marker and no decision is released as the legacy claim
- **WHEN** the replica says store without a decision, the root has none, and the owner runs `exomem store-mode release --apply --claim legacy`
- **THEN** the replica says file and the root starts

#### Scenario: A decision that this build cannot read survives a takeover
- **WHEN** the replica carries a store marker whose decision this build cannot read, and a refused root commits as the new tenure
- **THEN** the next publication still says store and the root still refuses to start

### Requirement: Freshness requirements follow store ownership
For files the store owns, the requirements that keep derived sidecars in step with Markdown on disk SHALL NOT apply in store mode; a change on disk to such a file SHALL follow the outside-edit requirement of this capability, and caches SHALL key on store revision. For vault content outside the store, those requirements SHALL keep applying in store mode as they do in file mode.

#### Scenario: An outside edit to a store-owned page goes through the base-revision check
- **WHEN** a projected page changes on disk in store mode
- **THEN** Exomem handles it as an outside edit through the base-revision check
- **AND** no sidecar reindex or graph correction runs against the on-disk bytes outside that check

#### Scenario: Vault content outside the store stays fresh
- **WHEN** a note outside the managed root changes on disk in a store-mode vault
- **THEN** its vault-scope lexical rows refresh as they do in file mode
- **AND** the note is not imported into the store

### Requirement: Store-mode names read the store
In store mode, the collision check for a new page name SHALL read the store and never the projected files. A name SHALL therefore be taken from the moment its write commits, whether or not projection has run.

The case-collision check SHALL ignore paths a move or deletion in the same commit vacates. It SHALL check only the paths that the commit newly occupies, so a case twin that the store already holds stays editable.

#### Scenario: Two quick creates that differ only in case
- **WHEN** two governed writes create pages whose titles differ only in case, and projection has not yet written the first page
- **THEN** the second page gets a numbered suffix
- **AND** the first page keeps its name

### Requirement: Store paths fold case
The store SHALL key each stored page path and binary path with one fold: Unicode NFC, then full case folding, of the whole path (`held_fs.vault_name_key`). Two stored paths are case twins when their keys are equal and their spellings differ, pages and binaries together. Two spellings of one folder, such as `Garden/a.md` beside `garden/b.md`, are twins too. Export, the migration preflight and the count SHALL decide twins with one function. The fold SHALL apply on every platform.

#### Scenario: A governed write adds no twin
- **WHEN** a governed write passes validation and its commit runs on a store that holds no twin
- **THEN** the store still holds no twin
- **AND** a twin that an outside edit on a volume that keeps case, or an older build, wrote stays stored and editable

#### Scenario: A folder split across a page and a binary is a twin
- **WHEN** a governed commit records the binary `files/chart.png` while the store holds the page `Files/a.md` (commit level)
- **THEN** the commit is refused with `CASE_COLLISION`, naming `files` and `Files`

### Requirement: A governed commit refuses a case twin of a path it newly occupies
A governed commit SHALL check each new page or binary path, each move destination and each folder spelling that these introduce. The store SHALL refuse a matching key with a different spelling that remains or that the commit adds, except under “Both spellings of a split folder accept matching subfolders” and “A store that already holds case twins stays usable”. The refusal SHALL use `CASE_COLLISION`. The store SHALL skip edits to existing paths and allow case-only renames.

#### Scenario: A create beside a page that differs only by case is refused
- **WHEN** a governed commit creates `Notes/foo.md` while the store holds `Notes/Foo.md` (commit level)
- **THEN** the commit is refused with `CASE_COLLISION`, naming `Notes/foo.md` and `Notes/Foo.md` and asking for another name
- **AND** the store's revision does not change

#### Scenario: A create in a folder that differs only by case is refused
- **WHEN** a governed commit creates `garden/b.md` while the store holds `Garden/a.md` (commit level)
- **THEN** the commit is refused with `CASE_COLLISION` and the error says to use `Garden/`
- **AND** nothing is stored

#### Scenario: Two new paths of one commit that twin each other are refused
- **WHEN** one governed commit creates `Notes/x.md` and `Notes/X.md`, which the store holds neither of (commit level)
- **THEN** the commit is refused with `CASE_COLLISION`

#### Scenario: A case-only rename succeeds in one commit
- **WHEN** one governed commit renames the page `Notes/foo.md` to `Notes/Foo.md`
- **THEN** the commit succeeds
- **AND** one commit that renames the folder `Garden` to `garden` with every page below it succeeds too

### Requirement: The case check's work does not grow with the store
The case check SHALL read rows by key. For each new path it SHALL read the rows that share its key, and for each new folder spelling the rows below its key range. The work SHALL depend only on the new paths, their depth and the rows in those key ranges. Within an existing split the check MAY read every row under the matching subfolder spelling. Unrelated paths SHALL add no work.

#### Scenario: A write costs the same when unrelated paths increase
- **WHEN** one create in a new folder, then one move of a 200-page folder, run on a store of 300 paths and on a store of 10,200 paths, both holding that folder
- **THEN** the check runs the same number of SQLite steps on both
- **AND** each query of the check searches the key index

### Requirement: Validation reads the same keys before any bytes land
The names function and folder steering SHALL read the keys of every spelling of a folder before any bytes land. A new folder whose key an existing folder holds SHALL be steered to the existing spelling, and a new file whose key an existing file holds SHALL take a numbered suffix. A door that takes a path from its caller SHALL refuse what the commit would refuse, with the commit's message, before any write. Of two concurrent writes that both pass, the commit SHALL refuse the second.

#### Scenario: A governed create in a third spelling is steered to an existing spelling
- **WHEN** a governed write creates `GARDEN/d.md` in a store that holds `Garden/a.md` and `garden/b.md`
- **THEN** the page lands in one of the two existing spellings, and the store gains no third spelling

#### Scenario: A name taken in the other spelling of a folder gets a numbered suffix
- **WHEN** a governed write names a file `chart.png` in `notes/`, and the store holds the binary `Notes/Chart.png`
- **THEN** the name is `chart-2.png`

#### Scenario: A binary that nothing has recorded yet keeps its name
- **WHEN** a person drops `chart.png` into `Notes/`, the importer has not recorded it yet, and a governed write names a file `chart.png` there
- **THEN** the name is `chart-2.png`, because a binary's bytes land on disk before the store records them

#### Scenario: An upload whose name differs only by case from a stored file is refused
- **WHEN** a person uploads `Survey/tide.txt` while the store holds `Survey/Tide.txt`
- **THEN** the upload is refused with `ARTIFACT_EXISTS`, naming the stored path and telling the person to choose another name
- **AND** no bytes of the upload land

#### Scenario: An explicit-path create in a folder that differs only by case lands in the stored spelling
- **WHEN** a governed create names `Notes/media/n.md` while the store holds only the binary `Notes/Media/x.png` below that folder
- **THEN** the page lands at `Notes/Media/n.md`, and the reply names that path

#### Scenario: An explicit-path create beside a twin in a split folder is refused before any write
- **WHEN** a governed create names `Notes/Garden/foo.md` while the store holds `Notes/Garden/Foo.md` and two pages in `Notes/garden/`
- **THEN** the create is refused with `CASE_COLLISION` before any store write, naming `Notes/Garden/Foo.md` and telling the person to choose another name

#### Scenario: An explicit-path move onto a stored twin is refused, and a case-only move is not
- **WHEN** a governed move sends a page to `Notes/Garden/foo.md` in the store above, and another move sends a page to the other-case spelling of its own name
- **THEN** the first move is refused with `CASE_COLLISION` before any store write, telling the person to choose another name
- **AND** the second move passes validation

### Requirement: New paths and merges take the stored folder spelling
A new page or binary SHALL take the stored spelling of each folder on its way. A folder is stored when the store holds a page or binary below it. A spelling only on disk SHALL count where the store holds none, for a file that exists as asked, or for a move that only respells its own folder. A merge SHALL use the canonical rule. A merge or move SHALL refuse a binary whose stored folder a twin on disk bars. A refusal SHALL name the twin only to a caller who may see it.

#### Scenario: A picture sent to a folder that only the disk shows lands in the stored spelling
- **WHEN** a governed create or move names `Notes/Garden/tulip.png`, the store holds a page or a binary only in `Notes/garden/`, and `Notes/Garden/` stands on disk with more files
- **THEN** the picture lands at `Notes/garden/tulip.png`, on disk and in the store

#### Scenario: A merge folds a folder that only the disk shows into the stored spelling
- **WHEN** the store holds one page in `Notes/garden/`, and `Notes/Garden/` stands on disk with more files that are not pages
- **THEN** the path-variants preview names `garden` as canonical, moves those files into it and blocks no stored page

#### Scenario: A merge fills the declared folder that only the disk shows
- **WHEN** the store holds pages only in `Notes/insights/`, and the declared `Notes/Insights/` stands empty on disk
- **THEN** the merge moves every page into `Notes/Insights/`, in the store and on disk, and removes `Notes/insights/`
- **AND** a governed move of one page to `Notes/Insights/` outside the merge is still refused with `CASE_COLLISION`

#### Scenario: A folder on disk that bars the stored folder is named
- **WHEN** the store holds `Notes/garden/` with no folder on disk, and `Notes/Garden/` stands there with files that are not pages
- **THEN** the preview lists each of those files as blocked with `PATH_VARIANT_EXISTS`, naming `Notes/Garden`
- **AND** a move of a binary into the folder is refused with the same code before any commit
- **AND** a caller who may not see the twin hears that the path is unavailable without its spelling

### Requirement: A blocked merge does not open a folder spelling
Only a merge MAY open the canonical spelling beside a stored one. A known blocker SHALL stop a merge that opens a new spelling before any change. Its preview SHALL name the blocker and omit apply. A merge into an existing stored spelling MAY skip refused moves. An interrupted merge MAY leave a split. Its report SHALL say what moved and what is left and tell the caller to preview and repeat the merge.

#### Scenario: A missing file blocks a move into a new spelling
- **WHEN** the store holds files only under one spelling, the merge picks a different spelling, and a file cannot move
- **THEN** the preview names the blocker, says nothing will move, and omits the apply call
- **AND** an apply leaves the store unchanged
- **AND** repeating the merge reports the same blocker while the files stay as they are

#### Scenario: The vault is busy after the first move
- **WHEN** the first move opens the canonical spelling and the vault stays busy before the next move
- **THEN** the merge reports the move it made, the work left, and why it stopped
- **AND** repeating the merge from a fresh preview finishes the split once the vault is free

### Requirement: Case keys arrive without a schema revision
The store SHALL keep the keys in a side table with one row for each stored page and binary path, and SHALL add no column to the page or binary tables. It SHALL create the table without a schema revision, so a build without it still serves the store. At start, before it serves a write, it SHALL add the keys that a path lacks and drop those of a path that is gone, and SHALL rebuild every key when the fold or its Unicode data changes. A backfill SHALL NOT fail on case twins.

#### Scenario: A build without the table changes pages, and the next start catches up
- **WHEN** a build that predates the table creates one page and deletes another, and a build with the table then starts on the store
- **THEN** the store starts, keys the new page and drops the key of the deleted page before it serves a write

### Requirement: Both spellings of a split folder accept matching subfolders
The store SHALL allow an ordinary write or a merge to open a matching subfolder when only an ancestor differs in case. Both ancestor spellings SHALL already exist before the write. A difference in the subfolder name itself SHALL still count as a new split.

#### Scenario: A merge opens a matching subfolder under an existing split
- **WHEN** the store holds `Garden/a.md`, `garden/Trip/b.md` and `garden/Trip/c.md`
- **AND** a governed move takes `garden/Trip/b.md` to `Garden/Trip/b.md`
- **THEN** the move succeeds while `garden/Trip/c.md` remains
- **AND** a new file under `Garden/Trip/` also passes the folder check
- **AND** opening `Garden/TRIP/` instead fails with `CASE_COLLISION`

### Requirement: A store that already holds case twins stays usable
A store with twins SHALL start and allow writes in either spelling, moves into the canonical spelling and commits that move both twins. It SHALL refuse a third spelling of the differing folder name or a new file twin. `store-mode status` and the doctor SHALL report the count as of the last key refresh, with the pairs and fix. Without keys they SHALL report an unknown count.

#### Scenario: A store that already holds case twins starts and stays usable
- **WHEN** a store that an older build wrote holds `x.md` beside `X.md` and `Garden/a.md` beside `garden/b.md`, all with no keys
- **THEN** the store starts and fills in the keys
- **AND** `store-mode status` names both pairs
- **AND** an edit of `garden/b.md` and a governed create at `garden/c.md` succeed
- **AND** a commit that creates `GARDEN/d.md` is refused with `CASE_COLLISION` (commit level)

#### Scenario: A path-variants move into the canonical spelling succeeds
- **WHEN** a path-variants apply moves `garden/b.md` to `Garden/b.md` in a store that holds both folders
- **THEN** the move succeeds
- **AND** the next `store-mode status` no longer counts the pair that the move resolved

#### Scenario: A folder that holds twins goes to the trash and comes back
- **WHEN** a store holds `Twins/X.md` beside `Twins/x.md` and `Twins/Garden/a.md` beside `Twins/garden/b.md`, and a person trashes the folder `Twins` and then recovers it
- **THEN** both succeed, and both pairs keep their spellings in the trash and after the recovery

#### Scenario: A commit that moves part of each spelling of a split folder into a new folder is refused
- **WHEN** a store holds `Garden/a.md` and `Garden/c.md` beside `garden/b.md` and `garden/d.md`, and a governed commit moves only `Garden/a.md` and `garden/b.md` into the new folder `Moved/`
- **THEN** the commit is refused with `CASE_COLLISION`, because the old pair stays and the moves add another (commit level)

#### Scenario: Two spellings trashed within one second take trash names that differ by more than case
- **WHEN** a person trashes `Twins/X.md` and then `Twins/x.md` within one second
- **THEN** both deletes succeed, and the second trash name takes a numbered suffix

#### Scenario: The count follows the store
- **WHEN** a store holds one pair, and a write deletes one page of that pair
- **THEN** the next `store-mode status` counts no twin

#### Scenario: A store without case keys is not counted yet
- **WHEN** `store-mode status` or the doctor reads a store that holds no case keys, because no build with them has opened it
- **THEN** the figure is `unknown` and the doctor says the twins are not counted yet and asks for a restart
- **AND** the doctor reports no store failure

#### Scenario: A twin that shares one file with the other spelling stays held without a choice
- **WHEN** the filesystem folds case, the store holds `x.md` and `X.md`, and the projector holds `X.md` because its file holds the bytes of `x.md`
- **THEN** the held item lists no resolution and names `x.md`
- **AND** a keep-mine or keep-store resolution of it is refused with `CASE_COLLISION`, and neither page nor the file changes

#### Scenario: A governed move of the held twin to a name of its own ends the hold
- **WHEN** the projector holds `X.md` as above, and a governed move sends `X.md` to `X twin.md`
- **THEN** the hold ends, and `X twin.md` holds the moved page's text as the store holds it
- **AND** `x.md` keeps its stored bytes and its file, and the projector deletes no file

### Requirement: The migration preflight refuses case twins
The migration preflight SHALL refuse a vault that holds case twins, a folder split included, with `CASE_COLLISION`. The owner's command SHALL name up to five pairs, count the rest, and name the rename that resolves them: the path-variants merge, or a hand rename where path-variants declines. The dry run, the managed upgrade and the first-start migration SHALL each run it, and the vault SHALL stay in file mode. Service output SHALL name no page in a refusal of the pages' move.

#### Scenario: A vault with a folder split keeps file mode at migration
- **WHEN** `store-mode migrate` runs a dry run on a vault that holds `Notes/Research Food/` and `Notes/Research food/`
- **THEN** it refuses with `CASE_COLLISION`, naming the pair and the path-variants merge
- **AND** the vault stays in file mode

#### Scenario: Names that fold to one key are a pair
- **WHEN** the dry run finds `Notes/Straße.md` beside `Notes/STRASSE.md`
- **THEN** it refuses with `CASE_COLLISION`, naming the pair and a hand rename

### Requirement: An outside edit imports at the person's path, case twin or not
An outside edit, a binary included, SHALL import at the person's path although it makes a case twin, and the case check SHALL NOT refuse it. The twin SHALL show in the count and in the audit's path-variants finding. Where the filesystem folds case, a person's case-only rename of a stored page SHALL import as a move when both spellings open one file that holds the stored bytes, and otherwise SHALL lose no byte. A projected case-only move SHALL leave one file and no hold.

#### Scenario: An outside file beside a stored page that differs only by case imports
- **WHEN** an import sweep finds an outside `Notes/foo.md` beside the stored `Notes/Foo.md`, and another changed file
- **THEN** `Notes/foo.md` imports as a page, and so does the other file
- **AND** `store-mode status` names the pair

#### Scenario: A case-only folder rename imports without a hold
- **WHEN** a person renames the folder `Garden` to `garden` where the filesystem folds case, and the sweep imports its pages one rename at a time
- **THEN** every page lands under `garden/` and none becomes a held delete

#### Scenario: A person's case-only rename imports as a move on a filesystem that folds case
- **WHEN** a person renames `foo.md` to `Foo.md` where the filesystem folds case, and the file keeps its bytes until the import
- **THEN** the store records a move of the stored page
- **AND** the vault holds one page, not two

#### Scenario: A case-only rename followed by an edit imports as an edit and a new page
- **WHEN** a person renames `foo.md` to `Foo.md` where the filesystem folds case, then edits the file before the import
- **THEN** the stored `foo.md` takes the edit, and `Foo.md` imports as a new page with the same bytes
- **AND** no hold is made, and the count shows the pair

### Requirement: Store mode becomes the default behind named gates
Once the owner's vault has switched, restricted callers get file mode's answers, store paths fold case, the outcome evaluation shows no loss and every command that refuses a self-hosted store-mode vault is served or retired, a release SHALL make store mode the default. `exomem init` SHALL then create a store-mode vault where `store-mode migrate` admits it, its own coordinator lease and the operator credential are set and no setting says no, else a file-mode vault with the reason.

#### Scenario: A vault with an enrolled catalog keeps file mode when the default flips
- **WHEN** a managed upgrade after the default flip finds a file-mode vault whose governance store is at schema v4
- **THEN** the vault stays in file mode with `VAULT_STORE_GOVERNANCE_CATALOG`, and the refusal names `governance-schema downmigrate`

#### Scenario: A new vault works when its move to the store fails
- **WHEN** `exomem init` runs with a configured coordinator that does not answer
- **THEN** it creates a working file-mode vault and exits 0
- **AND** it reports file mode and the reason

#### Scenario: A new vault stays in files where its owner said no
- **WHEN** `exomem init` runs with `EVERMATTER_KEEP_VAULT_IN_FILES` set to anything but an empty or off value
- **THEN** it creates a working file-mode vault, exits 0 and names the setting as the reason

#### Scenario: A machine without the preconditions gets a file-mode vault and the reason
- **WHEN** `exomem init` runs without a lease coordinator or without the operator credential
- **THEN** it creates a working file-mode vault and exits 0
- **AND** it reports file mode and names what is missing

#### Scenario: A second vault does not take the fence of the vault that the settings name
- **WHEN** `exomem init`, `store-mode migrate --apply` or `collections migrate --apply` runs for one vault while `EVERMATTER_VAULT_PATH` names another
- **THEN** no store is created and the vault stays in files, with the reason and what to set
- **AND** the vault that the settings name can still save

#### Scenario: Windows keeps file mode until its acceptance passes
- **WHEN** `exomem init` runs on native Windows before Windows acceptance passes
- **THEN** it creates a file-mode vault

### Requirement: A managed upgrade migrates a file-mode vault
From the release that makes store mode the default, a managed upgrade SHALL migrate a file-mode vault, where `store-mode migrate` admits store mode, after a complete product-backup snapshot to a reachable target. It SHALL find a knowable refusal while the new worker runs, without a second stop. A refusal or a failed verification SHALL leave file mode and report why. An owner SHALL be able to decline for one upgrade. Rollback SHALL remain until file mode retires.

#### Scenario: A move that cannot succeed costs no second stop
- **WHEN** the new worker runs and the vault has no configured backup, or another check of the move refuses
- **THEN** the upgrade records `refused` with the reason
- **AND** the worker is not stopped again

#### Scenario: A vault without a recent complete backup is not stopped again
- **WHEN** the last recorded backup failed, is partial, or is older than two of the backup's intervals
- **THEN** the upgrade records `refused`, and the reason names `evermatter backup run`
- **AND** the worker is not stopped again

#### Scenario: A move that commits before the worker fails has a way out
- **WHEN** the pages are in the store and the worker does not become ready, or the supervisor died during the move
- **THEN** `store-mode rollback` returns the vault to files
- **AND** the resume serves it from files and does not move it again

#### Scenario: The owner reads what happened to the vault
- **WHEN** `scripts/upgrade.sh` finishes on a release that makes store mode the default
- **THEN** it prints whether the vault moved, stayed in files with the reason, was declined, or is unknown, and what is in the store
- **AND** a vault that is in the store is never said to stay in files, also after a decline or without an operator credential
- **AND** it is unknown when the vault's mode could not be read

#### Scenario: The second stop holds only the backup and the move
- **WHEN** the upgrade moves a vault whose backup check, retention and sampled restore are due
- **THEN** it takes the snapshot and leaves the other work to the backup's own schedule

#### Scenario: A failed move reports what really moved
- **WHEN** the migrator fails or runs out of time
- **THEN** the upgrade reads the vault's records and reports whether the pages are in the store and how many collections are
- **AND** it reports unknown when they cannot be read

#### Scenario: A move that fails inside the collections step
- **WHEN** a default move fails after its store is in place and before the vault's marker is written
- **THEN** its process finishes that step once before the service starts
- **AND** when the step fails again, the upgrade says that collections can refuse to be read or saved, and where the steps are that finish it

#### Scenario: A move that stops while it swaps the collection store
- **WHEN** a default move is killed while it puts its store in place of a live collection store, on a filesystem with hard links
- **THEN** the live name holds either the store from before the move or the new store at every point of the swap, and the next move does not need an owner to rename a file
- **AND** where no live store is left beside a superseded one, the upgrade says which file to rename back, and where the steps are

#### Scenario: A resume keeps the owner's no
- **WHEN** the owner declined the move and the upgrade stopped before it stopped the worker
- **THEN** its resume does not move the vault

#### Scenario: A failed verification at upgrade keeps file mode
- **WHEN** a managed upgrade migrates a vault and the staged store differs from a fresh derivation
- **THEN** the vault stays in file mode
- **AND** the upgrade reports the differing tables

#### Scenario: A vault with case twins keeps file mode at upgrade
- **WHEN** a managed upgrade finds `Notes/Research food` beside `Notes/Research Food`
- **THEN** the migration preflight refuses with `CASE_COLLISION` and gives the owner the dry-run command without including the pair in the service output
- **AND** the vault stays in file mode

### Requirement: A managed upgrade does not move a vault against its owner or without end
A setting in the service environment SHALL keep a vault in files at every managed upgrade, and SHALL NOT bind the owner's own command. A resume SHALL NOT repeat a move that its upgrade began. An upgrade SHALL NOT begin a move whose expected downtime is above its limit. After three moves of the same vault and state directory without a commit or the migrator's own refusal or error, further managed upgrades SHALL leave the pages in files and give the owner the offline move command.

#### Scenario: A move that ends its supervisor every time does not keep the service down
- **WHEN** the supervisor died during a move that had not committed, and the operator resumes the upgrade
- **THEN** the release serves the vault from files, without a second attempt at the move
- **AND** the record says that the move began and was not repeated

#### Scenario: An interrupted move reaches its attempt limit across upgrades
- **WHEN** three supervisors are interrupted during the move before it commits, and each upgrade resumes in file mode
- **THEN** a fresh upgrade leaves the verified worker running in file mode after its first start and gives the owner the backup and offline move commands
- **AND** a refusal or error that the migrator itself reports does not use up an attempt, and a timeout or a killed migrator does

#### Scenario: An owner says no once
- **WHEN** the service environment sets `EVERMATTER_KEEP_VAULT_IN_FILES` to anything but an empty or off value
- **THEN** no upgrade stops the worker for a move, and the reason is `VAULT_STORE_KEPT_IN_FILES`
- **AND** the owner's own `store-mode migrate --apply` still moves the vault, also when it has no collection store yet

#### Scenario: A move that cannot fit its limit is not begun
- **WHEN** the expected downtime of the move is above the supervisor's limit
- **THEN** the upgrade records `refused`, names a backup and then the owner's own command, and does not stop the worker again

#### Scenario: A missing credential does not hide the owner's choice
- **WHEN** the owner keeps the vault in files or rolled it back, and the service has no operator credential
- **THEN** the recorded reason is the owner's choice

### Requirement: A rolled-back vault stays in file mode
After a completed `store-mode rollback`, no default step on the same state root SHALL move the vault again. The step SHALL refuse with `VAULT_STORE_ROLLED_BACK` and name the owner's command. An explicit `store-mode migrate` SHALL still move the vault and SHALL end that state.

#### Scenario: The next upgrade leaves a rolled-back vault alone
- **WHEN** a managed upgrade finds a vault whose last mode change was a rollback
- **THEN** it takes no backup and moves nothing
- **AND** the reason names `store-mode migrate`

### Requirement: A vault with an unfinished source erasure does not enter store mode
Store mode holds no record of an erasure that file mode began. So every migration into store mode SHALL refuse with `VAULT_STORE_SOURCE_ERASURE_IN_USE` while an admitted erasure is unfinished or its record cannot be read. The refusal SHALL come before anything moves. An erasure policy that enables a system SHALL NOT refuse the move, because store mode erases a captured Source itself.

#### Scenario: An unfinished erasure keeps the files
- **WHEN** an admitted erasure is unfinished and the owner's command, `init`, an upgrade or a Cloud cell's start step starts the move
- **THEN** it refuses with `VAULT_STORE_SOURCE_ERASURE_IN_USE`
- **AND** neither pages nor collections move

#### Scenario: Enabled erasure does not keep the files
- **WHEN** the environment's policy enables a system and no admitted erasure is unfinished
- **THEN** the migration goes on

### Requirement: An outside-edit import gets name advice, not a hold
When an outside-edit import runs, Exomem SHALL run the vocabulary and folder steps on it as advice. After the file's bytes have been stable for 2 s, a folder name those steps would steer, or a term that needs a vocabulary decision, SHALL raise one review item per path and suggested spelling, naming the registered spelling. The import SHALL keep the person's bytes. Exomem SHALL NOT hold an outside edit only for a name.

#### Scenario: An Obsidian move into a case-variant folder imports with a review item
- **WHEN** a person moves a page in Obsidian into `Notes/Research food` while the vault holds `Notes/Research Food`
- **THEN** the move imports at the person's path
- **AND** a review item names `Notes/Research Food`

### Requirement: A build after file mode retires migrates a file-mode vault at first start
A build released after file mode retires SHALL migrate a file-mode vault at its first start, after a backup, through the verified migration. When the migration refuses at any step, including its preflight, the build SHALL refuse to serve, and the refusal SHALL name the migration's refusal and the last release that serves file mode. The migration and the lexical builder SHALL remain in that build.

#### Scenario: A skipped-release vault migrates at first start
- **WHEN** a vault last served by a file-mode release starts on a build released after file mode retires
- **THEN** the build backs the vault up and migrates it
- **AND** it serves the vault in store mode

#### Scenario: A refused migration names the way back
- **WHEN** that first-start migration refuses at its preflight
- **THEN** the build serves nothing
- **AND** its refusal names the migration's reason and the last release that serves file mode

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

A row SHALL answer a request only while its path and hash match the page at the request's snapshot, its epoch equals the request's epoch, which the request takes from the same basis that wrote the rows, over the resolved vault root, its parent hash matches the parent's current hash, and its path is not in the scope-set queue. A stale row SHALL never answer.

#### Scenario: A parent change re-derives its children

- **WHEN** a commit changes the bytes of a parent that a part or frame inherits scope from
- **THEN** the parent's derivation adds the children's paths to the scope-set queue and queues no derivation intent
- **AND** a filtering caller finds the children absent until the scope-set pass re-derives their rows

#### Scenario: A parent derived again from unchanged bytes keeps its children answering

- **WHEN** a registry, owner or parser pass derives a parent again and the parent's bytes did not change
- **THEN** the parent's derivation adds no child whose row was derived against those bytes to the scope-set queue
- **AND** each child's row answers as it did before the pass

### Requirement: A change to a page's effective classes queues its row

The store transaction that changes a page's effective sensitivity classes, as `derive-sensitivity-lineage` defines them, SHALL add the page's path and the paths of its scope children to the scope-set queue, so the queue check of the currency proof refuses the row until the scope-set pass re-derives it. The row SHALL record the page's lineage generation in `sensitivity_generation` for inspection only; no read SHALL probe it.

#### Scenario: An inherited class arrives with no byte change

- **WHEN** a derivation gives a note a new inherited class and the note's bytes do not change
- **THEN** the same transaction adds the note's path to the scope-set queue
- **AND** a filtering caller finds the note absent until the scope-set pass re-derives its row with the new class

#### Scenario: A parent's class rises with no byte change

- **WHEN** a derivation raises a parent's effective classes and the parent's bytes do not change
- **THEN** the same transaction adds the parent's scope children to the scope-set queue
- **AND** a filtering caller finds a part absent until the scope-set pass re-derives its row

### Requirement: The stale route covers only a simple page whose epoch moved

The stale route SHALL apply only to a simple page, one whose admission fact `simple` is 1, whose admission facts are current and whose row fails only the epoch check. Under a class policy it SHALL take the page's stored effective classes. It SHALL evaluate the stored subject through the membership evaluation and recompute no recall-exclusion flag. It SHALL read no page and run no SQL.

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

#### Scenario: A page with unproven lineage is absent on every route

- **WHEN** under a class policy a page's effective classes are unproven
- **THEN** it is absent for a filtering caller
- **AND** the stale route never evaluates it

#### Scenario: A grant or tombstone applies without a rebuild

- **WHEN** a caller uses a session grant bound to a path and a fingerprint, presents another purpose or audience, or reads after a tombstone
- **THEN** the next request builds its admitted view with that change and the result follows it
- **AND** no stored row changes and no pass starts

### Requirement: A page without an answering row is a named exception or absent

A page that the stale route does not cover SHALL be a named exception, decided by the per-path chain before the request's first governed statement, or absent for a filtering caller until the store derives its row. A named exception's level SHALL replace any row level for that page. No governed view SHALL release a page that has no current row unless the page is a named exception for the caller.

#### Scenario: Three cases are absent until derived

- **WHEN** a filtering caller reads a page with a pending derivation intent, a page with unproven lineage under a class policy, or a part, frame or inheriting page whose row fails its proof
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
