## 1. Spike 1: the lexical stage as one native call (D2)

Spike numbers stay in the owner's private evidence. Each task records its verdict per criterion here.

- [ ] 1.1 Extend `scripts/activation_lexical_latency.py` with the contention arms. Three arms run 1, 2 and 4 busy pure-Python threads at the service's switch interval (`runtime_resources.configure_gil_switch_interval`). One arm runs two threads that each upload a generated file through the same process's upload door. Report p50 and p95, thread CPU time, voluntary context switches and the named-page-first rate. Also report the index update cost per page write, the index build time and resident memory.
  - Proof: a scratch run on today's FTS5 rung reports every metric for each corpus and arm, and reads no path outside its scratch root.
- [ ] 1.2 On a diagnostic branch that is never merged, build the native lexical index and scorer as one PyO3 call. The call releases the GIL for its whole length. It takes stems, the term budget, the corroboration rule and an admitted-set handle, and returns ranked paths and scores.
  - Proof: `tests/test_admitted_ranking_equivalence.py` passes unchanged against the native engine, including the withheld-page case.
- [ ] 1.3 Feed the native index from the code paths that write the lexical rows, keyed by catalogue generation. A query pinned to another generation, a missing module or a native error serves the existing rung.
  - Proof: a test edits a page between two queries and gets the new page's rank from the native engine. A query pinned to an older generation gets today's answer from the existing rung.
- [ ] 1.4 Run the spike workload on the Zipf corpus at 4,000 and 20,000 pages and on the unspaced-script variant. Run each corpus alone, beside 1, 2 and 4 busy threads, and beside two uploads, in the order A1, B1, B2, A2.
  - Proof: one report holds both arms for every corpus and arm, measured on one machine in one session.
- [ ] 1.5 Judge the four continue criteria of D2 and record the verdict for each one here. Record whether the scores match the reference bit for bit.
  - Proof: this task lists each criterion with pass or fail and names the private report that holds its numbers.
- [ ] 1.6 If the contended p95 does not improve on today's, stop groups 2 and 5. Apply the owner's answer to open question 1, and move the effort to group 6.
  - Proof: this change's proposal and design state the stop, and its spec deltas drop the native lexical requirements before archive.

## 2. The native lexical stage in production (only after 1.5 passes)

- [ ] 2.1 Create the Rust workspace and the companion distribution (D8), built with maturin and PyO3 `abi3-py311`. The main distribution depends on it at the same version, with markers for manylinux x86_64, manylinux aarch64, win_amd64 and macOS arm64.
  - Proof: `uv lock` resolves on every supported platform, and a pure-wheel install on an unmarked platform imports the package and serves the existing rung.
- [ ] 2.2 Add a build check that fails when a native module for the serving process links SQLite.
  - Proof: the check fails on a test build that links rusqlite, and passes on the lexical module.
- [ ] 2.3 Add `cargo test`, `clippy` and `cargo-deny` to CI. Build each platform's wheel once per workflow and pass it to every job that imports it. Reuse main's last build when the Rust source hash is unchanged.
  - Proof: a pull request that changes no Rust source installs main's wheel without a build. One that changes Rust builds on all four platforms.
- [ ] 2.4 Collect and attest the four platform wheels in release recovery, and qualify them with the Python distributions. Install the release's own wheel in the amd64 and arm64 Cloud images.
  - Proof: a release rehearsal fails qualification when one platform wheel is missing, and each image reports the qualified wheel hash.
- [ ] 2.5 Add `native` to `EVERMATTER_LEXICAL_BACKEND`, then make `auto` choose it when the module is installed and its index is current. Name the serving engine in the stage's span.
  - Proof: the golden test (`tests/test_retrieval_golden.py`) clears its floors with `native`, and a span records the engine that served.
- [ ] 2.6 Add the contention bar to the latency contract. Beside two busy threads, the native stage's p95 is at most 1.5 times its unloaded p95 on the harness corpora.
  - Proof: `tests/test_request_latency_contract.py` reads the new bar, and the nightly latency measurements report it.
- [ ] 2.7 After the release is live, read the personal service's spans for the lexical stage under background load.
  - Proof: the owner's private evidence shows the stage's p95 beside a running background pass within the bar of 2.6.

## 3. Typed store commands (D4)

- [ ] 3.1 Write one schema file for every store command and reply. Generate the Python and Rust types from it, and add a test that fails when either side drifts from it.
  - Proof: a test that adds a field to the schema without regenerating the bindings fails.
- [ ] 3.2 Define the first commands: commit, apply derived rows and checkpoint. Each carries the principal, the policy snapshot, the request budget, the page revisions it read and the policy generation.
  - Proof: the store refuses a commit whose revision moved after the decision as retryable. Its rows are byte-identical before and after.
- [ ] 3.3 Serve those commands on the Python engine through one adapter, and route the save path through them. Build on the split of `keep-saves-off-the-store-thread` S2.
  - Proof: the existing save tests pass, and no closure reaches `StoreServer.call` from the save path.
- [ ] 3.4 Classify the store test modules into black-box candidates and tests of Python internals. Convert the candidates that drive the store only through commands, and add black-box tests for each command.
  - Proof: the black-box suite runs through the adapter with an engine parameter, and passes on the Python engine.
- [ ] 3.5 Move each remaining call site of `StoreServer.call`, `call_store_unit`, `call_record_request` and `read_write_terminal` to a command, one command at a time.
  - Proof: a check fails when a new call passes a callable to the store, and each moved call site has its black-box tests.

## 4. Spike 2: the write queue as its own Rust process (D3)

- [ ] 4.1 On a diagnostic branch, build a Rust store process with a tokio writer task and one rusqlite write connection. It serves commit, apply derived rows and checkpoint for one synthetic vault, and a Python worker drains the derivation intents.
  - Proof: the black-box suite's commit, derive and checkpoint tests pass against the spike process.
- [ ] 4.2 Run the same save script on both engines with two parallel synthetic uploads. Use the save rate of the store load target (`make-vault-store-canonical` D13) and the order A1, B1, B2, A2.
  - Proof: one report holds both arms. It gives the acknowledgement p50 and p95, the queue wait, the derivation lag, the checkpoint time and every refusal by code.
- [ ] 4.3 Judge the success criterion of D3 and record the verdict here.
  - Proof: this task states whether the queue wait still dominates the acknowledgement p95 and whether any save was refused, and names the private report.

## 5. The Rust store engine (only after 1.5 and 4.3 pass, or per the answer to open question 1)

- [ ] 5.1 Re-check D7: install the service profile on a free-threaded interpreter, import every module and read `sys._is_gil_enabled()`.
  - Proof: this task records the result, and a GIL that stays off reopens D7 before 5.2 starts.
- [ ] 5.2 Build the Rust store engine with rusqlite and its bundled SQLite on the existing schema. Add the test that checks the schema against both SQLite versions.
  - Proof: the black-box suite passes on both engines in CI.
- [ ] 5.3 Start, supervise and restart the store process from the serving process. Refuse a vault's store requests as retryable while its store is down. Return a vault to the Python engine after repeated exits, once the old process no longer holds the writer.
  - Proof: a test that kills the store process mid-stream loses no acknowledged write, refuses as retryable meanwhile, and falls back after repeated kills.
- [ ] 5.4 Add the per-vault engine setting and its operator command. Report the engine in use and the reason in status.
  - Proof: a test switches one vault to `rust` and back to `python` on the same files, and another vault keeps its engine throughout.
- [ ] 5.5 Run the store load drill and `scripts/store_mode_rehearsal.py` on the Rust engine.
  - Proof: the drill clears its bars on the Rust engine, and the rehearsal's kill trials leave nothing to repair.
- [ ] 5.6 Switch the owner's own vault, then each Cloud cell one at a time. Each switch waits until the previous vault has served a release.
  - Proof: the owner's private evidence shows each vault's acknowledgement p95 before and after, and records a rehearsed rollback on each vault.

## 6. Python interim: bulk passes leave the request process (D5)

This group starts now and does not wait for the spikes.

- [ ] 6.1 Inventory every in-process bulk pass. Record what each pass reads and produces, where the product lives, and which locks a request can wait on.
  - Proof: the inventory lists each pass with its move: whole, build only, or stays in process with a reason.
- [ ] 6.2 Add a supervised low-priority child for background passes, on the `sensor_worker` pattern and `runtime_resources.lower_background_priority`. Give it a progress floor and a setting that returns each pass to the request process.
  - Proof: a test stops the child mid-pass, and the next child resumes the pass without a duplicate write.
- [ ] 6.3 Move the freshness reconcile into the child. Its writes reach the store as ordinary store requests.
  - Proof: the child imports an outside edit made while the service serves requests, and the request process runs no reconcile thread.
- [ ] 6.4 Move the store corpus warm-up's build into the child. The child publishes the product as rows, and the serving process reads them in bounded steps.
  - Proof: on the harness corpora, the activation lexical stage's p95 beside a corpus build in the child is at most 1.5 times its p95 alone. No single load of the product holds the GIL past one bounded step.
- [ ] 6.5 After the release is live, read the personal service's per-thread CPU while a background pass runs.
  - Proof: the owner's private evidence shows no corpus warm-up or reconcile thread in the request process.

## 7. Closure

- [ ] 7.1 Archive this change with `openspec archive` once the tasks that its spike verdicts keep are merged. Run the strict gate before and after.
  - Proof: the strict gate passes before and after the archive.
