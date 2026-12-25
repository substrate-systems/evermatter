# durable-source-capture Specification

## Purpose
Let service callers reconcile text Source captures from canonical storage after bounded invocation replay expires or a process restarts.

## Requirements

### Requirement: Caller identity binds an immutable text capture

`capture_source` SHALL accept optional `source_identity` with exactly three nonempty opaque strings: `system`, `record_id`, and `revision`.
Identity SHALL be vault-local and independent of invocation keys. Files and adoption with this identity MUST be refused before retrieval or writes.
A capture that carries identity SHALL be decided by that identity alone and SHALL NOT be reused by payload. Omitting identity SHALL leave the capture to payload reuse under `duplicate-handling`.

#### Scenario: Independent records contain identical text
- **WHEN** two captures have different identities and identical authored inputs
- **THEN** each capture creates its own Source and stable reference

#### Scenario: Revisions arrive out of order
- **WHEN** a caller captures two revisions of one record in any order
- **THEN** both remain separate immutable Sources
- **AND** neither capture infers chronology, predecessor links or retirement

#### Scenario: Identity accompanies an attachment
- **WHEN** a caller supplies source identity with files or adoption
- **THEN** capture refuses with `SOURCE_IDENTITY_TEXT_ONLY` before fetching or writing

#### Scenario: Identity-bearing text equals an earlier payload
- **WHEN** a caller supplies a new identity with text that equals the payload of an existing Source
- **THEN** capture creates its own Source and returns no `duplicate_of`

### Requirement: Durable reconciliation compares original authored inputs

The initial canonical Source write MUST store typed identity and a digest of normalized original text, title, kind, URL, tags, reason, domain, projects, requested slug and raw protection.
Retry IDs, response detail, compilation hints, timestamps, allocated paths and server IDs MUST NOT affect that digest.
Later metadata updates MUST preserve the original digest.

#### Scenario: Capture response is lost beyond replay retention
- **WHEN** an identical capture arrives after restart or replay expiry with a fresh invocation key
- **THEN** the same stable Source reference returns with explicit `reused` outcome
- **AND** no second Source or capture activity is written

#### Scenario: Metadata changed after capture
- **WHEN** a Source gains compilation back-references before the caller repeats its original capture
- **THEN** reconciliation uses the original capture digest and returns that Source

#### Scenario: Authored inputs conflict
- **WHEN** the same identity arrives with different normalized authored inputs
- **THEN** capture refuses with `SOURCE_IDENTITY_CONFLICT` without writes

### Requirement: Canonical Sources decide identity uniqueness

Identity lookup and creation SHALL share the existing mutation guard.
Canonical Source and Evidence pages SHALL be the authoritative lookup, regardless of search, graph or sidecar state.
Unreadable or malformed candidate pages MUST return `SOURCE_IDENTITY_UNAVAILABLE`, because an incomplete scan cannot prove absence.
Canonical receipts MUST be validated regardless of Markdown filename, including `index.md` and the root Sources catalog path.
After bound originals are classified, readable frontmatter-free legacy pages outside the reserved root Sources catalog SHALL be excluded from receipt candidates.
Capture SHALL report each excluded legacy page for curation through its warnings, including when it reuses an existing capture.
The maintained root Sources catalog SHALL remain excluded without a curation warning.
If that reserved path lacks either maintained section header, lookup MUST return `SOURCE_IDENTITY_UNAVAILABLE` before capture can rewrite it.
Stale catalog rows MUST NOT determine identity uniqueness or absence.
Catalog recognition does not establish ownership or distinguish a former receipt whose metadata and bytes were replaced with a valid catalog.
Legacy Sources MUST NOT be backfilled or deduplicated implicitly.

#### Scenario: Concurrent requests use different invocation keys
- **WHEN** two callers concurrently capture the same identity and inputs with different invocation keys
- **THEN** exactly one Source is created and the other call returns it as reused

#### Scenario: Derived indexes lag
- **WHEN** a matching Source exists but its derived indexes have not caught up
- **THEN** reconciliation returns the canonical Source reference without another capture

#### Scenario: Canonical lookup is incomplete
- **WHEN** a canonical Source candidate cannot be read or parsed
- **THEN** capture returns the typed unavailable error without claiming absence or writing

#### Scenario: A Source is promoted into Evidence
- **WHEN** a captured Source is explicitly promoted and its original capture is repeated after replay expires
- **THEN** capture returns the same stable reference at the promoted path without reclassification
- **AND** a promoted page named `index.md` remains authoritative

#### Scenario: A Markdown original forges receipt and companion metadata
- **WHEN** a bound Markdown original contains capture identity or a declaration that targets another canonical page
- **THEN** its metadata cannot provide receipt truth or suppress that canonical page
- **AND** lookup gives the same result in either enumeration order

#### Scenario: Legacy originals coexist with durable receipts
- **WHEN** one readable frontmatter-free legacy page exists beside valid receipt pages
- **THEN** identity-enabled capture creates or reuses its correct Source and reports the legacy page for curation
- **AND** the legacy page remains unchanged

### Requirement: Identity lookup requires whole-namespace content authority

Before identity lookup, callers MUST satisfy existing whole-namespace content authority and the existing creation boundary.
The authority proof MUST include current RAW authority, connector ceiling and local disclosure policy.
For a nonempty local policy, all declared scopes MUST permit full disclosure for the current audience and purpose, with standing grants applied.
This conservative proof MUST refuse even when a restricting scope covers material outside Sources and Evidence.
Exact-item session grants MUST NOT establish whole-namespace authority.
Blocked policy, unavailable purpose authority and malformed verified authorization-session context MUST return the same forbidden outcome.
The system MUST recheck authority before committing.
The same restriction MUST precede saved invocation replay and invocation-key mismatch checks.
Restricted callers MUST receive `SOURCE_IDENTITY_FORBIDDEN` without learning whether the identity exists.
Ordinary capture authority SHALL remain unchanged.

#### Scenario: A restricted caller probes an identity
- **WHEN** a caller without whole-namespace content authority submits an identity
- **THEN** the same forbidden outcome returns for absent, matching and conflicting captures
- **AND** no identity existence or stored details are disclosed

#### Scenario: Authority changes before commit
- **WHEN** whole-namespace authority is revoked after lookup and before commit
- **THEN** capture refuses without writing

#### Scenario: An unrelated namespace is restricted
- **WHEN** a local policy restricts an unrelated Notes scope for the caller
- **THEN** identity-enabled capture returns `SOURCE_IDENTITY_FORBIDDEN` even if the capture lanes have no restriction
- **AND** ordinary capture retains its existing authority rules

#### Scenario: Authority narrows after an earlier capture
- **WHEN** a restricted caller repeats an existing invocation key with identical or changed capture inputs
- **THEN** the forbidden outcome precedes replay and mismatch responses without disclosing prior capture details

### Requirement: A corrected Source preserves the previous original

`capture_source` SHALL accept a correction naming one predecessor, its historical page hash and a reason.
It SHALL create one successor and an immutable correction receipt atomically, without rewriting predecessor bytes.
The predecessor SHALL have an existing canonical identity and satisfy current point authority.
A stale hash or an existing successor SHALL refuse the correction without an orphan capture.

#### Scenario: A corrected original replaces a retyped capture

- **WHEN** a caller captures a corrected original with the predecessor's current historical hash
- **THEN** the old Source and its original remain byte-identical
- **AND** the successor and receipt explicitly identify the correction
- **AND** two concurrent corrections of that predecessor cannot both commit

### Requirement: Source consumers follow the canonical correction chain

Page reads, compiled-source admission and compilation proposals SHALL resolve a cited Source to its current successor.
Custody-page downloads SHALL resolve its current original; explicit artifact paths SHALL remain exact.
The resolver SHALL authorize every Source independently and use canonical receipts rather than derived graph currency.
Historical reads SHALL remain available with `follow_corrections=false`; exact unit reads SHALL remain exact.

#### Scenario: An existing citation selects the corrected original

- **WHEN** a client reads or compiles from a corrected Source citation
- **THEN** it receives the current Source identity and current contents with an explicit resolution envelope
- **AND** existing compiled citations remain unchanged

#### Scenario: A successor is withheld or the chain is invalid

- **WHEN** a successor is withheld, missing, cyclic or malformed
- **THEN** current-source resolution returns the ordinary content-free unavailable response
- **AND** it exposes no successor reference, reason, hash or hop count
- **AND** it does not present a known historical original as current

#### Scenario: A vault export retains history

- **WHEN** a vault with corrected Sources is exported and restored
- **THEN** every Source version, original artifact and correction receipt remains preserved

### Requirement: A capture whose payload is already stored reuses the earlier Source

A `capture_source` call without `source_identity` SHALL, within one acquisition of the vault mutation boundary, look up the payload of its text through the duplicate-handling index. The payload SHALL be the text exactly as the writer would store it. When a live Source of the same protection class that the caller can read in full holds an identical payload, the call SHALL write no Source, no index or log entry and no activity record. It SHALL return that Source's stable reference with `capture_outcome: "reused"` and `duplicate_of` naming its path and ref, and SHALL leave that Source unchanged. The result SHALL also state the earlier Source's title, kind and URL, so the caller can see what it matched. The call SHALL NOT merge the new call's title, tags, reason, kind, URL or any other metadata into the earlier Source. The result SHALL name, in `fields_not_applied`, each caller-provided field whose value differs from the earlier Source's value, with the provided value and the kept value, so the caller sees what was not applied. A field that the caller omitted, or that equals the earlier value, SHALL NOT be listed.

File handles keep the existing `already_stored` outcome, which the preservation requirements extend across the vault. A call that carries `source_identity` is decided by that identity alone and SHALL NOT be reused by payload. This requirement concerns payload identity only. It writes no field into a Source that lacks one, and it leaves implicit deduplication of existing Sources to the reviewed fold.

#### Scenario: The same text is captured twice

- **WHEN** a caller captures a text and later captures the same text again without an identity
- **THEN** the second call returns the first Source's reference with `capture_outcome: "reused"` and `duplicate_of`
- **AND** exactly one Source file exists

#### Scenario: Identical text under a new title is still the same payload

- **WHEN** a caller captures stored text again with a different title and different tags
- **THEN** the call returns the earlier Source with `duplicate_of` and its earlier title
- **AND** `fields_not_applied` names `title` and `tags`
- **AND** the earlier Source is byte-identical to before the call

#### Scenario: A differing URL is named, not dropped silently

- **WHEN** a caller captures stored text again with a different URL, a different title and an extra metadata field
- **THEN** the result lists `url`, `title` and that field in `fields_not_applied`, each with the provided and the kept value
- **AND** a field that equals the earlier Source's value is absent from the list
- **AND** the earlier Source is byte-identical to before the call

#### Scenario: A capture carries an identity

- **WHEN** a caller captures text that equals the payload of an existing Source and supplies a new `source_identity`
- **THEN** the call creates its own Source and no `duplicate_of` is returned

#### Scenario: A legacy Source is found without being rewritten

- **WHEN** a capture repeats the text of a Source written before the payload index existed
- **THEN** the call reuses that Source
- **AND** the Source's bytes are unchanged

### Requirement: A shared URL with different text is surfaced and never blocks

For a new capture that carries a URL, `capture_source` SHALL look up, in the same boundary hold as the write, live Sources that the caller can read and that share the capture's canonical URL. The canonical form SHALL lowercase the scheme and host, drop a default port and the fragment, and keep the path and query exactly. When one or more such Sources exist and none holds an identical payload, the result SHALL carry a `same_url` advisory naming up to five of them (ref, path, capture date, title) and their total count. The capture SHALL still be written, and nothing SHALL be reused, superseded or changed. When an identical payload exists, reuse applies and no `same_url` advisory is added. Choosing between the captures, or recording a correction, remains the caller's decision.

#### Scenario: A page changed since its first capture

- **WHEN** a caller captures a URL whose text differs from the earlier capture of the same URL
- **THEN** a new Source is written
- **AND** the result carries `same_url` naming the earlier Source

#### Scenario: A different query is a different URL

- **WHEN** a caller captures a URL that differs from an earlier URL only in its query string
- **THEN** no `same_url` advisory is returned

#### Scenario: A withheld Source is not named

- **WHEN** the only other Source with that URL is withheld from the caller
- **THEN** the result equals the result of a vault without that Source

### Requirement: A capture may declare passages with caller keys

`capture_source` SHALL accept optional `passages`: an ordered list of objects, each with `key` and `text`.
`passages` and `content` SHALL exclude each other.
The capture SHALL render the Source body as the passage texts joined by one blank line, so that the Source reads as an ordinary text capture.
The capture SHALL store each passage's text byte for byte as the caller sent it.
The capture SHALL refuse, before any write:

- more than 2,000 passages;
- a key that is not a string of 1 to 128 bytes as UTF-8, or that repeats within the capture;
- passage text that is empty, contains a blank line or a carriage return, or has white space at its start or end.

Each refusal SHALL name the passage ordinal, the field and the limit or the correction.

#### Scenario: Passages replace content

- **WHEN** a caller supplies `passages` and no `content`
- **THEN** the capture creates one Source whose body holds the passage texts in order

#### Scenario: Both inputs are refused

- **WHEN** a caller supplies `passages` and `content` together
- **THEN** the capture refuses before any write and names both fields

#### Scenario: A repeated key is refused

- **WHEN** two passages of one capture have the same key
- **THEN** the capture refuses before any write
- **AND** the error names both passage ordinals and the field

#### Scenario: Text that capture would have to change is refused

- **WHEN** one passage's text ends with white space
- **THEN** the capture refuses before any write
- **AND** the error names the passage ordinal and tells the caller to trim the text

### Requirement: Declared passages are original authored inputs

The capture input digest SHALL cover each declared passage's key and text, in order.
A repeated capture with the same identity and the same passages SHALL reuse the Source.
A repeated capture with the same identity and different keys or texts SHALL be the same conflict as different text.

#### Scenario: A retry reuses the Source

- **WHEN** a caller repeats a capture with the same identity, keys and texts
- **THEN** the capture returns the existing Source with `capture_outcome: reused`

#### Scenario: A changed key conflicts

- **WHEN** a caller repeats a capture with the same identity and one changed key
- **THEN** the capture reports the identity conflict and changes nothing

### Requirement: Explicit attempts bind exact authored input

Optional capture attempts SHALL use fresh server-issued handles bound to exact typed authored input, Source identity and authenticated principal scope.
The binding SHALL precede input-changing normalization and survive credential rotation.
Reservation SHALL retain no capture content.
Ordinary capture without an attempt SHALL retain its existing behavior.

#### Scenario: Canonically equivalent strings differ

- **WHEN** a reserved capture is submitted with different UTF-8 strings that Unicode normalization would equate
- **THEN** input binding refuses it before canonical writes

#### Scenario: A cell bearer rotates

- **WHEN** the authenticated cell-service identity remains unchanged after bearer rotation
- **THEN** its attempt remains bound to that same identity without requiring a gateway origin key

### Requirement: Attempt admission and settlement share canonical exclusion

Commit SHALL validate an existing attempt inside the actual non-borrowed canonical mutation boundary and retain it through terminal persistence.
Settlement SHALL use that same boundary to close admission.
Missing, expired, cancelled or consumed attempts MUST NOT recreate execution.
Admission expiry MUST NOT cancel accepted execution.

#### Scenario: A delayed request arrives after settlement

- **WHEN** settlement closes an unused attempt before its delayed capture reaches the boundary
- **THEN** the later capture refuses without a canonical write

#### Scenario: Accepted execution outlives the caller

- **WHEN** a capture holds the boundary after its caller stops waiting
- **THEN** settlement reports pending or waits within its bounded admission policy
- **AND** it cannot claim admission closed before that capture leaves the boundary

#### Scenario: A nested callback settles its ancestor

- **WHEN** an executing capture synchronously settles its own ticket, including through another nested capture
- **THEN** settlement reports pending without cancelling the ancestor
- **AND** inherited context on another thread does not impersonate ownership of the boundary

### Requirement: Closure reports its actual custody scope

Reservation and settlement SHALL identify observed cell, replica, persistent ledger instance and canonical-boundary identity.
The consumer SHALL distinguish local admission closure from past capture outcome and current Source presence.
Changed or unproved custody SHALL remain unknown.
Settlement MUST NOT scan Sources or execute recovery capture to manufacture a terminal.

#### Scenario: A terminal receipt is unavailable

- **WHEN** the same authoritative scope closes an attempt without a retained success receipt
- **THEN** admission is closed here and past outcome remains unknown
- **AND** complete inventory supplies current Source state separately

#### Scenario: The runtime ledger was replaced

- **WHEN** a new database has a different ledger-instance identity
- **THEN** settlement does not claim closure for a receipt from the earlier ledger

#### Scenario: An earlier issuer remains alive but idle

- **WHEN** settlement closes its attempt under the same canonical boundary and unchanged ledger scope
- **THEN** a later request from that issuer cannot execute the closed attempt
- **AND** closure requires no process-retirement assertion or newer lease token

### Requirement: Protocol observations bypass generic replay

Reservation, settlement and ticketed capture SHALL bypass explicit and implicit generic replay before saved-terminal lookup.
They SHALL preserve ordinary authority, mutation fencing and terminal filtering.
The protocol SHALL retain its own exact terminals and collect eligible history in indexed bounded batches without permanent identity tombstones.

#### Scenario: A caller repeats a reservation request

- **WHEN** a previous reservation was consumed or cancelled
- **THEN** a new reservation call allocates a new handle rather than replaying the old one

#### Scenario: A caller polls settlement with the same invocation key

- **WHEN** an earlier settlement observed pending and the capture has since completed
- **THEN** settlement observes the current state rather than replaying pending

#### Scenario: Collected history no longer has a receipt

- **WHEN** a closed attempt's retained row has been collected
- **THEN** local closure remains provable under its unchanged authoritative scope
- **AND** its past outcome remains unknown without recreating the attempt

### Requirement: Explicit incarnation erasure closes old capture replay

Owner-enabled erasure SHALL be an explicit exception to ordinary Source preservation. Old capture terminals MUST NOT replay a retired reference as a live Source. Fresh capture of its logical identity SHALL allocate a fresh reference. Erasure MUST NOT infer a correction or keep a permanent logical-identity tombstone.

#### Scenario: Retired capture is retried
- **WHEN** a caller repeats an earlier capture after that Source incarnation completes erasure
- **THEN** a saved terminal cannot present the retired Source as live
- **AND** a fresh admitted capture can create the logical identity with a new Source reference

### Requirement: Capture settlement distinguishes admission from custody

Settlement SHALL preserve its scoped admission and past-outcome guarantees while reporting custody completeness, owned allocations and attempt residue separately. Ordinary settlement MUST NOT destroy an uncertain capture's preserved original. Explicit cleanup SHALL retain unresolved custody beyond normal retry-cache expiry.

#### Scenario: Capture outcome is unknown but allocation is known
- **WHEN** a capture loses its terminal after allocating a Source reference
- **THEN** settlement can report unknown past outcome and the proved owned allocation without claiming publication or absence

#### Scenario: Ordinary settlement reports residue
- **WHEN** a caller settles an interrupted attempt without requesting cleanup
- **THEN** admission closes within its proved scope and retained original bytes remain available for recovery

### Requirement: Importers can retry a single-file Source capture by external ID

Single-file Source capture and its hosted upload handoff SHALL accept optional `import_identity`. Exomem SHALL derive the scope from the vault and authenticated importer. It SHALL bind the idempotent receipt to the verified byte hash and authored capture metadata. Commit and receipt SHALL settle together at the existing canonical mutation boundary. Reusing an identifier with different inputs SHALL refuse before a canonical write.

The importer SHALL receive the same governed receipt for the same input after reconnect, restart, and bounded replay expiry. The receipt SHALL use the existing exact-byte duplicate outcome when capture reuses an admitted Source. The ordinary Source relation SHALL let a compiled note cite the returned reference.

#### Scenario: A reconnect retries committed bytes

- **WHEN** the same authenticated importer submits the same identifier, bytes and capture metadata after a restart
- **THEN** Exomem returns the existing receipt without adding a Source

#### Scenario: Two importers choose the same identifier

- **WHEN** two authenticated importers use the same external ID
- **THEN** the IDs resolve independently
- **AND** governed byte reuse exposes only an already readable Source

#### Scenario: Concurrent requests disagree about the bytes

- **WHEN** two requests with the same scoped identifier supply different bytes
- **THEN** at most one commits
- **AND** the other receives a conflict

#### Scenario: Container capture stays available

- **WHEN** a caller supplies an import ID for a container that expands to other Sources
- **THEN** the command returns `IMPORT_IDENTITY_COMPOUND_SOURCE` before canonical publication
- **AND** ordinary capture still accepts the container under the existing rules

### Requirement: A metadata-only correction reuses the predecessor's original

`capture_source` SHALL accept a correction without `files`, `content` or `passages` when the predecessor has a stored original.
It SHALL read that original and refuse with `SOURCE_ORIGINAL_CHANGED` when a binary original's SHA-256 differs from the recorded hash.
It SHALL store those bytes as the successor's original under the predecessor's original filename and content type.
The predecessor page and its original SHALL remain byte-identical, and every existing correction guard SHALL apply.

#### Scenario: A wrong DOI is corrected without a re-upload

- **WHEN** an agent corrects a binary Source with the predecessor's current page hash, a reason and the document's own DOI, and sends no file
- **THEN** one successor and one receipt are written
- **AND** the successor's original has the predecessor's SHA-256 and the successor lists the predecessor's backlinks
- **AND** the predecessor page and original are unchanged

#### Scenario: A corrected Source is processed

- **WHEN** a metadata-only correction of a PDF Source commits
- **THEN** the successor's page records `processing_state: pending` and a media job exists for its original

#### Scenario: A correction that names only what was wrong keeps the rest

- **WHEN** an agent corrects a binary Source with no file, the same title, a new URL, new tags and the correction, and omits every other field
- **THEN** the successor has the new URL and tags
- **AND** the successor keeps the predecessor's kind, domain, projects, document form and reason for capture

#### Scenario: The stored original no longer matches

- **WHEN** the predecessor's binary original differs from its recorded SHA-256
- **THEN** the correction refuses with `SOURCE_ORIGINAL_CHANGED` and writes nothing

#### Scenario: The stored original is withheld from the caller

- **WHEN** a caller may read the predecessor but not its intact binary original
- **THEN** the correction gives the same answer as for an original that cannot be read, and copies nothing

#### Scenario: The stored Markdown original no longer matches

- **WHEN** the predecessor's Markdown original differs from its recorded SHA-256 or is gone
- **THEN** the correction refuses with `SOURCE_CARD_OUTDATED`, names the card and writes nothing

#### Scenario: A correction is undone

- **WHEN** an agent corrects the successor back to the predecessor's metadata
- **THEN** a second successor and receipt are written, and every earlier page and receipt remains

### Requirement: Every Source correction keeps the fields it omits

A correction that supplies a new file, new `content` or new `passages` SHALL take its URL, kind, domain, projects, tags, document form, reason for capture and custody mark from the call when the call sets them, and from the predecessor when the call omits them, as a metadata-only correction does.
It SHALL NOT require `source_kind` when the predecessor records one.
Its successor SHALL keep owner-only raw protection when the predecessor has it, whatever the call sets.
A field that any correction sets to an empty value SHALL be empty in the successor, so an empty `url` removes a url the document does not support.

#### Scenario: A text Source's title is corrected

- **WHEN** an agent corrects a text Source with a new title, its text and the correction, and omits every other field
- **THEN** the successor has the new title
- **AND** the successor keeps the predecessor's kind, URL, domain, projects, tags and custody mark

#### Scenario: A correction drops a url its document does not support

- **WHEN** an agent corrects a PDF Source whose url names a DOI the document does not show, with a new title, a new kind and an empty `url`, and sends no file
- **THEN** the successor has no url and its identity check claims no DOI
- **AND** the successor keeps the predecessor's tags

### Requirement: An agent reaches a correction from what it reads

`options.correction.supersedes` SHALL accept every name `read_page` accepts for the Source: a ref, a path, a short id or a title.
A correction refused for missing fields SHALL name every missing field in one refusal.
A refusal for a wrong `expected_hash` SHALL say that it is the Source page's `content_hash` from `read_page`, not the file's SHA-256.
A refusal for an unknown or withheld Source SHALL say what to pass, in the same words for both.
A Source the caller can read but not write SHALL be refused with `SOURCE_CORRECTION_NOT_PERMITTED`.
When a title names several pages, `supersedes` SHALL prefer the append-only one.

#### Scenario: A Source is corrected by the id that search showed

- **WHEN** an agent corrects a Source and names it in `supersedes` by its short id or its title
- **THEN** the correction is written as if the agent had named the Source's ref

### Requirement: An in-place edit of a Source points to its correction

An in-place edit of a captured Source, of its body or of a frontmatter field that no pointer route owns, SHALL be refused with the correction call for that Source.
A caller that cannot record a correction SHALL be told so instead, and a caller that may not read the Source SHALL get neither.

#### Scenario: An edit of a Source's title points to the correction

- **WHEN** an agent edits a captured Source's title in place
- **THEN** the edit is refused with `APPEND_ONLY`, and the refusal names `options.correction` with that Source's ref

### Requirement: A committed Source save names how to apply the file

A committed `save_source` reply SHALL carry a `next_action` telling the agent that, if the person presents the file as the current state, it updates the affected note's current statement in the same turn, cites the Source, and keeps the earlier value as dated history. The reply SHALL NOT state that the file's claims are verified.

#### Scenario: A handed applied export is applied to its note

- **WHEN** an agent saves a file the person calls the final or applied export
- **THEN** the reply's `next_action` tells it to update the note's current statement and cite the Source

#### Scenario: A custody-only save is not told to edit

- **WHEN** the save uses `options.custody_only`
- **THEN** the reply carries no instruction to update a note

### Requirement: A replaced Source speaks in no reply

A Source that has a correction receipt SHALL supply no word, title or path to a reply, for any caller, the owner included, outside the exact looks and the refusals named below. Its current successor SHALL answer instead, on its own words.
This covers every read operation: search, related pages, suggestions, graph reads, briefs, review lists, audit findings, and recall's map, leads and recent work.
The rule SHALL apply before a result limit, so a limit never drops the successor.

#### Scenario: A person asks about the thing that was left out

- **WHEN** a Source was replaced by one that leaves a fact out, and a caller searches for that fact or for the Source's subject
- **THEN** no reply names or quotes the replaced page
- **AND** a search for the subject returns the successor, also with a limit of one result

#### Scenario: Recall meets a replaced recap

- **WHEN** a conversation recap was replaced and recall is asked about its subject
- **THEN** neither the map, the leads nor the recent work names the replaced recap or its summary

#### Scenario: The caller may read only the replaced page

- **WHEN** a caller may read a replaced Source but not its successor
- **THEN** a search returns neither page
- **AND** a read of the replaced page is refused, and the refusal holds no word of either page

### Requirement: A refusal names a replaced Source that causes it

The refusal to delete a page SHALL name the pages that link to it, and the preview of an edit SHALL name the relations that it does not count. Both SHALL do so for a replaced Source too, because the caller has to learn what stands in the way.

#### Scenario: Only a replaced Source links to the page

- **WHEN** a caller deletes a page to which only a replaced Source links, and does not allow a broken link
- **THEN** the refusal names the replaced Source by its path

#### Scenario: An edit rests on a relation of a replaced Source

- **WHEN** the preview of an edit does not count a relation whose other end is a replaced Source
- **THEN** the preview names that relation, the Source and the reason

### Requirement: The receipt alone decides that a Source is replaced

The existence of a correction receipt, named after the memory id of the Source it replaces, SHALL decide. A receipt whose content cannot be read SHALL still silence its Source.
The replaced Source, its original and the receipt SHALL stay byte-identical. An exact unit read or a read with `follow_corrections=false` SHALL still return the replaced page.
A replaced Source SHALL count as no live Source for payload or URL reuse.

#### Scenario: A receipt is damaged

- **WHEN** a receipt's file is empty or is not valid JSON
- **THEN** no reply names or quotes the Source that its file name identifies

#### Scenario: The same text is saved again

- **WHEN** a caller saves text that only a replaced Source holds
- **THEN** the save writes a new Source and reports no reuse

### Requirement: A reader leaves replaced Sources out unless it says otherwise

A shared walk or view of the stored pages SHALL leave replaced Sources out by itself. Code that writes, indexes, moves or checks every stored page SHALL opt out by name.
While no index can say which page holds a replaced Source's id, a reply SHALL judge each page by the id that the page itself states.

#### Scenario: No index can place the replaced Source

- **WHEN** the id index and the reference records are both behind
- **THEN** no reply names or quotes the replaced Source

#### Scenario: A read operation is added

- **WHEN** the registry publishes a read operation whose reply names a replaced Source, and the specification does not except it
- **THEN** the test of every read operation fails

### Requirement: The replaced file stays visible to an exact look

Until its content is removed for good, a replaced Source SHALL still show in these places: a read of the exact old version, the folder overview, the file list, the generated index, the log, a vault export, and a status or preview that lists stored files.
A reply that repeats an argument of the caller, or the link text that another page stores, MAY hold the replaced page's path.

#### Scenario: A person lists the folder

- **WHEN** a caller lists the folder that holds a replaced Source
- **THEN** the list holds the file name of the replaced Source

### Requirement: The audit reports a correction that nothing answers

The audit SHALL report each correction receipt that cannot be read, and each whose replacement page is gone. The finding SHALL name the receipt and SHALL NOT name the replaced page. The finding SHALL change no other reply.

#### Scenario: The replacement is gone

- **WHEN** the page that replaced a Source no longer exists
- **THEN** the audit names the receipt, and no reply names or quotes the replaced Source

### Requirement: A link to a replaced Source shows no title

A page that links to a replaced Source SHALL keep its own stored text, and a reply SHALL NOT show the replaced Source's title for that link.

#### Scenario: Another page links to the replaced Source

- **WHEN** a caller reads a page whose body links to a replaced Source
- **THEN** the body shows the link as the page stores it, without the replaced Source's title
- **AND** a topic brief of that page serves the line without the link and does not list the Source

### Requirement: A correction leaves every other answer unchanged

A correction receipt SHALL NOT make a caller a restricted caller.
A reply to a question that the replaced Source has no part in SHALL equal the reply of the same vault without the receipt, its use of the result cache included.
In a running service, deciding which Sources are replaced SHALL cost one file-status read in a vault without receipts, and otherwise work that follows the number of receipts, never the number of pages or results.

#### Scenario: An owner asks about something else

- **WHEN** a vault holds one receipt and its owner asks a question about other pages
- **THEN** the reply equals the reply of that vault without the receipt
- **AND** the same question asked twice is answered from the result cache the second time

### Requirement: The replacement of a recap is that conversation's recap

A correction whose predecessor is a conversation recap SHALL file its successor as a recap of the same conversation, whatever kind, domain or file name the call gave, and SHALL say so in a warning when the call gave one.
The next recap of that conversation SHALL go to the successor and SHALL leave the replaced recap unchanged.
A correction that hands over a file, or that asks for raw protection, SHALL keep the kind that the call gave.

#### Scenario: A person has part of a recap forgotten

- **WHEN** a caller replaces a conversation recap with text that leaves a part out
- **THEN** the successor is filed beside the recap it replaces, under the same conversation
- **AND** the conversation stays in recall's recent work

#### Scenario: The conversation goes on

- **WHEN** the conversation records another recap after the correction
- **THEN** the successor holds it, and the replaced recap is byte-identical to before

### Requirement: A correction decides from the Source's own page and cards

A correction SHALL decide whether its predecessor is canonical from that page, the cards at the names that a card of it can have, and the originals that those cards record.
A card or page of another original SHALL NOT refuse it, whatever its state.
A page at such a name SHALL count as an ordinary page only when it declares no Markdown original.

#### Scenario: A card of another page is outdated

- **WHEN** a card elsewhere names a path that its original left, and an agent corrects a Source that the card does not bind
- **THEN** the correction is written

### Requirement: A correction names the card that the owner repairs

When a card of the predecessor's Markdown original is damaged, a link or does not match it, the correction SHALL refuse with `SOURCE_CARD_OUTDATED` and name the card.
A binary original's card SHALL get it only when it names another folder and the original stands beside it.
It SHALL advise an original's new path only where that stands with the recorded bytes and the caller may read it.
An unrestricted caller SHALL get it under every policy, except for a name that `_access.yaml` excludes.

#### Scenario: The Source's own card names an earlier folder

- **WHEN** the original stands beside its card with the recorded bytes, the card names another folder, and the caller may read all three
- **THEN** the correction refuses with `SOURCE_CARD_OUTDATED`, and names the card, the fields and the path to set

#### Scenario: A card moved without its original

- **WHEN** a card names a path where its original is not stored, and no file with the recorded bytes stands beside the card
- **THEN** no refusal advises to change the path in the card

#### Scenario: Only the card is at the wrong name

- **WHEN** the Markdown original is intact at the path that its card records, and the card's own folder or name is wrong
- **THEN** the refusal names the path to which the owner moves the card

#### Scenario: The owner has a policy that selects by project or tag

- **WHEN** the owner corrects a Source whose card is outdated or a link, or whose Markdown original is gone
- **THEN** the refusal names the card, as in a vault without a policy

### Requirement: A refusal about a card tells a restricted caller nothing withheld

A restricted caller SHALL hear about the card of a Markdown original only when the card and the path that it records each hold a file that is released to them.
For a damaged card, which proves no path, the card's own release SHALL decide.
Otherwise the correction SHALL answer as for an unknown Source.

#### Scenario: The original is withheld

- **WHEN** a caller may read a card but not its Markdown original, which has changed or is gone
- **THEN** both cases give the same answer, which is the answer for an unknown Source

### Requirement: An unfinished check of a correction says so

When a page or the index of identities fails during the check of a predecessor, the correction SHALL refuse with `SOURCE_LOOKUP_INCOMPLETE` and say to send it again.
A busy store or an index that lags SHALL answer with its own code.
A link at a card's name, or a name too long to have a card, SHALL NOT give that answer.

#### Scenario: The identity index fails

- **WHEN** the index of identities cannot be read during a correction
- **THEN** the correction refuses with `SOURCE_LOOKUP_INCOMPLETE` and writes nothing

#### Scenario: The store is busy

- **WHEN** the store refuses the lookup with `COLLECTION_STORE_BUSY`
- **THEN** the correction answers with that code and writes nothing

### Requirement: A second holder of the identity refuses a correction

When another canonical raw page claims the predecessor's identity, the correction SHALL refuse with `SOURCE_ID_SHARED` and name one that the caller may read.
When the caller may read none, it SHALL answer as for an unknown Source.
A page whose bytes a card records as its original SHALL NOT be a holder, also when that card names an earlier path.
An archived copy SHALL NOT be a holder while the index names the predecessor, so it is not looked for.

#### Scenario: Two pages hold one identity

- **WHEN** a second canonical page that the caller may read holds the Source's identity
- **THEN** the correction refuses with `SOURCE_ID_SHARED` and names that page

### Requirement: A successor that left its path is found by its identity

When the receipt's path no longer holds the successor, the resolver SHALL find it by its identity.
When the identity index names no holder, it SHALL also look in the folders of the raw lanes that the scan rule excludes, such as `_archive`.
It SHALL read the body of no page outside those folders for this.
The audit SHALL look the same way, once for all receipts, before it reports that a replacement is gone.

#### Scenario: The successor was archived

- **WHEN** a person moves a successor into an `_archive` folder and a client then reads the replaced Source or saves a note that cites it
- **THEN** the archived successor answers, and the note keeps its source
- **AND** the archived successor can itself be corrected by its path
- **AND** the audit reports no missing replacement

### Requirement: The look into archives tells nothing of a withheld page

An unrestricted caller SHALL cause no look into archive folders when the index names a holder.
For a restricted caller, the work and the answer SHALL NOT depend on whether a successor that they may not read is live, archived or gone.

#### Scenario: The successor is withheld

- **WHEN** a restricted caller reads a replaced Source whose successor they may not read
- **THEN** the answer and the look are the same whether the successor is live, archived or gone

### Requirement: The successor of a metadata-only correction keeps what the call omits

The successor of a metadata-only correction SHALL take its title from the call.
It SHALL take its URL, kind, domain, projects, tags, document form and reason for capture from the call when the call sets them, and from the predecessor when the call omits them.
It SHALL take its compiled-note backlinks from the predecessor.

#### Scenario: The backlinks stay with the current Source

- **WHEN** an agent corrects only the title of a binary Source that a note was compiled from
- **THEN** the successor has the new title and lists that note

### Requirement: The successor of a metadata-only correction is captured anew

The successor of a metadata-only correction SHALL receive its own identity check.
The successor's original SHALL be queued for media processing when it is committed, as every binary Source capture SHALL be, so its page receives the document's text without waiting for a file-watcher event.
A correction SHALL NOT be answered with an earlier Source that holds the same bytes.

#### Scenario: The same bytes are already stored

- **WHEN** a metadata-only correction reuses the bytes of its predecessor
- **THEN** a new Source is written, and the reply does not answer with the predecessor

### Requirement: The look-up of a correction's Source holds up no other save

`capture_source` SHALL look up the Source of a correction without files before the save takes its turn, so that other saves go on meanwhile. Where the save commits, it SHALL check that Source again by its path, hash and correction receipt, and SHALL refuse a Source that changed or was corrected in between as for a call that starts then.

#### Scenario: Another save during the look-up

- **WHEN** a correction still looks its Source up and another save arrives
- **THEN** the other save commits before the look-up ends

#### Scenario: The Source is corrected during the look-up

- **WHEN** another correction of the Source commits before the first one takes its turn
- **THEN** the first returns `SOURCE_ALREADY_CORRECTED` and writes no second successor
