## 1. Instruments and red-first tests

Write these tests first. Each one fails on today's code where it says so, and passes after the group that it names.

- [ ] 1.1 Extend `record_store_reads` (`tests/test_vault_store_graph_readers.py`) with `listings`, `entries` and `stats` events. Record each `os.scandir` and `os.listdir` call on a folder inside the vault and the number of entries it returns, each `os.stat` and `os.lstat` call on a path inside it, and each held-filesystem `children` or `enumerate` call, whatever the path's owner.
  - Proof: a test runs `vault.walk_vault_md` under the recorder and reads one `listings` event per folder that the walk entered, with each folder's entry count.
- [ ] 1.1a Before group 3, use the recorder of 1.1 to measure the owned folders' share of today's walk on the synthetic vault: their listings and listed entries against the whole walk's.
  - Proof: the share sits in the owner's private evidence, citing the run, before group 3 starts. Go: group 3 starts when the owned folders hold at least half of the walk's listed entries. No-go: below half, group 3 stops, and this change is revised to cache the unowned subtrees too or is withdrawn.
- [ ] 1.1b Before group 3, measure the per-request stat floor that the cache keeps: one `lstat` per owned folder per corpus walk, for a find that also runs both census walks, on the synthetic vault, on Linux and in the `windows-held-filesystem` job. Count the census walks' new `lstat` calls of design D1 with it.
  - Proof: the owner's private evidence records the stat count and its time on both platforms, citing the runs, before group 3 starts. Go: on both platforms the floor's time is below the time of the owned-folder listings that the cache removes. No-go: otherwise group 3 stops and this change is revised.
- [ ] 1.2 Build one parity fixture in both managed-root layouts with every case that design D7 lists under "Parity". Add the junction at every level, the reparse point and the case-variant rename in the `windows-held-filesystem` CI job, and add the module to that job's test file list in `ci.yml`.
  - Proof: today's `walk_md`, `walk_vault_md`, `_walk_kb` and both census walks each run over it, and the test records their yields as the baseline.
- [ ] 1.3 Add a parity test for each of the five walks (`walk_md`, `walk_vault_md`, `_walk_kb` and both census walks), and one each through `corpus_paths` and `corpus_sources`. Compare each store-mode read, on a cold and on a warm cache, as a set of paths, and as a sequence for a caller whose output depends on walk order (`_walk_kb` and the activation index's link cap), with the baseline of 1.2 minus the store-owned paths, after each change that D7 lists.
  - Proof: each read equals the baseline after group 3, including after the hard link made in another folder, the folder replaced at the same path and the racy double change.
- [ ] 1.4 Add a store-mode count test: a find, an activation and an audit, each run twice on an unchanged vault, at two vault sizes with the same unowned files. Set every fixture folder's times older than the racy window, or inject the clock.
  - Proof: on today's code the second run lists every owned folder. After group 3 the second run lists no owned folder, stats each owned folder once per corpus walk, and both sizes make the same numbers of `listings` and `entries` events. After a file is created in one owned folder, the next run lists that folder and no other owned folder.
- [ ] 1.5 Add the self-disabling tests of design D7: a probe that fails on frozen folder times; a sweep comparison that finds a mismatch after the times freeze; a later process that honours the mismatch record through a passing probe, a whole comparison and a new vault device number with no probe target, until a rollback reset or a passing probe on the new device; an HTTP runtime and a stdio server on one vault, where the record that one writes turns the other `off` at its next read; a mismatch found by a read in `unproven` that changes the state off the request thread; a lapsed lease that makes a read walk and renew it; a vault with no watcher and no probe target that stays `unproven` and never serves; a read in `off` that neither fills nor compares; a comparing read that runs in a child process once an interval passed without a sweep, only in `on` and after a corpus read ran; and a probe that runs on a background thread of each server process while a CLI process probes nothing and passes no cache.
  - Proof: each test reads the state and reason that D3 names, and every read after the cache turns `off` equals today's walk.
- [ ] 1.6 Add a store-mode test on one direct caller of `walk_vault_md`, `epistemic_graph._disk_vault_entries`, run after a corpus read has filled the cache.
  - Proof: it yields the page files, before and after group 3.
- [ ] 1.7 In the `windows-held-filesystem` job, run `ownership.iter_owned`, a sweep and the relayout inventory over a store-mode vault with a junction below the managed root, with the module added to that job's test file list in `ci.yml`. The job runs only Python 3.13, so a second case stands in for 3.11 by patching out `os.path.isjunction` inside the test.
  - Proof: in the patched case today's code enters the junction. After 2.2, both walks skip it as a junction, and the sweep keeps the stored pages below it.
- [ ] 1.8 Add a file-mode test: find, activation and audit on a file-mode vault walk as today.
  - Proof: their `listings` events and results equal today's, except `_walk_kb`'s entry rule (D5).

## 2. The shared walker (D5)

- [ ] 2.1 Add the shared walker to `find_corpus`, with an entry rule composed of a name rule, the reserved test and a kind test, and the `skip` test. Make `walk_md`, `walk_vault_md`, `_walk_kb` and both census walks use it, each with its own entry rule. Apply the name rule first, then `lstat` each folder entry and each admitted file entry.
  - Proof: the baseline of 1.2 is unchanged for `walk_md`, `walk_vault_md` and both census walks, including the excluded folder, and the recorder shows no `lstat` of a plain file that the name rule refuses.
- [ ] 2.2 Make `entry_kind` read `st_reparse_tag` from the `lstat` that it gets, on every supported Python version, and drop its `os.path.isjunction` call.
  - Proof: in the `windows-held-filesystem` job, with the test module on its file list, `walk_md` and `_walk_kb` refuse the junction at every level on Python 3.13 and with `os.path.isjunction` patched out inside the test, and test 1.7 passes.
- [ ] 2.3 Give `_walk_kb` the shared reserved and kind tests and the conflict-copy test, and add the conflict-copy and reserved tests to `_kb_walk_member`.
  - Proof: on the fixture, `_walk_kb` no longer yields the symlinked, hard-linked, conflict-copy or reserved entries, in both modes.

## 3. The listing cache (D1 to D4)

- [ ] 3.1 Move the listing cache of `governance/artifact_census.py` into `listing_cache.py`, keeping its stamp, racy rule and eight-vault limit, and give its listings a kind. Add the corpus kind of design D2: folders, links, unknown kinds and non-page Markdown, with a name digest, keyed by the folder stamp and `ownership._ownership_key()`, under a per-vault cap on folders plus kept entries (`EVERMATTER_LISTING_CACHE_MAX_ENTRIES`, default 50,000) that stops admitting new folders, in its own map of at most eight vaults. Make the shared walker take the cache for folders that `owns_folder` owns, only when `corpus_paths`, `corpus_sources` or a census walk passes it in a server process (the HTTP runtime or a stdio server). Point the monkeypatches and spies of `_list_directory`, `_walk_listings`, `_directory_stamp` and `_CENSUS_RACY_NS` in `tests/test_collection_inventory_census.py`, `tests/test_request_paths_budget.py`, `tests/test_audit_budget.py` and `tests/test_artifact_census_publication.py` at `listing_cache`; a re-export would leave the moved code calling its own unpatched names.
  - Proof: the artifact census and `vault_listing` tests pass with only those patch targets changed, the egress spies in `tests/test_artifact_census_publication.py` record each listing, tests 1.3, 1.4 and 1.6 pass, a cap test shows that at the cap the cache admits no new folder, lists the folders it does not hold with equal output and keeps its hits on the held ones, and a layout test shows that an edit of `unmanaged` makes every corpus entry stale.
- [ ] 3.2 Add the guard of design D3 to `listing_cache.py`: the states, the lease, the `vault_store_listing_mismatch` record that every server process reads and honours, and each server process's startup probe, on a background thread, in its own subfolder of the vault's machine-local state folder, when it is writable and on the vault's volume. Make the full kind obey `off`. Serve a folder only when the device in its key equals the probed device; test it with a folder whose injected stat reports another device and gains an entry without moving its times.
  - Proof: the probe tests of 1.5 pass, a vault whose state folder lies on another volume reads `unproven` with no probe target, and with the cache `off` the artifact census and `vault_listing` list every folder and keep their output.
- [ ] 3.3 Add the comparison of corpus name digests: give `ownership.iter_owned` an optional listing callback, and pass the cache's comparison from `file_watcher._sweep_store`. When no sweep compared within one reconcile interval, run a comparing read in a child process that returns the cross-process parts of the ownership key and each owned folder's stats and digest, only in `on` and after a corpus read ran.
  - Proof: the comparison tests of 1.5 pass, and the importer's report and rows on the fixture equal today's.
- [ ] 3.4 Add D4's line to store status: each server process reports its own state, lease, hits and misses from memory, and every process shows the mismatch record.
  - Proof: a test reads `unknown` for each value before its first measurement, and each value with its as-of time after it. Two server processes on one vault each show their own counts. A CLI status shows the mismatch record and states that its own reads take no cache. A cache at its cap shows "cap reached" with its as-of time.
- [ ] 3.5 Ship groups 1 and 2 and tasks 3.1 to 3.4 in the first pull request, with no state serving a corpus listing. Let the `on` state serve in the second pull request, with the rollback setting `EVERMATTER_DISABLE_LISTING_CACHE` and its reset of the mismatch record, once the Migration Plan's seven days of evidence hold.
  - Proof: in the first release the counts of 1.4 equal today's and status reports the cache's state; in the second they pass as 1.4 says.

## 4. Measurement

Measured numbers stay in the owner's private evidence.

- [ ] 4.1 In the second pull request, add a store-mode trend to `latency-measurements.yml`: a repeated find on the synthetic vault, today's code against the change on the same runner. It does not gate.
  - Proof: one nightly run reports both figures for both builds.
- [ ] 4.2 Record, for a later proposal, whether a native sweep walker meets D6's margin on its fixture, citing the run.
  - Proof: this task records each condition as met, not met or not yet measured.

## 5. Delivery

- [ ] 5.1 Add one user note to each pull request, as `user-notes/README.md` says: the first for the working-set walk's entry rule and the junction on every Python version, the second for the cache serving reads.
  - Proof: the `User note decision` check passes on both pull requests.
- [ ] 5.2 Archive this change with `openspec archive` once groups 1 to 4 have merged. Run the strict gate before and after.
  - Proof: the strict gate passes before and after the archive.
