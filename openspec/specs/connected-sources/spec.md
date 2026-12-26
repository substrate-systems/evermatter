# connected-sources Specification

## Purpose

Connected sources let a person pull their own items from a provider into a Records collection, and hand a list from the vault to a destination, through provider rows of one shipped registry.

## Requirements

### Requirement: Providers are rows of a shipped registry

The service SHALL read its connected providers from the shipped pack `connected-sources`. Each row SHALL have a `role` of `source` or `destination`, a `credential` of `none`, an HTTPS URL template on one host, and a state of `on` or `off` for each deployment column `personal`, `hosted` and `business`. The service SHALL refuse a malformed row when the pack loads. A vault overlay SHALL change no row.

#### Scenario: A malformed row
- **WHEN** a row names an `http://` URL or a `role` that is neither `source` nor `destination`
- **THEN** loading the pack fails and names the row and the attribute to fix

#### Scenario: A vault overlay names a provider
- **WHEN** a vault holds `_Schema/connected-sources.yaml` with a row
- **THEN** the service ignores the overlay and serves the shipped rows only

### Requirement: A row declares its role's shape

A source row SHALL name its cursor field and unit, cursor parameter, page size, overlap, request interval, page cap, collection template and import mapping. A destination row SHALL name its request fields, item limit and the answer fields that hold the link and its expiry. Code SHALL branch on the closed attributes `role`, `credential`, cursor unit and deployment state, and never on a provider's key.

#### Scenario: A source row without a cursor
- **WHEN** a source row omits its cursor field
- **THEN** loading the pack fails and names the missing attribute

### Requirement: Cloud needs an ownership proof first

The pack loader SHALL refuse a source row with `credential: none` that is `on` in the `hosted` or `business` column, because a Cloud cell must prove that the account belongs to the caller.

#### Scenario: A source row is on for Cloud
- **WHEN** a source row with `credential: none` is `on` in the `hosted` column
- **THEN** loading the pack fails

### Requirement: A provider that is off here answers so

`refresh_source` and `deliver_list` SHALL take the deployment column from the link acquisition deployment setting. A row that is `off` in that column, or whose host that setting turns off, SHALL refuse with `CONNECTED_SOURCE_OFF` and say that the provider is not available on this service. The call SHALL fetch nothing and write nothing.

#### Scenario: A caller other than the owner
- **WHEN** a caller who is not the vault's owner calls `refresh_source` or `deliver_list`
- **THEN** the call refuses with `CONNECTED_SOURCE_OWNER_ONLY`, makes no request and writes nothing

#### Scenario: A Cloud cell is asked to refresh
- **WHEN** an agent calls `refresh_source` for ListenBrainz on a Cloud cell
- **THEN** the call refuses with `CONNECTED_SOURCE_OFF` and makes no request

#### Scenario: An unknown provider
- **WHEN** an agent names a provider that no row has, or a destination as a source
- **THEN** the call refuses with `CONNECTED_SOURCE_UNKNOWN` and lists the providers of the right role

### Requirement: The first refresh connects a collection

`refresh_source` SHALL take `connection: {provider, account?}`. When no collection holds a saved import named after the provider, the call SHALL need `account`. It SHALL connect the collection with the row's template title, else a new collection from the template. The connected collection SHALL hold `imports.<provider>` with the row's format, mapping and `connection: {provider, account}`.

#### Scenario: The first call creates the collection
- **WHEN** a vault has no plays collection and an agent calls `refresh_source` with `{provider: listenbrainz, account: <name>}`
- **THEN** the service creates the collection from the row's template, saves the import with its connection, and imports the fetched listens

#### Scenario: An existing collection is adopted
- **WHEN** a collection with the template's title, natural key and mapped field types already exists
- **THEN** the service adds the saved import and a descending index on the cursor field to that collection in one revise, and imports into it, without a new collection

#### Scenario: The collection changes during adoption
- **WHEN** another change revises the collection after the refresh read its manifest and before the refresh's revise
- **THEN** the store refuses the refresh's revise as stale, the other change is kept, and the reply says to refresh again

#### Scenario: The collection already has a saved import of that name
- **WHEN** the collection holds the person's own saved import named after the provider
- **THEN** the refresh refuses with `CONNECTED_SOURCE_IMPORT_TAKEN`, changes nothing, and names the rename that frees the name

### Requirement: Connecting follows the capture setting

A new collection and a manifest revision SHALL follow the vault's capture setting, as `record_memory` create and revise do. When the setting refuses, the call SHALL answer with the drafted call and write no row. A collection that lacks a mapped field SHALL refuse with the fields it lacks. A collection whose natural key or mapped field types differ from the template's SHALL refuse with `CONNECTED_SOURCE_FIELDS_MISMATCH`.

#### Scenario: The capture setting refuses a new collection
- **WHEN** the capture setting refuses automatic creation
- **THEN** the reply carries the drafted create call and no collection or row is written

### Requirement: A connected collection keeps its account

A later call SHALL find the collection by its saved import and SHALL need no `account`. A call whose `account` differs from the connected account SHALL refuse with `CONNECTED_SOURCE_ACCOUNT_CHANGED`, fetch nothing, and name the revise that changes the connection.

#### Scenario: A later call without an account
- **WHEN** a collection holds the saved import for ListenBrainz and an agent calls `refresh_source` with `{provider: listenbrainz}`
- **THEN** the service refreshes that collection for the connected account

#### Scenario: A different account
- **WHEN** an agent calls `refresh_source` with an account that differs from the connected one
- **THEN** the call refuses with `CONNECTED_SOURCE_ACCOUNT_CHANGED` and fetches nothing

### Requirement: A refresh fetches forward from the stored cursor

A refresh SHALL read the largest stored value of the row's cursor field and subtract the row's overlap, or start from the newest page when the collection is empty. It SHALL request pages in ascending cursor order. After a page, the next bound SHALL be the page's newest cursor value minus one unit, so that items that share that value are fetched again. The refresh SHALL keep no stored window: each call starts from the stored cursor.

#### Scenario: Listens that share a second across a page boundary
- **WHEN** the 1,000th item of a page and the first items after it share one `listened_at`
- **THEN** the next page starts one second earlier, and every item is imported once

#### Scenario: A late listen inside the overlap
- **WHEN** a listen arrives at the provider with a `listened_at` within the overlap before the stored cursor
- **THEN** the next refresh imports it

### Requirement: A refresh stops at a bound

A refresh SHALL stop at a page shorter than the page size, at the row's page cap, or when the call's time budget ends, and SHALL wait at least the row's interval between requests. A full page whose items all share one cursor value SHALL stop paging with `CONNECTED_SOURCE_PAGE_STUCK`.

#### Scenario: A refresh stops at the page cap
- **WHEN** more pages are newer than the cursor than the page cap allows
- **THEN** the reply says `more_available`, and the next call continues from the new stored cursor with no gap

#### Scenario: A full page within one second
- **WHEN** a full page holds items that all share one cursor value
- **THEN** the refresh stops paging and reports `CONNECTED_SOURCE_PAGE_STUCK` with the value

#### Scenario: The time budget is spent
- **WHEN** a refresh has no time left before its first request
- **THEN** it sends no request, saves nothing and answers `retry_later`

#### Scenario: A provider answers slowly
- **WHEN** the provider keeps a request open past the call's deadline
- **THEN** the request is cancelled at the deadline, and the refresh keeps the pages it already fetched

#### Scenario: A page holds a malformed item
- **WHEN** a page holds an item whose time is text, not finite or outside the calendar, or whose id is a list
- **THEN** the refresh imports the valid items, and the importer skips and counts the malformed one

#### Scenario: A collection of thousands of items
- **WHEN** a connected collection holds thousands of items and a new one arrives
- **THEN** the refresh reads the newest stored item and the stored items of the fetched window on the cursor index, and saves the new item

### Requirement: A refresh keeps the provider's answer

When at least one fetched item is not stored yet, a refresh SHALL keep the fetched items, each once and oldest first, as one JSON document `{"items": [...]}` in one Evidence file named from the account, the newest item's time and a digest of the document. It SHALL then start one import of that file through the saved import, with invalid rows skipped and counted.

#### Scenario: The answer is kept
- **WHEN** a refresh imports new listens
- **THEN** the Evidence file holds the fetched listens, each once and oldest first, re-serialised from the provider's answers, and each imported row lists that file as its source

### Requirement: A refresh writes nothing when nothing is new

When every fetched item is already stored, the refresh SHALL preserve nothing, import nothing and answer `up_to_date`. A refresh SHALL wait a bounded time for the import it started. When that import is still running, the refresh SHALL answer `importing` with the import's continuation, which the import's status mode reads.

#### Scenario: Nothing is new
- **WHEN** an agent refreshes twice and no listen arrived between the calls
- **THEN** the second reply is `up_to_date`, and no Evidence file or import is added

#### Scenario: An import is still running
- **WHEN** the refresh's own import has not finished within the wait
- **THEN** the reply is `importing` and carries the continuation that reads the import's progress

### Requirement: A refresh sent again repeats its steps

Each write of a refresh SHALL be keyed by the provider, the account and the kept document, so a refresh that fetches the same items repeats the same writes. A refresh SHALL read the current state of the import it finds. A failed import SHALL start again under a key of its own, up to a fixed number of times per fetch. Any other stopped import SHALL answer `import_failed`, saying that a refresh after a newer item saves the rest.

#### Scenario: The import was lost
- **WHEN** a refresh kept its file but its import start failed, and the agent refreshes again before any new listen
- **THEN** the second refresh keeps no second file and imports the items

#### Scenario: The resend comes from another client or a day later
- **WHEN** a refresh kept its file but its import start was refused, and the resend carries none of the first attempt's receipts
- **THEN** the resend finds the kept file by its content, keeps no second file and imports the items

#### Scenario: The import failed after it started
- **WHEN** a refresh's import failed in a batch, and the agent refreshes again before any new listen
- **THEN** the second refresh starts the import again and saves the items

### Requirement: A stopped import loses no item

An import commits a prefix of its file, and the kept items run oldest first. So after an import stops part-way, every fetched item older than the newest stored item SHALL be stored, and the next refresh SHALL fetch the rest.

#### Scenario: An import stops part-way
- **WHEN** an import fails after its first batch
- **THEN** the reply is `import_failed` with `more_available`, and the next refresh fetches every item the import missed

### Requirement: A refresh reaches only the provider's documented address

The service SHALL build each request from the row's URL template, with the account percent-encoded with no safe characters. It SHALL refuse a built URL whose host or path prefix differs from the template's. It SHALL follow no redirect, send the Evermatter `User-Agent`, and read at most a fixed number of bytes per answer. It SHALL NOT read `robots.txt`, because the row is the policy for a documented API.

#### Scenario: An account that tries to change the path
- **WHEN** an agent passes an account such as `name/../other?count=5`
- **THEN** the request names exactly one encoded path segment, and the provider sees no extra parameter

#### Scenario: A redirect
- **WHEN** the provider answers the first request with a redirect
- **THEN** the refresh refuses with `CONNECTED_SOURCE_UNREADABLE` and follows nothing

### Requirement: Every outcome leads with a sentence the agent can repeat

A reply of `refresh_source` or `deliver_list` SHALL lead with an `outcome` and one plain sentence for the person. Codes, provider status and job details SHALL sit in `diagnostics`. A refusal SHALL name what to change.

#### Scenario: A mistyped account
- **WHEN** an agent connects an account that the provider does not know
- **THEN** the reply refuses with `CONNECTED_SOURCE_ACCOUNT_NOT_FOUND`, asks the person to check the name, and nothing is written

### Requirement: A refresh names its outcome

The outcomes of `refresh_source` SHALL be `refreshed` (with the import's count), `importing`, `up_to_date`, `retry_later`, `import_failed` and the refusals. `more_available` SHALL be true whenever paging stopped before the newest items, except a stall at one second (a stated limit).

#### Scenario: Paging stops at the page cap
- **WHEN** a refresh reaches its page cap with newer items left
- **THEN** the reply is `refreshed` with the import's count and `more_available` true

### Requirement: A rate limit keeps what was fetched

A 429 SHALL stop paging and the reply SHALL say how many seconds to wait. After at least one page, the refresh SHALL import what it fetched and set `more_available`. Before any page, the reply SHALL be `retry_later` and nothing SHALL be written.

#### Scenario: The provider limits the rate
- **WHEN** the provider answers 429 after two pages
- **THEN** the reply imports the two pages, sets `more_available` and says how many seconds to wait

#### Scenario: The provider limits the rate at once
- **WHEN** the provider answers 429 to the first request
- **THEN** the reply is `retry_later` with the wait, and nothing is written

### Requirement: A refresh respects the collection's row ceiling

A refresh SHALL refuse with `COLLECTION_ITEM_LIMIT` and its next step when the collection's room under the store's row ceiling is smaller than the items the refresh would add.

#### Scenario: The collection is full
- **WHEN** the collection holds 100,000 rows and a refresh finds new listens
- **THEN** the refresh refuses with `COLLECTION_ITEM_LIMIT` and adds nothing

### Requirement: deliver_list hands a tracklist to a destination

`deliver_list` SHALL take `connection: {provider, destination?, description?}`, a `title` and `rows`, each row a track with `title` and optional `artists`, `album` and `isrc`. It SHALL refuse more rows than the item limit, and a row without a title, before any request. It SHALL send one request and answer `delivered` with the import link and its expiry as an ISO 8601 UTC time. It SHALL write nothing to the vault.

#### Scenario: A tracklist reaches Soundiiz
- **WHEN** an agent calls `deliver_list` with a title and 26 tracks for Soundiiz
- **THEN** the reply carries the import link and the time it expires, and the vault is unchanged

#### Scenario: The destination returns a link that cannot be opened
- **WHEN** the destination answers with a link that has no host, is on another host, carries user information or a control character, or has an expiry in the past
- **THEN** the reply is `failed` and carries no link

#### Scenario: The answer fails after the list went out
- **WHEN** the destination's answer is too large or a redirect, after it received the request
- **THEN** the reply is `failed` and says that the destination may have received the list

#### Scenario: Too many tracks
- **WHEN** an agent sends 250 tracks to a destination whose limit is 200
- **THEN** the call refuses before any request and says to split the list into lists of at most 200

### Requirement: deliver_list names each provider refusal

A 429 SHALL answer `retry_later` with the provider's wait. A 400 SHALL refuse and say that the list or the destination name was not accepted. A 503 SHALL answer `failed` and say to try again.

#### Scenario: An unknown destination name
- **WHEN** the destination answers 400 for a destination name
- **THEN** the reply refuses and asks for a valid destination name, or none to let the person choose

### Requirement: An import time basis reads unix time

An import time basis SHALL accept `unix: seconds` or `unix: milliseconds` with an `instant` base and no zone, offset, floating flag or increment. It SHALL read a JSON number as the time since 1970-01-01T00:00:00Z in that unit, and give the UTC instant with offset `+00:00`. A value that is not a finite number SHALL be refused as `TIME_BASIS_INVALID`. A mapping whose every basis is unix SHALL need no `local_date` target.

#### Scenario: A listen's timestamp
- **WHEN** a mapping declares `time: {from: [{instant: listened_at, unix: seconds}], instant: listened_at}` and a row has `listened_at: 1765695360`
- **THEN** the stored `listened_at` is `2025-12-14T06:56:00Z`

#### Scenario: A unix basis with a zone
- **WHEN** a basis declares `unix` together with `zone`
- **THEN** the mapping is refused at the `unix` key

### Requirement: The contract states the refresh's limits

The published contract SHALL state that items sharing one second beyond one page stall paging at that second, that an overlap holding more items than one call fetches is fetched again by every call, that a call sent again with the same items repeats its import's count, and that a call can end before its import settles. A refresh SHALL adopt only a store collection, and SHALL refuse a file collection under the template's title with its fix.

#### Scenario: A file collection holds the title
- **WHEN** the template's title names a collection that keeps its rows as files
- **THEN** the refresh refuses with `CONNECTED_SOURCE_NEEDS_STORE`, fetches nothing and says to retitle that collection

### Requirement: The actions say what they never do

The contract that the service publishes SHALL state that a refresh never removes a stored row when the provider deletes an item, that a refresh rewrites the mapped fields of rows inside the overlap window, that a refresh never fetches an item that reaches the provider more than the overlap after its own time, nor history older than the newest page on a first refresh, and that `deliver_list` never learns which tracks the destination matched.

#### Scenario: A listen deleted at the provider
- **WHEN** a person deletes a listen at the provider after it was imported
- **THEN** the stored row stays, and the contract says so
