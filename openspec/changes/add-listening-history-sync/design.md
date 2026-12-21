# Design

## Context

`connected-sources` gives the service `records.refresh_source`. A refresh runs only when someone asks. It fetches forward from the newest stored item, less a 48-hour overlap, keeps the whole fetched set as one Evidence file, and imports that file. The natural key `[listened_at, recording_msid]` absorbs the repeats. A refresh refuses every caller but the vault's owner with unrestricted access. A source row reads only the owner's public listens and needs no credential.

The running service starts background workers in `server_runtime.LocalRuntimeActivation.start` and stops them in its stop path. The import filer (`import_filing.Filer`) writes through the dispatcher on a stored owner principal, with `write_intake.invoke_in_background` and `writer_lease.as_background_work`. `write_intake.principal_record` stores only a direct owner. `foreground_priority` lets background work yield the writer to requests.

The count URL is a template of its own on the row's host; the existing rule that a request matches its template's host and path prefix applies to each.

ListenBrainz asks clients not to page backwards through a whole history; its export ZIP is the documented route. Each listens answer carries the account's `oldest_listen_ts` and `latest_listen_ts`. `GET /1/user/<name>/listen-count` returns the account's total. These facts come from the provider's API documentation. The export layout comes from the provider's export code: one file per month, `listens/<year>/<month>.jsonl` with the month unpadded, and `listened_at` written as a float of seconds. The tests and the scale check use invented exports with that layout.

The sync is a fixed sequence of steps with no model choosing any of them. Anthropic's "Building effective agents" guidance says that a well-defined task with predictable steps is a workflow, not an agent. This change is a workflow.

## Decisions

### D1: A schedule runs while its owner stays the owner

A scheduled run fetches the owner's own public listens into the owner's own vault. The authority only has to stop a schedule from writing for someone who is no longer the owner. Three options were live:

1. Revalidate the enabling sign-in before each run, as an import job does. It stops on a logout, a refresh-token reuse, a client removal or a reconnect. Each of those would silently stop the sync the owner asked for, and none of them changes who owns the vault.
2. A system principal with no recorded owner. It would keep running after the owner binding changed.
3. The owner identity the service binds, recorded when the schedule is turned on and compared before each run.

The change takes option 3. The schedule stores `write_intake.principal_record` of the enabling call and a digest of the owner identity: the subject of `principal.remote_owner_binding()`, or a marker that no binding is armed. The digest leaves out the issuer, which follows the server's base URL, so moving the server does not pause the schedule. A restored principal record carries no identity, so the owner check that a refresh makes cannot detect a change by itself; the digest can. Before each run, the worker computes the digest again. When it differs, the schedule pauses with `owner_changed`. A vault with no armed binding serves whoever its configuration lets sign in as owner; the digest then detects only the arming of a binding, and the schedule runs until `schedule: off`. Arming or changing the binding is how an owner hands a vault over, so that is the change the schedule follows. Any owner call turns a schedule on, resumes it or turns it off, from any client or a local process.

A run is dispatched under the stored owner principal with its origin session and client binding removed: the shape of a local owner, for which `auth_sessions.origin_revalidates_in_background` is false. Without that step the run would carry the enabling client's sign-in, and the import it starts would pause with `authority_lost` at its first batch once that client signed out, while every later run kept a new Evidence file of the same unsaved listens. With it, the identity digest is the run's one authority check, and the refresh, its import and the write intake's replay check accept the principal as a direct owner. An import started by such a principal keeps the import job's fixed one-hour window. A refresh's import fits in it; if one pauses with `time_cap`, it has committed an oldest-first prefix, so the next run's overlap fetches and saves the rest. Restoring the origin session would bring back the sign-out failure above. A run's reach stays as narrow as an asked-for refresh: the same `records.refresh_source` call, for one provider, and the refresh repeats its own owner check.

The schedule lives in host-local state, not in the manifest, so an older release has no scheduler and no schedule after a rollback.

### D2: One worker, one refresh per connection at a time

`source_schedule.py` starts and stops with the other workers. It ticks every 60 seconds and runs at most one due refresh per tick.

- A due run waits for `foreground_priority` to report no request in flight, for at most ten minutes, and then runs inside `bulk(...)` and `as_background_work()`. It yields the writer to every waiting request.
- A host-local lock per connection serialises refreshes. An asked-for refresh that finds a scheduled one running answers `retry_later`, and the reverse.
- The worker sends the refresh through `write_intake.invoke_in_background` with an idempotency key from the schedule and its due time, so a resend after a crash repeats the run.
- After a restart, an overdue schedule runs once.
- The next run starts one cadence after the last, or later when the provider asked for a longer wait. Consecutive failures double the wait, up to six cadences. A busy store is not a failure.
- The default cadence is one hour, set by `EVERMATTER_SOURCE_SCHEDULE_DEFAULT_SECONDS`, as `original_fixity` sets its pass. The person chooses the cadence; the least is 15 minutes. A quiet run sends two requests and the largest eleven, so the floor keeps a schedule under about 44 requests an hour, far inside the provider's asked rate of one request a second. `EVERMATTER_DISABLE_SOURCE_SCHEDULE` stops the worker and keeps the saved schedules.
- The worker runs a schedule only where the provider row is `on` for the deployment: personal servers today.
- Only the personal service's HTTP process starts the worker, as it starts the import filer. A stdio server runs none, so a reply that turns a schedule on there says that the personal service runs it, and coverage marks a due run that no process took as `overdue`, with the time it fell due.

### D3: A refresh keeps only what is new or changed

The refresh maps each fetched item with the importer's own row mapping, so the mapping lives in one place. It reads the stored rows for the fetched window on the cursor index, a page at a time, and compares mapped fields. It keeps an item whose key is not stored, or whose mapped fields differ. The Evidence file holds only kept items. When nothing is kept, the refresh writes nothing to the vault except duplicate marks (D6).

The refresh remembers the provider digest of each item the importer skipped, in host-local state capped at 10,000 digests, so an invalid listen inside the overlap is kept once, not every hour.

### D4: Run state and coverage come from host-local state and the store

Run state is per connection and host-local, like the filer's records. Each refresh updates it: the last attempt, outcome and error code, the last success, the fetched, kept, inserted, updated and skipped counts, and the provider's count and oldest item. The cumulative skipped count adds the importer's skip tallies from refreshes and from export imports. Nothing here is written to the vault, so a quiet hour writes nothing there unless a duplicate sweep still has plays to mark (D6).

The refresh reads `/listen-count` before it fetches. A listen that arrives during the fetch is then fetched but not counted, which can only lower `missing_at_least`.

The `coverage` block is computed when a reply is built:

- `last_success` and its age, and `stale` when the age passes two cadences;
- `newest` and `oldest` stored, and `provider_oldest`;
- `stored`, `skipped` and `provider_count`, with the time the count was read;
- `missing_at_least`: the provider's count less the stored rows and the cumulative skipped items, shown only when above zero;
- `older_history_missing`: the oldest stored item is later than the provider's oldest;
- `schedule`: the cadence and next run, or `paused` with its reason;
- `row_limit`, which is null for a connected collection (D9), and `rows_used`;
- `count_plays`, for a provider with duplicate fields: group by `play_counted` and leave out its `false` group. A where filter on the field compares SQL null, so it drops the unmarked rows, which are plays. When the pack's rollups group by the field, the text names each one's exact shape: its bucket first, then its groups in order, because a rollup answers no other shape. It also says to leave the bucket out to rank or total across a longer window, because a bucket ranks each day or week on its own.

`stored`, `rows_used` and `missing_at_least` move with rows that the caller may not see. Coverage gives them only to a caller who sees every row, decided from the policy in one decision per collection, and shows `withheld` to any other. The vault-wide check that other aggregates use walks the vault, which a first page cannot afford.

Coverage reads the newest and the oldest stored item as one row each: on the cursor index, and on an index with the cursor field oldest first, which the refresh also adds. Without it, every reply would walk the whole collection to find the oldest item. A `query_records` read computes coverage on its first page only. A page read with a cursor says that the first page has it, so a read of many pages pays for coverage once.

`missing_at_least` is a lower bound. Stored rows that the provider no longer holds, or rows a person added, can only shrink it, so a positive number is a gap. The one exception is the provider's count cache: for a few minutes after a deletion on the provider's side, the count can be higher than what the provider holds. Coverage never says the history is complete. A field with no source is `unknown`. A reply that reports a gap names the export import; the service never pages backwards.

### D5: Older history arrives through the provider's export

The person downloads their ListenBrainz export ZIP and uploads it to the vault. The shipped pack adds an import preset that reads the ZIP's monthly listen files into the connected collection with the refresh's mapping and natural key. The archive-members import flow does the reading. Path order is not time order, because the export does not pad month numbers, and order does not matter: the collection has no row limit (D9). The natural key absorbs any overlap with refreshed rows. The service stores no token.

Each refresh reads the export imports started since its last read, because an import calls nothing back when it stops. The next read starts at the later of the newest job read and one day before this read. A job still able to add rows, running or paused until continued, is kept in run state and read again by its key, so a paused import never holds the read's start. Every refresh starts an import job of its own, so a read from the last export job would walk more jobs each hour. The day covers a job stamped before a read but committed after it.

This change ships no preset for another provider's export. A Last.fm-only user keeps the current route: ListenBrainz's own Last.fm importer. A direct Last.fm connection is deferred.

### D6: Duplicates are marked one to one, never removed

Two submission paths can report one listen, such as a player that scrobbles to ListenBrainz directly while ListenBrainz also imports the same play from Last.fm. Each refresh marks pairs in the time range of the rows it keeps, stored rows included. After an export import completes, the next refreshes sweep the whole stored range in time order, within a time budget per refresh, and each saves the range still to sweep for the next one. Rollup totals count a pair twice until the sweep reaches it.

- Two rows match when they name the same recording and come from different `submission_client` values, within the provider row's `duplicate_window_seconds`. Recording identity is `recording_mbid` when both rows have one, else the NFKC-normalised, casefolded `artist` and `track`.
- Matching is one to one, nearest in time first, so a real repeat between two reports stays a play.
- In each matched pair, the row with the smaller natural key stays counted. The other gets `play_counted: false` and `duplicate_of`.
- A row without a `submission_client` is never marked. A row without `play_counted` counts as a play, so stored rows need no rewrite.

The step writes the two fields through the ordinary keyed writes: one point read of the row's version and one guarded update per marked row, so its writes grow with the number of duplicate pairs. The step never queries by key or binds a row id: on a history of 100,000 rows or more, both walk the collection and stop at the query cost limit. Each mark is a whole governed write, so a history with many duplicates takes many refreshes to sweep, and each refresh that marks writes to the vault even when no listen is new. A scheduled run marks for up to ten seconds. A refresh that a person or agent waits on starts no mark after half a second, so its reply stays prompt. Sweeping a whole export therefore needs the schedule; without it, each refresh marks only a few pairs. The sweep starts at the first refresh after the import completes, because an import calls nothing back when it stops; the refresh contract tells the agent to refresh once before counting. From then until the sweep finishes, coverage shows `unmarked_duplicates_from` and a read's note says that counts may be too high. Its range reads walk the stored history once per export import. The scale check measures a sweep over 100,000 plays with invented two-app duplicates. It deletes nothing and matches no word list. The window is pack data; changing it takes a release.

### D7: Plays carry identifiers; the library joins at query time

A play keeps the provider's `mbid_mapping`, which the provider fills on its own side. A refresh rereads the overlap window, and keep-only-changed saves a mapping that arrived after the first save. A play whose mapping arrives later than the overlap keeps the identifiers it had; a query finds such plays by an empty `recording_mbid`. The service sends no lookup of its own: the provider's metadata lookup needs a user token, and this change stores none. The refresh writes no link to another collection. Listening history, opinions and the library stay three separate signals; an agent joins them by MBID or text at query time.

### D8: The collection is shaped for its questions

The connected collection declares indexes on `recording_mbid`, `artist` and `release`, each followed by `listened_at` newest first, beside the cursor index. An index on the field alone does not bound the read: the query engine then walks every row on the cursor index. It declares six rollups: plays per day and per ISO week, grouped by `[artist, play_counted]`, `[artist, release, play_counted]` and `[artist, track, play_counted]`. Grouping by artist keeps two albums or tracks with one title apart. Six is within the store's limit of eight, and three dimensions within its limit of four.

The questions and what serves them:

- **Last played** of an artist, album or track: the matching index, newest first, one row.
- **Top N in a window**: the day rollup for windows that are not whole weeks, the week rollup otherwise.
- **Neglected albums**: the week rollup by artist and release, comparing lifetime plays with the recent weeks.
- **Eras**: the week rollup by artist over the whole history.

Last played and top N in a window must each answer within one second at 100,000 rows under a uniform vault release. Neglected albums and eras read every group of a week rollup over the whole history, across many rollup pages, so the scale check measures and reports them without a pass bar. Their fix, larger rollup pages or year buckets, is store-wide and outside this change. Under a vault release that is not uniform, the store walks rows and skips rollups for every query, and at 100,000 rows each of the four questions is refused with a timeout. That is old debt; the scale check reports it.

A new collection gets the indexes and rollups through its follow-up revise. An existing connected collection gets them through one additive revise on its next refresh.

### D9: A connected collection has no row limit

The store limits only items-mode collections, to 100,000 rows. A connected collection lives in the vault's SQLite store, whose collections use summary mode, so it has no row limit. Coverage shows `rows_used` and `row_limit: null`. A summary shape for items-mode histories stays deferred.

## Risks

- **Growth.** Each hour with new listens adds one small Evidence file and one import job. Each hour with a commit, a sweep's marks included, also republishes the store's copy in the vault, which writes far more than the rows themselves. The scale check counts files, jobs and bytes over hourly cycles.
- **Duplicate window.** A real repeat from a second path inside the window is marked as a duplicate.
- **Export shape.** The preset follows the layout that the provider's export code writes; a later change to that layout needs a preset change.
- **Provider's oldest listen skipped.** When the provider's oldest listen is one the importer skipped, `older_history_missing` stays true and points at an export that cannot fix it. Coverage shows the skipped count beside it.
- **Agent reading.** Coverage is only useful if agents read it. A real-model probe checks that an agent names the date and the gap before it says "lately" or "never", and that it does not say "never" from a history with older listens missing.
