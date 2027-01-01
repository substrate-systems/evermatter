## MODIFIED Requirements

### Requirement: A refresh keeps the provider's answer

When at least one fetched item is new (its key is not stored) or changed (the importer's own mapping of it differs from the stored row), a refresh SHALL keep only those items, each once and oldest first, as one JSON document `{"items": [...]}` in one Evidence file named from the account, the newest item's time and a digest of the document. It SHALL then start one import of that file through the saved import, with invalid rows skipped and counted.

#### Scenario: The answer is kept
- **WHEN** a refresh imports new listens
- **THEN** the Evidence file holds the kept listens, each once and oldest first, re-serialised from the provider's answers, and each imported row lists that file as its source

#### Scenario: One new listen in a full overlap
- **WHEN** a refresh fetches 48 hours of overlap and one new listen
- **THEN** the Evidence file holds that one listen, and the import inserts one row that lists the file as its source

#### Scenario: A late mapping fill updates the stored row
- **WHEN** the provider adds a recording MBID to a listen that is already stored
- **THEN** the next refresh keeps that listen and the import updates the stored row's `recording_mbid`

### Requirement: A refresh writes nothing when nothing is new

When no fetched item is new or changed, the refresh SHALL preserve nothing, import nothing and answer `up_to_date`. It SHALL write nothing to the vault except the marks of a duplicate sweep that still has plays to mark. A refresh SHALL wait a bounded time for the import it started. When that import is still running, the refresh SHALL answer `importing` with the import's continuation, which the import's status mode reads.

#### Scenario: Nothing is new
- **WHEN** an agent refreshes twice and no listen arrived between the calls
- **THEN** the second reply is `up_to_date`, and no Evidence file, import or row is added

#### Scenario: An import is still running
- **WHEN** the refresh's own import has not finished within the wait
- **THEN** the reply is `importing` and carries the continuation that reads the import's progress

### Requirement: A refresh reaches only the provider's documented address

The service SHALL build each request from one of the row's URL templates (its listens URL, or its declared count URL), with the account percent-encoded with no safe characters. It SHALL refuse a built URL whose host or path prefix differs from that template's. It SHALL follow no redirect, send the Evermatter `User-Agent`, and read at most a fixed number of bytes per answer. It SHALL NOT read `robots.txt`, because the row is the policy for a documented API.

#### Scenario: An account that tries to change the path
- **WHEN** an agent passes an account such as `name/../other?count=5`
- **THEN** the request names exactly one encoded path segment, and the provider sees no extra parameter

#### Scenario: A redirect
- **WHEN** the provider answers the first request with a redirect
- **THEN** the refresh refuses with `CONNECTED_SOURCE_UNREADABLE` and follows nothing

### Requirement: A rate limit keeps what was fetched

A 429 SHALL stop paging and the reply SHALL say how many seconds to wait. After at least one page, the refresh SHALL keep and import the new or changed items it fetched and set `more_available`. Before any page, the reply SHALL be `retry_later` and nothing SHALL be written.

#### Scenario: The provider limits the rate
- **WHEN** the provider answers 429 after two pages
- **THEN** the reply imports the new items of the two pages, sets `more_available` and says how many seconds to wait

#### Scenario: The provider limits the rate at once
- **WHEN** the provider answers 429 to the first request
- **THEN** the reply is `retry_later` with the wait, and nothing is written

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
- **THEN** the request is cancelled at the deadline, and the refresh keeps the new or changed items of the pages it already fetched

#### Scenario: A page holds a malformed item
- **WHEN** a page holds an item whose time is text, not finite or outside the calendar, or whose id is a list
- **THEN** the refresh imports the valid items, and the importer skips and counts the malformed one

#### Scenario: A collection of thousands of items
- **WHEN** a connected collection holds thousands of items and a new one arrives
- **THEN** the refresh reads the newest stored item and the stored items of the fetched window on the cursor index, and saves the new item

### Requirement: A refresh names its outcome

The outcomes of `refresh_source` SHALL be `refreshed` (with the import's count), `importing`, `up_to_date`, `retry_later`, `import_failed`, `schedule_off` (for `schedule: off`) and the refusals. `more_available` SHALL be true whenever paging stopped before the newest items, except a stall at one second (a stated limit).

#### Scenario: Paging stops at the page cap
- **WHEN** a refresh reaches its page cap with newer items left
- **THEN** the reply is `refreshed` with the import's count and `more_available` true

#### Scenario: Turning a schedule off
- **WHEN** the owner sends `schedule: off` for a connection with a schedule
- **THEN** the reply is `schedule_off` and no later scheduled run starts


## REMOVED Requirements

### Requirement: A refresh respects the collection's row ceiling

**Reason**: A connected collection lives in the vault's SQLite store, whose collections use summary mode and have no row ceiling, so no refresh reaches one.

**Migration**: None. "A connected collection has no row limit" states what coverage reports instead.

## ADDED Requirements

### Requirement: A connected collection has no row limit

A connected collection SHALL live in the vault's SQLite store, whose collections use summary mode and have no row ceiling. A refresh and an export import SHALL NOT refuse for room, and coverage SHALL report the rows used with `row_limit: null`.

#### Scenario: A large history keeps growing
- **WHEN** a connected collection holds more than 100,000 rows and a refresh finds new listens
- **THEN** the refresh saves them, and coverage reports the rows used and `row_limit: null`

### Requirement: A source row may name its sync attributes

A source row MAY name a count URL, a duplicate window in seconds, the collection's indexes and rollups, and an export import preset. Each URL SHALL be HTTPS on the host of the row's own URL.

#### Scenario: A count URL on another host
- **WHEN** a source row names a count URL whose host differs from its listens URL
- **THEN** loading the pack fails and names the attribute

### Requirement: An invalid item is kept once

An item that the importer skips as invalid SHALL be kept only by the first refresh that fetches it, so the overlap does not keep it again on every refresh.

#### Scenario: An invalid listen in the overlap
- **WHEN** a listen without a track name stays inside the overlap for 48 hourly refreshes
- **THEN** only the first of those refreshes keeps it, and the skipped count grows by one

### Requirement: A person turns a schedule on and off

`records.refresh_source` SHALL accept `schedule: {every: <duration>}` and `schedule: off` beside its connection. Turning a schedule on SHALL run one refresh first and save the schedule only after that refresh answers; a refused first refresh SHALL save no schedule. The cadence SHALL default to the service's configured default and SHALL NOT be shorter than 15 minutes. `schedule: off` SHALL remove the schedule and answer `schedule_off`.

#### Scenario: Turning on an hourly schedule
- **WHEN** the owner sends `refresh_source` for a connected source with `schedule: {every: "1h"}`
- **THEN** the reply reports the refresh outcome and the schedule's next run

#### Scenario: A source that is connected in Home on Cloud
- **WHEN** a call with a schedule reaches a Cloud cell whose owner connected the source in Home
- **THEN** the service saves the schedule as due now and answers `scheduled` before any fetch, with the row's own default and least cadence

#### Scenario: A cadence below the least is refused
- **WHEN** a caller sends `schedule: {every: "5m"}`
- **THEN** the call is refused with `CONNECTED_SOURCE_SCHEDULE_INVALID`, the error names the least cadence, and nothing is saved

### Requirement: A schedule runs while its owner stays the owner

A schedule SHALL record, in host-local state, a digest of the owner identity that the service binds when it is turned on: the remote owner binding's subject, or a marker that no binding is armed. Before each run, the service SHALL compute the same digest. When it differs, the run SHALL NOT start and the schedule SHALL pause with `owner_changed`.

#### Scenario: A change of owner stops the schedule
- **WHEN** the vault's remote owner binding names another account, or is armed or removed, after a schedule was turned on
- **THEN** the next due run does not fetch or write, and coverage shows the schedule paused with `owner_changed`

#### Scenario: Signing out of one client does not stop it
- **WHEN** the owner signs out the connector client that turned the schedule on
- **THEN** the next scheduled run saves the new listens, and its import does not pause

### Requirement: Any owner client controls a schedule

Any owner call, from any client or a local process, SHALL be able to turn a schedule on, resume it or turn it off. Status, coverage and diagnostics SHALL NOT show the owner identity, its digest, or session, family or client identifiers.

#### Scenario: A paused schedule resumes from another client
- **WHEN** a schedule paused with `owner_changed` and the owner sends the schedule again from a different client
- **THEN** the schedule records the current owner identity and runs again

### Requirement: A scheduled run is an ordinary refresh

A scheduled run SHALL send the same `records.refresh_source` call that a person sends, with every check that call applies, under the stored owner principal stripped of its origin session and client binding, so that no client's sign-in stops the run or its import. Only one refresh of a connection SHALL run at a time; a second one SHALL answer `retry_later`. The schedule SHALL NOT run on a deployment where the provider row is off.

#### Scenario: A person refreshes during a scheduled run
- **WHEN** a person sends a refresh while a scheduled run of the same connection is fetching
- **THEN** the person's call answers `retry_later`, and no item is kept twice

### Requirement: Only a served HTTP process runs schedules

Only the HTTP process of a personal service or of a Cloud cell SHALL run schedules. A reply that turns a schedule on in a process that runs none, such as a stdio server, SHALL say so. Coverage SHALL mark a schedule `overdue`, with the time it fell due, when no process ran a due refresh.

#### Scenario: A schedule turned on through a stdio server
- **WHEN** the owner turns a schedule on through a server process that runs no schedule worker
- **THEN** the reply names the next run and says that the personal service runs the schedule
- **AND** once that run is overdue and no process ran it, coverage shows `overdue: true` and the time it fell due

### Requirement: A schedule recovers and waits within bounds

An overdue schedule SHALL run once after a restart. Scheduled runs SHALL yield the writer to waiting requests. A due run SHALL wait for a quiet moment with no request in flight, for at most ten minutes, and then run. The next run SHALL start one cadence after the last, and no sooner than a wait the provider asked for. Consecutive failed runs SHALL double the wait, up to six cadences. A busy store SHALL NOT count as a failure.

#### Scenario: A restart catches up once
- **WHEN** the service was stopped through three scheduled slots and starts again
- **THEN** the schedule runs one refresh, not three

#### Scenario: A busy vault still gets its run
- **WHEN** requests arrive without a pause for longer than ten minutes after a run fell due
- **THEN** the run starts after ten minutes and yields the writer to each waiting request

### Requirement: Run state lives with the service

Each refresh, scheduled or asked for, SHALL update the connection's run state in host-local state: the last attempt and its outcome and error code, the last success, the fetched, kept, inserted, updated and skipped counts, the cumulative skipped count, and the provider's count and oldest item. The run state SHALL NOT be written to the vault.

#### Scenario: A quiet hour leaves the vault unchanged
- **WHEN** a scheduled run finds nothing new and no duplicate sweep waits
- **THEN** the vault is unchanged and coverage shows the new last success

### Requirement: Replies state coverage honestly

Every refresh reply that is not a refusal, and the first page of a `query_records` read on a connected collection, SHALL return a `coverage` block. It SHALL state the last success and its age, `stale` when that age passes two cadences, the newest and oldest stored items, the provider's oldest item, the stored, skipped and provider counts with the time of the provider count, the schedule's state, and the row limit with the rows used. A value with no source SHALL be `unknown`, never zero.

#### Scenario: A failed count stays unknown
- **WHEN** the provider's count request fails
- **THEN** `provider_count` and `missing_at_least` are `unknown`, and the refresh outcome is unchanged

#### Scenario: A read of many pages computes coverage once
- **WHEN** an agent reads a connected collection a page at a time
- **THEN** the first page carries coverage, and each page read with a cursor computes none and says that the first page has it

### Requirement: Coverage withholds counts that a reader cannot see

Coverage SHALL give `stored`, `rows_used` and `missing_at_least` only to a caller who sees every row of the collection, decided from the policy without visiting a row. Any other caller SHALL get `withheld` in their place.

#### Scenario: A rule hides one play from the reader
- **WHEN** a policy rule hides one of three stored plays from the caller, and the caller reads the collection
- **THEN** the read returns two rows, and `stored` and `rows_used` are `withheld`

### Requirement: A read says when its history is stale or incomplete

On a `query_records` read, `coverage.note` SHALL open with one sentence that says whether a count from the collection may be too low, because it is stale or has a gap, or too high, because some plays may count twice. The note SHALL then say how each resolves.

#### Scenario: A read of a gapped history
- **WHEN** an agent reads a connected collection whose provider counts more listens than it stores
- **THEN** `coverage.note` names the missing count and the export import that fills it

### Requirement: A read says when some plays may count twice

From the first refresh after an export import completes, and while the duplicate sweep still has plays to mark, coverage SHALL show `unmarked_duplicates_from`. The note SHALL then say that counts may be too high. The refresh contract SHALL tell the agent to refresh once after an export import before it counts plays.

#### Scenario: A read while the duplicate sweep waits
- **WHEN** an agent reads a connected collection whose duplicate sweep has not reached every stored play
- **THEN** coverage shows `unmarked_duplicates_from`, and `coverage.note` says that some plays from then on may count twice

### Requirement: Coverage reports a gap and names its fix

The refresh SHALL read the provider's count before it fetches. Coverage SHALL report `missing_at_least` as the provider's count less the stored rows and the cumulative skipped items, when that number is above zero. Coverage SHALL NOT claim that the history is complete. A reply that reports a gap SHALL name the export import as the way to close it. The service SHALL NOT page backwards to close a gap.

#### Scenario: A gap is reported with its bound
- **WHEN** the provider counts 5,000 listens and the collection stores 300 with none skipped
- **THEN** coverage reports `missing_at_least: 4700`, and the reply names the export import

### Requirement: Coverage names missing older history

Coverage SHALL report `older_history_missing` when the oldest stored item is later than the provider's oldest item, and the reply SHALL name the export import.

#### Scenario: Recent listens only
- **WHEN** the collection holds listens from the last week and the provider's oldest listen is a year old
- **THEN** coverage reports `older_history_missing: true`

### Requirement: An export file backfills the history

The shipped pack SHALL include an import preset that reads a ListenBrainz export ZIP's monthly listen files (`listens/<year>/<month>.jsonl`, with `listened_at` in seconds, which may be fractional) into the connected collection, with the refresh's field mapping and natural key. Member order SHALL NOT matter. The refreshes after that import completes SHALL mark its duplicates. The service SHALL store no provider token.

#### Scenario: An export overlapping refreshed rows adds no duplicate
- **WHEN** the person imports an export that contains listens already stored by refreshes
- **THEN** the import adds only the listens that were not stored

### Requirement: Cross-path duplicates are marked, not removed

Each refresh SHALL mark plays that two submission clients reported for one listen within its kept rows' time range. The first refreshes after an export import completes SHALL mark across the whole stored range, within a time budget per refresh, and save the range still to mark for the next refresh. Two rows SHALL be matched one to one, nearest in time first, when they name the same recording, come from different submission clients and fall within the provider row's duplicate window.

#### Scenario: Two scrobblers report one play
- **WHEN** a direct scrobbler and an importer both report one play of a recording 40 seconds apart
- **THEN** one row is counted and the other has `play_counted: false` and names the first in `duplicate_of`

#### Scenario: A repeat between two reports stays a play
- **WHEN** client A reports a recording at 0 s, client B at 60 s, and client A again at 150 s, with a 120-second window
- **THEN** the first two are one play and the third stays a play

### Requirement: Duplicate marking keeps every row

In each matched pair, the row with the smaller natural key SHALL stay counted, and the other SHALL get `play_counted: false` and `duplicate_of`. A row without a submission client SHALL never be marked. A row without `play_counted` SHALL count as a play; the service never writes `true`. Coverage SHALL carry `count_plays`, which tells an agent to group by `play_counted` and leave out its `false` group, because a where filter on the field drops the rows without it. The service SHALL delete no row.

#### Scenario: Stored rows need no rewrite
- **WHEN** a collection holds rows from before this change, with no `play_counted` field
- **THEN** every such row counts as a play

### Requirement: Plays carry MusicBrainz identifiers

A play SHALL carry the provider's recording mapping. A refresh SHALL save a mapping that the provider filled after the play was first saved, when the play is inside the fetched window. The service SHALL send no metadata lookup of its own. A refresh SHALL NOT write links to other collections.

#### Scenario: The provider maps a play late
- **WHEN** a play was saved without a recording MBID and a later refresh fetches it with one
- **THEN** the play is saved again with the provider's identifiers, and no other play changes

### Requirement: The collection serves its common questions from indexes and rollups

A connected listening collection SHALL declare indexes on `recording_mbid`, `artist` and `release`, and day and week rollups grouped by `[artist, play_counted]`, `[artist, release, play_counted]` and `[artist, track, play_counted]`. An existing connected collection SHALL gain them through one additive revise.

#### Scenario: Top albums of the last 30 days
- **WHEN** an agent asks for the most-played albums of the last 30 days
- **THEN** the query reads the day rollup grouped by artist and release, counts only rows whose `play_counted` is not `false`, and two albums that share a title under different artists stay apart

#### Scenario: The common questions at 100,000 plays
- **WHEN** the scale check asks the common questions at 100,000 plays under a uniform release
- **THEN** the last play of an artist, album or recording, and the top N in a window, each answer within one second
- **AND** neglected albums and eras, which read every group of a week rollup across many pages, are measured and reported without a pass bar
