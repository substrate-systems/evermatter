## 1. Spike 1: attribute the lexical stage, then build natively only what holds its time (D2)

Spike numbers stay in the owner's private evidence. Each task records its verdict per criterion here.

- [x] 1.1 Add sub-spans inside `lexical.query` for admission, catalogue rows, the FTS5 match, statistics, postings and scoring. Merge them to main, so that a release carries them.
  - Proof: a test activates a turn for a restricted caller on a store-mode vault and reads all six sub-spans from its trace.
  - Done: `tests/test_vault_store_lexical_cut.py::test_a_restricted_activation_times_each_stage_of_its_lexical_query` reads `lexical.query.admission`, `.catalogue_rows`, `.match`, `.statistics`, `.postings` and `.scoring` from the trace, and their sum stays within `lexical.query`.
- [ ] 1.2 Add a store-mode arm with a restricted caller to `scripts/activation_lexical_latency.py`, so that ranking runs on admission. Add the contention arms to both harness arms: 1, 2 and 4 busy pure-Python threads at the service's switch interval, and two upload threads. Run each comparison as five repeated A/B pairs, and report each metric with its spread.
  - Proof: a scratch run on today's code reports every metric and sub-span for each corpus and arm. Its vault and service state stay in scratch. Check native opens separately from Python events. Allow code, interpreter, library, package configuration and operating system reads outside scratch.
  - Partial proof: scratch runs covered Zipf and Japanese corpora in both modes and every contention arm. Python reported no outside reads in the events it observed. Native I/O, symlink targets and descriptor-relative paths still need independent verification. Task 1.3 needs a quiet runner.
  - Held-file check: the harness samples every file its child holds open or mapped, after the build and after each condition, by the path the kernel resolves (`held_outside`). A test proves that a file opened through a symlink in scratch is named by its target outside. Scratch runs of both arms reported no held file outside scratch and no outside read. Only a separate rerun of the upload condition proves the check with completed uploads. Opens that native code closes between two samples remain unverified, because no syscall tracer ran.
- [ ] 1.3 Run the attribution on today's code in both harness arms. After 1.1 ships in a release, read the personal service's live sub-spans. Record which sub-spans hold the stage's time. When comparable restricted store traces show that admission or the FTS5 match holds it, stop group 1 here and report that part as the target of a Python fix.
  - Proof: this task records each sub-span's share per arm and whether the file-mode arm shows the store-mode arm's profile, and names the private report.
  - Verdict: the stop rule fired: in the busy-thread conditions that D2's bar uses, the attribution found the stage's time outside the stages that a native call would replace. Beside uploads, the recount of kept postings is a Python cache cost. Spike 1 stops. Its targets are Python-side: admission's per-request work, and the FTS5 match beside busy threads on an unspaced-script corpus. Group 3 (background work gives way to requests) is the lever for the match beside background work. The match under concurrent requests stays open. The admission fix lies outside this change. It has no issue or change yet, and its diagnosis left one design choice open.
  - Rests on: harness runs of the Zipf and unspaced-script corpora on 4,000-page stores, two A/B pairs, on a loaded host with a laptop cross-check. The personal service's live sub-spans are still unread. The file arm does not show the store arm's profile. The owner's private spike 1 report of 2026-12-13 names the sub-spans and holds every number.
  - Harness artifact: the attribution ran before the harness started the writer-lease renewer, as the service does. Turns that reacquired the store inflated admission's slowest turns. The stop does not depend on them. Any later before/after on the store arm reruns its baseline on a harness that starts the writer-lease renewer, and never reuses spike 1's numbers.
- [ ] 1.4 On a diagnostic branch that is never merged, build the native call for the sub-spans that hold the time, as D2 sets out. Build the numpy arm on the same branch. Feed each candidate's index after each lexical-row commit, and build it in bounded batches.
  - Proof: the exact-ranking and withheld-page assertions pass against each candidate with its own control. A query pinned to another generation gets the Python admitted ranking's answer, which serves until each build completes.
  - Not completed: 1.3 stopped group 1. Both candidates exist only on the diagnostic branch. A randomized parity check found that each candidate matched the Python scorer score for score, given Python's corpus statistics. The native candidate passed the exact-ranking and withheld-page assertions with its served control. The numpy arm did not run them, and neither candidate is fed after each lexical-row commit.
- [ ] 1.5 Run the spike workload on both harness arms for today's ranking, the numpy arm and the native stage. Run each comparison with five repeats in the order A1, B1, B2, A2.
  - Proof: one report holds every corpus, arm, engine and repeat, with its spread, and each candidate's memory and first build time.
  - Not run: 1.3 stopped group 1.
- [ ] 1.6 Judge D2's six criteria for each candidate, and record the verdict for each one and D2's outcome here. Record whether each candidate's scores match the reference bit for bit.
  - Proof: this task lists each criterion per candidate with pass or fail, and names the private report that holds its numbers.
  - Not judged: 1.3 stopped group 1 before 1.5, so neither candidate has a verdict and D2 builds nothing. 1.4 records the parity check that ran.
- [x] 1.7 When 1.3 stops group 1, the numpy arm ships, or the native stage fails a criterion of 1.6, stop group 2. Before archive, remove the native-only requirements from the `context-activation` delta. If neither candidate ships, remove all candidate requirements. If the numpy arm ships, retain the shared requirements under 1.8. Drop every `software-release` requirement too: the companion wheels, the optional extra, the images' companion and the SQLite-link build check. Delete a delta file that keeps no requirement, and its line under Modified Capabilities. Group 3 continues.
  - Proof: this change's proposal and design state the stop. At archive, its spec deltas carry no native lexical, companion or SQLite-link requirement.
  - Trigger met: 1.3 stopped group 1, so group 2 stops.
  - Done: neither candidate ships, so every requirement left the `context-activation` delta, the native-only ones included. They covered the native engine's scope, its GIL-released call, its contended bar, its admitted-page statistics, its ranking parity, its fallback and its background build. Every requirement left the `software-release` delta: the companion wheels, the optional extra, the images' companion and the SQLite-link build check. Neither file kept a requirement, so both files and their lines under Modified Capabilities are gone. The proposal and design state the stop.
- [ ] 1.8 When 1.6 ships the numpy arm, move it from the diagnostic branch into production behind a setting that returns the Python admitted ranking. Express the shared `context-activation` requirements without naming an engine. Keep admission, exact ranking, the index update after commit, generation checks, fallback, engine reporting and the bounded background build.
  - Proof: the exact-ranking and withheld-page assertions pass against the numpy arm. The store-mode run clears D2's bar and beats the current ranking beyond the spread of the repeats. Cover an index that lags a pinned query and a request during the first build.
  - Not run: 1.3 stopped group 1, so the numpy arm does not ship.

## 2. The native lexical stage in production (only when 1.6 keeps the native stage)

1.3 stopped group 1, so this group does not start (1.7).

- [ ] 2.1 Create the Rust workspace and the companion distribution as the `native` extra (D5). Build wheels for manylinux and musllinux on x86_64 and aarch64, win_amd64 and macOS arm64.
  - Proof: `uv lock` and `uv sync --frozen` without the extra run with no Rust toolchain. A musllinux image installs the extra from its wheel, and a Linux armv7 install serves the Python admitted ranking.
  - Not run: 1.3 stopped group 1.
- [ ] 2.2 Add a build check that fails when a native module for the serving process links SQLite.
  - Proof: the check fails on a test build that links rusqlite, and passes on the lexical module.
  - Not run: 1.3 stopped group 1.
- [ ] 2.3 Add `cargo test`, `clippy` and `cargo-deny` to CI. Build each platform's wheel once per workflow and pass it to every job that installs the extra. Reuse main's last build when the Rust source hash has not changed. Generate the licence notices into the wheel.
  - Proof: a pull request that changes no Rust source installs main's wheel without a build. The wheel holds a notice for each statically linked crate.
  - Not run: 1.3 stopped group 1.
- [ ] 2.4 Collect and attest the six platform wheels in release recovery, and qualify them with the Python distributions. Install them in every image target through `--find-links`, refusing a source build of the companion.
  - Proof: a release rehearsal fails qualification when one platform wheel is missing. Each image reports the qualified wheel hash, and `docker build .` without the wheels serves the Python admitted ranking.
  - Not run: 1.3 stopped group 1.
- [ ] 2.5 Add `EVERMATTER_NATIVE_LEXICAL` with `off` and `auto`, and make `auto` the default. Name the serving engine in the stage's span.
  - Proof: with `auto`, the admitted-ranking assertions pass and find's restricted results equal those with `off`. A span records the engine that served.
  - Not run: 1.3 stopped group 1.
- [ ] 2.6 Add the harness's store-mode contended arm to `latency-measurements.yml`, reported against criterion 1's bar.
  - Proof: a nightly run reports the native stage's contended p95, the Python admitted ranking's p95 on the same arm, and the bar.
  - Not run: 1.3 stopped group 1.
- [ ] 2.7 After the release is live, read the personal service's sub-spans for the lexical stage under background load.
  - Proof: the owner's private evidence shows the stage's p95 beside a running background pass within the bar of criterion 1.
  - Not run: 1.3 stopped group 1.

## 3. Python interim: background work gives way to requests (D3)

This group starts now and does not wait for spike 1.

- [ ] 3.1 Inventory every thread in the serving process other than request threads and the store thread. Record D3's four facts and each thread's treatment, or that it runs none of D3's kinds of background work: yield, wait, do less, or stay with its reason.
  - Proof: the inventory lists each thread by name with its facts, and its treatment with the reason for it, or that it runs none of D3's kinds of background work.
- [ ] 3.2 Give each thread that runs background work its treatment. Add yield points to threads that have none, run every whole-vault step inside its bulk scope, and split long units, the sweep's known-hash read and its post-walk loop among them. Start waiting threads after a quiet gap or their maximum wait, bound background native pools, and make each warm-up that restarts after every change coalesce its restarts or update only what changed. Passes that meet the same request share one progress floor, which the wait share setting sets for every pass without a share of its own.
  - Proof: for each treated thread, a test starts the thread and an activation together. The thread parks at its next yield point or waits to start until the activation ends. Under a continuous request stream, a waiting thread starts by its maximum wait. Under a stream of saves and requests from readers that do not abstain on lag, a warm-up that does less runs at most once per gap after its own last build. Cold triggers leave at most one rerun per build. An incremental update leaves what a full rebuild leaves.
  - Done in the first 3.2 batch: warm-ups coalesce, each with one pending build that records the newest key a trigger brought, and a save during a build gets one rerun. A restricted caller's catch-up starts without its gap. The context catalogue's fold yields in its read phase. The query resolver builds outside its lock, yields, and applies a save that lands during its build.
  - Done in the second 3.2 batch: the start-up media reconcile runs in a bulk scope that the service's shutdown ends, and its bound-originals walk yields per sidecar. A store-thread derivation turn waits for a request between two pages of a batch whose transaction holds no allocation lock. Each has a contract test in `tests/test_background_jobs_give_way.py` that fails without the change.
  - Open: the activation index warm-up reads its whole stored catalogue in one transaction. The sweep's unowned pass reads the path and hash of every stored page, and lists the corpus, without a yield. The resolver's corpus listing and metadata prefetch do not yield yet. The store-mode warm-up's semantic step stays foreground until a measured write-refusal window says otherwise. Within a derivation batch, the closing step before its commit (scope writes, settle and queue delete) and the derivation of one heavy page run without a yield.
- [ ] 3.3 Decide whether a child process runs the sweep's detection walk (D3, "The child: deferred"). On the releases that carry every treatment of 3.2, count real recalls as D3 sets out.
  - Proof: this task records each of D3's three conditions, whether the child is built or closed, and the private report that holds the numbers. A verdict to build names the new change that carries the child's requirements. The same sampling shows that no slow call overlaps a thread that runs background work without its treatment.
  - Pre-check, on the release that carries #4251 but not all of 3.2: it decided nothing, because that release lacks 3.2, and condition 3 was not judged. It found the open stretches that 3.2 now lists. Before the release that carries 3.2 installs, a driven baseline of D3's shape runs on the installed release. 3.3 decides on the first release that carries 3.2. The owner's private evidence holds the numbers.
- [ ] 3.4 Build D3's contention drill on a scratch vault, and add one nightly repeat to `latency-measurements.yml`. Run it on today's code and on the interim, with five repeats each, on manual dispatch.
  - Proof: the drill on the interim meets both of D3's gate results. This task records the verdict and the private report that holds the numbers.
- [x] 3.5 Run D4's check now: install the service profile on a free-threaded interpreter, import every module and read `sys._is_gil_enabled()`.
  - Proof: this task records the result and the modules that turned the GIL back on.
  - Done: the check failed, so D4 holds. The profile does not install from wheels: `rawpy` publishes no free-threaded wheel, and `safetensors` publishes only abi3 wheels, which a free-threaded interpreter does not load. With `rawpy` left out, every Evermatter module imports with the GIL off, but the model stack loads lazily. Imported one per process, `lxml.etree`, `ctranslate2._ext` and `triton._C.libtriton` turn the GIL back on.

## 4. Closure

- [ ] 4.1 Archive this change with `openspec archive` once tasks 1.2, 1.3 and 3.1 to 3.5 are done. Tasks 1.4 to 1.6, 1.8 and group 2 do not run, because 1.3 stopped them. Task 1.2 holds the archive until a syscall tracer verifies the opens that native code closes between two samples. Run the strict gate before and after.
  - Proof: the strict gate passes before and after the archive.
