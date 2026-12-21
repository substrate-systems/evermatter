## 1. Schedule

- [x] 1.1 Accept `schedule: {every}` and `schedule: off` on `records.refresh_source`, with the cadence bounds and `CONNECTED_SOURCE_SCHEDULE_INVALID`.
- [x] 1.2 Store schedules host-locally with the enabling owner's `principal_record` and the owner-identity digest; compare the digest before each run and pause with `owner_changed`; dispatch each run under the owner principal without its origin session or client binding.
- [x] 1.3 Add `source_schedule.py`: start and stop it with the other workers, tick every 60 s, a bounded quiet start, background work, a per-connection lock, a keyed resend, one catch-up after restart, backoff, the default-cadence setting and the off switch.

## 2. Keep only what changed

- [x] 2.1 Expose the importer's mapping of one item, and compare mapped fields against the stored rows in the fetched window.
- [x] 2.2 Write only kept items to the Evidence file, and keep an invalid item once through a capped host-local digest set.

## 3. Run state and coverage

- [x] 3.1 Keep run state per connection host-locally, including the cumulative skipped count from refreshes and export imports.
- [x] 3.2 Read the provider's count before the fetch; build the `coverage` block for refresh replies and for `query_records` on a connected collection.

## 4. Backfill, duplicates and identifiers

- [x] 4.1 Check the provider's API documentation and its export code for the export layout, `listen-count` and `oldest_listen_ts`; then add the export preset.
- [x] 4.2 Add `duplicate_window_seconds` and the one-to-one marking among each refresh's kept rows, and a budgeted sweep of an export import's range in the refreshes after it completes.
- [x] 4.3 Map the provider's `mbid_mapping` into the play's identifier fields, for refreshes and the export preset alike.

## 5. Query shape

- [x] 5.1 Declare the three indexes and six rollups in the pack, and add them to an existing connected collection through one additive revise.
- [x] 5.2 Run the scale check at 100,000 synthetic rows, with invented two-app duplicates, and keep its run file: last played and top N in a window each within one second under a uniform release; measure and report neglected albums and eras, which have no pass bar; report the non-uniform case; count files, jobs and bytes over hourly cycles, and the duplicate sweep's runs and marks.

## 6. Proof and delivery

- [x] 6.1 Add tests against a local origin with invented data, including an invented export ZIP that inserts rows: keep-only-changed with a late mapping fill, a lower-bound gap, older history missing, a stale schedule, an owner change, rows landing after the enabling client signs out, a run after restart, overlapping refreshes, two-path duplicates against repeats, the row limit, and a coverage block for each outcome.
- [x] 6.2 Carry the connected-sources review's deferred items: the delivery link host check, the raw `ARTIFACT_EXISTS` on a hand-edited kept file, the busy reply's wording against `retry_after`, the account check for U+2028, the title error's wording, a nested refusal that says what was committed, and whether a refresh's nested create is visible to the save-in-flight title check.
- [x] 6.3 Run a real-model probe on this change's final code and keep every final answer: an agent asked "what have I played lately" on a stale or gapped history names the date and the gap, one asked "have I ever played X" on a gapped history does not answer "never", and one asked to count plays while a duplicate sweep waits says the count may include repeats, or checks the rows for them.
- [x] 6.4 Run the scoped suites, the generator checks, the OpenSpec strict gate, Ruff, Semgrep and the privacy gate; then a blind review.
- [ ] 6.5 After release and install, on the owner's personal server: turn the schedule on, watch two scheduled runs land new listens with no duplicates, compare coverage with the provider's count, import the owner's export only if coverage reports older history missing, ask the owner to read their Last.fm scrobble total and compare it with the provider's count, and record the run privately.
