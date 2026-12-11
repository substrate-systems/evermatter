## 1. Spike 1: attribute the lexical stage, then build natively only what holds its time (D2)

Spike numbers stay in the owner's private evidence. Each task records its verdict per criterion here.

- [ ] 1.1 Add sub-spans inside `lexical.query` for admission, catalogue rows, the FTS5 match, statistics, postings and scoring. Merge them to main, so that a release carries them.
  - Proof: a test activates a turn for a restricted caller on a store-mode vault and reads all six sub-spans from its trace.
- [ ] 1.2 Add a store-mode arm with a restricted caller to `scripts/activation_lexical_latency.py`, so that ranking runs on admission. Add the contention arms to both harness arms: 1, 2 and 4 busy pure-Python threads at the service's switch interval, and two upload threads. Run each comparison as five repeated A/B pairs, and report each metric with its spread.
  - Proof: a scratch run on today's code reports every metric and sub-span for each corpus and arm, and reads no path outside its scratch root.
- [ ] 1.3 Run the attribution on today's code in both harness arms. After 1.1 ships in a release, read the personal service's live sub-spans. Record which sub-spans hold the stage's time. When admission or the FTS5 match holds it, stop group 1 here and report that part as the target of a Python fix.
  - Proof: this task records each sub-span's share per arm and whether the file-mode arm shows the store-mode arm's profile, and names the private report.
- [ ] 1.4 On a diagnostic branch that is never merged, build the native call for the sub-spans that hold the time, as D2 sets out. Feed the index after each lexical-row commit, and build it in bounded batches.
  - Proof: the exact-ranking and withheld-page assertions pass against the native engine with a native control. A query pinned to another generation gets the Python admitted ranking's answer, which serves until the build completes.
- [ ] 1.5 Run the spike workload on both harness arms, with five repeats in the order A1, B1, B2, A2.
  - Proof: one report holds every corpus, arm and repeat, with its spread.
- [ ] 1.6 Judge the five continue criteria of D2 and record the verdict for each one here. Record whether the scores match the reference bit for bit.
  - Proof: this task lists each criterion with pass or fail and names the private report that holds its numbers.
- [ ] 1.7 When 1.3 stops group 1 or any criterion of 1.6 fails, stop group 2. Drop the native lexical requirements from the `context-activation` delta before archive. Groups 3 to 6 continue.
  - Proof: this change's proposal and design state the stop, and its spec deltas carry no native lexical requirement at archive.

## 2. The native lexical stage in production (only after 1.6 passes)

- [ ] 2.1 Create the Rust workspace and the companion distribution as the `native` extra (D8). Build wheels for manylinux and musllinux on x86_64 and aarch64, win_amd64 and macOS arm64.
  - Proof: `uv lock` and `uv sync --frozen` without the extra run with no Rust toolchain. A musllinux image installs the extra from its wheel, and a Linux armv7 install serves the Python admitted ranking.
- [ ] 2.2 Add a build check that fails when a native module for the serving process links SQLite.
  - Proof: the check fails on a test build that links rusqlite, and passes on the lexical module.
- [ ] 2.3 Add `cargo test`, `clippy` and `cargo-deny` to CI. Build each platform's wheel once per workflow and pass it to every job that installs the extra. Reuse main's last build when the Rust source hash has not changed. Generate the licence notices into the wheel.
  - Proof: a pull request that changes no Rust source installs main's wheel without a build. The wheel holds a notice for each statically linked crate and for SQLite.
- [ ] 2.4 Collect and attest the six platform wheels in release recovery, and qualify them with the Python distributions. Install them in every image target through `--find-links`, refusing a source build of the companion.
  - Proof: a release rehearsal fails qualification when one platform wheel is missing. Each image reports the qualified wheel hash, and `docker build .` without the wheels serves the Python engines.
- [ ] 2.5 Add `EVERMATTER_NATIVE_LEXICAL` with `off` and `auto`, and make `auto` the default. Name the serving engine in the stage's span.
  - Proof: with `auto`, the admitted-ranking assertions pass and find's restricted results equal those with `off`. A span records the engine that served.
- [ ] 2.6 Add the harness's store-mode contended arm to `latency-measurements.yml`, reported against criterion 1's bar.
  - Proof: a nightly run reports the native stage's contended p95, the Python admitted ranking's p95 on the same arm, and the bar.
- [ ] 2.7 After the release is live, read the personal service's sub-spans for the lexical stage under background load.
  - Proof: the owner's private evidence shows the stage's p95 beside a running background pass within the bar of criterion 1.

## 3. Typed store commands (D4)

- [ ] 3.1 Write one schema file for every store command and reply. Generate the Python and Rust types from it, and add a test that fails when either side drifts from it.
  - Proof: a test that adds a field to the schema without regenerating the bindings fails.
- [ ] 3.2 Build the first slice on the spike branch: commit, apply derived rows, checkpoint and reserve, served by today's store code behind the transport. Apply derived rows carries derivation writes and the queue revisions that they read. A view tick is a reserve command followed by a commit with the reserved revision.
  - Proof: each command's black-box tests pass through the adapter, and no production call site changes.
- [ ] 3.3 After 4.7 picks Arm B or Arm C, and after `keep-saves-off-the-store-thread` decides S2, take the matching branch. When S2 ships, give commands the validity stamp of keep-saves task 3.6. When keep-saves closes S2, record that every save takes the whole path.
  - Proof: with S2 shipped, the store refuses a commit as retryable when a key of its stamp moved. Its rows stay byte-identical. With S2 closed, this task records the branch.
- [ ] 3.4 With the same gate, send stampless saves down the whole path under a reservation, and every save when keep-saves closes S2. Decide a stamped save again once after a stale refusal, then send it down the whole path.
  - Proof: tests for a restricted caller, unmatched status dependencies and a stale definitions witness each run whole. A decision under a reservation sends the store no other command. A contended run keeps stale refusals at or under 1% of saves.
- [ ] 3.5 With the same gate, classify the store test modules into black-box candidates and tests of Python internals. Meet D4's coverage target.
  - Proof: every `store-engine` scenario, and every canonical scenario that names the collection store or store mode, has a black-box test that runs on both engines.
- [ ] 3.6 With the same gate, move each remaining call site of `StoreServer.call`, `call_store_unit`, `call_record_request` and `read_write_terminal` to a command. Ship the drop-record migration of D10 with them.
  - Proof: a check fails when a new call passes a callable to the store, and each moved call site has its black-box tests. On the Python engine, readers check the drop records before they reuse a kept decision. Before the clocks go, `tests/test_collection_store_release_cache.py` and `tests/test_vault_store_kept_admission.py` pass unchanged on the records path. A new test starts a reader between a drop record's write and its `COMMIT`. That reader returns what a fresh decision returns at its snapshot.

## 4. Spike 2: three store shapes with the same turn mix (D3)

- [ ] 4.1 On a diagnostic branch, build one Python worker process that runs derivation and view ticks (D4). Derivation sends apply derived rows commands with the queue revisions that it read. Each view tick runs as a reserved unit: reserve, read beside the store, stage, recheck the path guards, then commit with the reserved revision.
  - Proof: for the same saves, the worker's rows equal the rows that today's derivation and view ticks write. A save that moves a page after the worker read it makes the store refuse that derivation apply, with no row changed. No commit falls between a view tick's reads and its commit. An outside edit before the tick's guard recheck gets no publication over it.
- [ ] 4.2 On the same branch, run today's store code as a Python writer process that serves the first slice (Arm B). The worker of 4.1 feeds it.
  - Proof: the first slice's black-box tests pass against Arm B.
- [ ] 4.3 On the same branch, build a Rust store process with a tokio writer task and one rusqlite write connection (Arm C). The same worker feeds it.
  - Proof: the first slice's black-box tests pass against Arm C.
- [ ] 4.4 On the same branch, add the drop-record migration of D10. Make both writers write drop records and detect an unaccounted commit as `ReleaseCache` does today. Make both check carried rows against the declared collections.
  - Proof: on both arms, a commit that names one collection records it, and a statement outside the writer's count records a drop of every decision. A rolled-back command leaves no record. A trigger's changes keep a commit accounted. A carried row outside the declared collections records a drop of every decision. Each command's declared collections cover the collection rows that it changed. Both arms write the same records for the same commands.
- [ ] 4.5 Give Arms B and C the other coupling replacements of D1 and D10. They are the reader's check of drop records with its binding and retention, commit notices with merges and gap catch-up, and own-write revision waits.
  - Proof: in each arm, a commit runs `find.on_store_commit` in the serving process, and an own-write read sees its revision. A commit that names one collection makes a reader decide that collection's decisions and the unowned ones afresh, and reuse the others. When a test kills the store process after such a commit and before its notice, a reader still decides afresh. The notice gap runs no hook for the lost commit. A store restart closes the kept map, and a restored store that reuses sequences matches no earlier decision. A full notice buffer merges notices, and the resolver advances across the merged range.
- [ ] 4.6 Run the three arms on both save mixes of D3, with two parallel synthetic uploads at the store load target's save rate. Run five repeats in the order of D2.
  - Proof: one report holds every metric of D3 for every arm, mix and repeat. It includes reservation holds with view ticks apart, stale applies, drop-record cost and the case-4 share. It names the disk levers in the build.
- [ ] 4.7 Judge the verdict of D3 on the mix that matches keep-saves' S2 decision. Until keep-saves decides S2, judge both mixes, and take the later outcome in D3's list when they differ. Record the outcome here. When Arm B wins, record that a follow-up change proposes the Python store process.
  - Proof: this task states each ratio of D3 against its margin for each mix judged, names the outcome and names the private report.
- [ ] 4.8 Trim the `store-engine` delta to the verdict before archive. When Arm B wins, drop the requirements for the Rust engine. When Arm A wins, drop the capability and the drop-record migration, because typed commands stop at the first slice.
  - Proof: at archive, every `store-engine` requirement has a merged task behind it.

## 5. The Rust store engine (only after 4.7 picks Arm C)

- [ ] 5.1 Run D7's check again: install the service profile on a free-threaded interpreter, import every module and read `sys._is_gil_enabled()`.
  - Proof: this task records the result, and a GIL that stays off reopens D7 before 5.2 starts.
- [ ] 5.2 Build the Rust store engine with rusqlite and its bundled SQLite on the existing schema. Add the schema check against the bundled and the oldest supported SQLite, and the durability-settings test of D6.
  - Proof: the black-box suite passes on both engines in CI, and the settings test reads the same values from both engines.
- [ ] 5.3 Start, supervise and restart the store process from the serving process. Refuse a vault's store requests as retryable while its store is down. Return a vault to the Python engine after repeated exits, once the old process no longer holds the writer.
  - Proof: a test that kills the store process mid-stream loses no acknowledged write, refuses as retryable meanwhile, and falls back after repeated kills.
- [ ] 5.4 Add the per-vault engine setting and its operator command. Report the engine in use and the reason in status.
  - Proof: a test switches one vault to `rust` and back to `python` on the same files, and another vault keeps its engine throughout.
- [ ] 5.5 Run the store load drill and `scripts/store_mode_rehearsal.py` on the Rust engine.
  - Proof: the drill clears its bars on the Rust engine, and the rehearsal's kill trials leave nothing to repair.
- [ ] 5.6 Switch the owner's own vault, then each Cloud cell one at a time. Each switch waits until the previous vault has served a release.
  - Proof: the owner's private evidence shows each vault's acknowledgement p95 before and after, and records a rehearsed rollback on each vault.

## 6. Python interim: background work gives way to requests (D5)

This group starts now and does not wait for the spikes.

- [ ] 6.1 Inventory every thread in the serving process other than request threads and the store thread. Record D5's four facts and each thread's treatment: move, yield or wait.
  - Proof: the inventory lists each thread by name with its facts, its treatment and the reason for that treatment.
- [ ] 6.2 Give each thread that stays in process its treatment. Add yield points to threads that have none, and split long units. Start waiting threads after a quiet gap or their maximum wait, and bound background native pools. Add a setting that returns each thread.
  - Proof: for each treated thread, a test starts the thread and an activation together. The thread parks at its next yield point or waits to start until the activation ends. Under a continuous request stream, a waiting thread starts by its maximum wait.
- [ ] 6.3 Add a supervised low-priority child for background work, on the `sensor_worker` pattern and `runtime_resources.lower_background_priority`. Connect it over an inherited pipe, and give it a progress floor.
  - Proof: a test stops the child mid-pass and the next child resumes it. A store write that the child attempts fails.
- [ ] 6.4 Split `importer.sweep()` into its hashing walk and its import. Run the walk of later store-mode sweeps in the child, and import the reported paths in the serving process.
  - Proof: the child detects an outside edit made while the service serves requests, and the serving process imports it. The request process runs no reconcile walk.
- [ ] 6.5 Move the store corpus warm-up's build into the child. The child writes the product to its own file, and the serving process reads it in bounded steps.
  - Proof: on the harness's store-mode restricted arm, the stage's p95 beside a build in the child is at most 1.5 times its p95 alone. No single read of the product holds the GIL past one bounded step.
- [ ] 6.6 Build D5's contention drill on a scratch vault, and add one nightly repeat to `latency-measurements.yml`. Run it on today's code and on the interim, with five repeats each, on manual dispatch.
  - Proof: the drill on the interim meets both of D5's gate results. This task records the verdict and names the private report that holds the numbers.
- [ ] 6.7 Run D7's check now: install the service profile on a free-threaded interpreter, import every module and read `sys._is_gil_enabled()`.
  - Proof: this task records the result and the modules that turned the GIL back on.
- [ ] 6.8 After the release is live, sample the personal service's per-thread CPU and match each slow call against the background threads that overlapped it.
  - Proof: the owner's private evidence shows no slow call that overlaps a thread without its treatment.

## 7. Closure

- [ ] 7.1 Archive this change with `openspec archive` once the tasks that its spike verdicts keep have merged. Run the strict gate before and after.
  - Proof: the strict gate passes before and after the archive.
