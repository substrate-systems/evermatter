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
- [ ] 1.7 When 1.3 stops group 1 or any criterion of 1.6 fails, stop group 2. Drop the native lexical requirements from the `context-activation` delta before archive. Groups 3 and 4 continue.
  - Proof: this change's proposal and design state the stop, and its spec deltas carry no native lexical requirement at archive.

## 2. The native lexical stage in production (only after 1.6 passes)

- [ ] 2.1 Create the Rust workspace and the companion distribution as the `native` extra (D8). Build wheels for manylinux and musllinux on x86_64 and aarch64, win_amd64 and macOS arm64.
  - Proof: `uv lock` and `uv sync --frozen` without the extra run with no Rust toolchain. A musllinux image installs the extra from its wheel, and a Linux armv7 install serves the Python admitted ranking.
- [ ] 2.2 Add a build check that fails when a native module for the serving process links SQLite.
  - Proof: the check fails on a test build that links rusqlite, and passes on the lexical module.
- [ ] 2.3 Add `cargo test`, `clippy` and `cargo-deny` to CI. Build each platform's wheel once per workflow and pass it to every job that installs the extra. Reuse main's last build when the Rust source hash has not changed. Generate the licence notices into the wheel.
  - Proof: a pull request that changes no Rust source installs main's wheel without a build. The wheel holds a notice for each statically linked crate.
- [ ] 2.4 Collect and attest the six platform wheels in release recovery, and qualify them with the Python distributions. Install them in every image target through `--find-links`, refusing a source build of the companion.
  - Proof: a release rehearsal fails qualification when one platform wheel is missing. Each image reports the qualified wheel hash, and `docker build .` without the wheels serves the Python admitted ranking.
- [ ] 2.5 Add `EVERMATTER_NATIVE_LEXICAL` with `off` and `auto`, and make `auto` the default. Name the serving engine in the stage's span.
  - Proof: with `auto`, the admitted-ranking assertions pass and find's restricted results equal those with `off`. A span records the engine that served.
- [ ] 2.6 Add the harness's store-mode contended arm to `latency-measurements.yml`, reported against criterion 1's bar.
  - Proof: a nightly run reports the native stage's contended p95, the Python admitted ranking's p95 on the same arm, and the bar.
- [ ] 2.7 After the release is live, read the personal service's sub-spans for the lexical stage under background load.
  - Proof: the owner's private evidence shows the stage's p95 beside a running background pass within the bar of criterion 1.

## 3. Spike 2: three store shapes with the same turn mix, on a branch that never merges (D3, D4)

Spike numbers stay in the owner's private evidence. Each task records its verdict here. Nothing in this group merges to main.

- [ ] 3.1 On a diagnostic branch that is never merged, write one schema file for the four commands of D4 and their replies. Generate the Python and Rust types from it. Serve the commands with today's store code in a Python store process (Arm B).
  - Proof: each command's tests pass against Arm B, and no production call site changes.
- [ ] 3.2 On the same branch, build one Python worker process for derivation and view ticks (D4). Derivation sends apply commands with the queue revisions that it read. Each view tick borrows the write lock and runs `Writer._mutation` and `reconcile_views` unchanged on the worker's own write connection. The worker keeps one release cache for the run, which commit notices keep current.
  - Proof: for the same saves, the worker's rows equal the rows that today's derivation and view ticks write. A save that moves a page after the worker read it makes the store refuse that apply, with no row changed. No commit falls between a tick's first read and its commit. A history over 64 pages completes its sweep while saves commit between ticks.
- [ ] 3.3 On the same branch, build a Rust store process with a tokio writer task and one rusqlite write connection (Arm C). Open it with the durability settings of D6. The same worker feeds it.
  - Proof: the commands' tests pass against Arm C, and a check reads the same durability settings from every arm's connection.
- [ ] 3.4 Give Arms B and C commit notices, own-write revision waits and the two save paths of D4. A notice carries the revisions around its commit, its changed paths, its resolver delta, its collections and its history reselections. Whole saves run today's code in the serving process under a lent write lock, and the store checks each stamped save's stamp.
  - Proof: in each arm, a commit runs `find.on_store_commit` in the serving process, and an own-write read sees its revision. The store refuses a stamped save whose key moved, with nothing changed. The serving process decides it once more, then runs it whole. No other commit falls between a whole save's reads and its commit.
- [ ] 3.5 Seed the scratch vault with one collection whose history spans more than 64 pages. Run the three arms on both save mixes of D3, with two parallel synthetic uploads at the store load target's save rate. Run five repeats in the order of D2.
  - Proof: one report holds every metric of D3 for every arm, mix and repeat, including lend holds with view ticks apart and view freshness. It states whether each arm's history check passed, lists the spike's shortcuts and names the disk levers in the build.
- [ ] 3.6 Judge the verdict of D3 on the mix that matches keep-saves' S2 decision. Until keep-saves decides S2, judge both mixes, and take the later outcome in D3's list when they differ. Record the outcome here.
  - Proof: this task states each ratio of D3 against its margin for each mix judged. It records each arm's history check and view lag and the outcome, and names the private report.
- [ ] 3.7 When Arm B or Arm C wins, propose the follow-up change of D9 with the verdict and the measurements. When Arm A wins, record that no follow-up store change opens.
  - Proof: the follow-up's proposal cites 3.6's verdict and covers every item of D9's list, or this task records that Arm A won.

## 4. Python interim: background work gives way to requests (D5)

This group starts now and does not wait for the spikes.

- [ ] 4.1 Inventory every thread in the serving process other than request threads and the store thread. Record D5's four facts and each thread's treatment: move, yield or wait.
  - Proof: the inventory lists each thread by name with its facts, its treatment and the reason for that treatment.
- [ ] 4.2 Give each thread that stays in process its treatment. Add yield points to threads that have none, and split long units. Start waiting threads after a quiet gap or their maximum wait, and bound background native pools. Add a setting that returns each thread.
  - Proof: for each treated thread, a test starts the thread and an activation together. The thread parks at its next yield point or waits to start until the activation ends. Under a continuous request stream, a waiting thread starts by its maximum wait.
- [ ] 4.3 Add a supervised low-priority child for background work, on the `sensor_worker` pattern and `runtime_resources.lower_background_priority`. Connect it over an inherited pipe, and give it a progress floor.
  - Proof: a test stops the child mid-pass and the next child resumes it. A store write that the child attempts fails.
- [ ] 4.4 Split `importer.sweep()` into its hashing walk and its import. Run the walk of later store-mode sweeps in the child, and import the reported paths in the serving process.
  - Proof: the child detects an outside edit made while the service serves requests, and the serving process imports it. The request process runs no reconcile walk.
- [ ] 4.5 Move the store corpus warm-up's build into the child. The child writes the product to its own file, and the serving process reads it in bounded steps.
  - Proof: on the harness's store-mode restricted arm, the stage's p95 beside a build in the child is at most 1.5 times its p95 alone. No single read of the product holds the GIL past one bounded step.
- [ ] 4.6 Build D5's contention drill on a scratch vault, and add one nightly repeat to `latency-measurements.yml`. Run it on today's code and on the interim, with five repeats each, on manual dispatch.
  - Proof: the drill on the interim meets both of D5's gate results. This task records the verdict and names the private report that holds the numbers.
- [ ] 4.7 Run D7's check now: install the service profile on a free-threaded interpreter, import every module and read `sys._is_gil_enabled()`.
  - Proof: this task records the result and the modules that turned the GIL back on.
- [ ] 4.8 After the release is live, sample the personal service's per-thread CPU and match each slow call against the background threads that overlapped it.
  - Proof: the owner's private evidence shows no slow call that overlaps a thread without its treatment.

## 5. Closure

- [ ] 5.1 Archive this change with `openspec archive` once the tasks that its spike verdicts keep have merged. Run the strict gate before and after.
  - Proof: the strict gate passes before and after the archive.
