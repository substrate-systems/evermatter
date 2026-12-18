## 0. Phase 0: trace and baseline

- [x] 0.1 Trace the filesystem reads on the owner's store-mode activation path, each with its file and line. Record which reads have a store equivalent (design, Context).
- [ ] 0.2 Build the live-shaped instrument of D14. Check that its thread CPU per activation is within twice the real clients' median. Prepare the synthetic turn set of D13 from the instrument's own titles and topics, plus hostile turns.
- [ ] 0.3 Measure the Python baseline on the instrument: thread and process CPU, p50 and p95 wall time, and resident memory by owner. Keep the figures in the owner's private evidence.

## 1. Phase 1: owner activation end to end

- [ ] 1.1 Record the owner's answer on the Phase 0 instrument (design, Open Question 1) before code. Add the per-request state of D16 to the request frame.
- [ ] 1.2 Turn the lazy lookups of `membership.evaluate_subject` and `page_admission.subject_scopes` into input data (D5).
- [ ] 1.3 Create the governance kernel crate and its PyO3 binding (D5): policy compilation, membership, the decision, scope-set levels and purpose narrowing. Catch panics at the boundary, use no `unsafe`, and fuzz policy compilation.
- [ ] 1.4 Add the kernel differential test of D13, comparing Python's kernel with the Rust kernel across policies, scope sets, audiences and purposes.
- [ ] 1.5 Write `native/read-core/protocol.json` and its drift test (D1). Create the child: the frame reader and writer, the handshake with the SQLite version and compile options, the ping, the two request classes and `release_store` (D1, D2, D7, D8).
- [ ] 1.6 Add read-only store access (D2): `mode=ro` and `query_only` pools, one transaction per request, the reader-gate slot held by the request thread, `sqlite3_interrupt` at the slot's deadline, and reopening on identity change. Port `derived_behind`, `rows_behind` and `require_current_parser`, and take `reserved_paths` as data.
- [ ] 1.7 Port the read parity surface of D4: `bm25.tokenize` with its stemmers, Okapi, the content-addressed lexical statistics of D3, and the Records functions `exomem_native_operand_v1` and `exomem_title_fold_v1` with the Unicode version check.
- [ ] 1.8 Port owner activation end to end: admission and release, the catalogue, task context, projection, skills, the vocabulary delta, lexical and carry, the vector lanes of D6, fusion and packet assembly. Python sends the encoder's vectors in the request frame.
- [ ] 1.9 Add the Python client: supervision, faults, restarts and the cold fallback (D8), the visible fallback reasons and `caches.read_core` in status (D9), and the backstop on every Rust-served packet (D5).
- [ ] 1.10 List the command-driving activation tests that can reach the engine. Run them on `python` and `rust`, and assert in each Rust run that the child served every read (D13).
- [ ] 1.11 Run the turn set on both engines over one store copy. Fingerprint every diff and group the fingerprints by kind. Fix each kind under D13's fix rule until no governance or release diff remains.
- [ ] 1.12 Run the store-access drills and the tokeniser test of D13 on Linux and Windows.
- [ ] 1.13 Run the gate of D14 against the best Python baseline available. A fresh evaluator re-derives `k` and the p95 ratio from the run files. When the gate misses, stop and report to the owner.

## 2. Phase 2: the whole read path (only after the gate passes)

- [ ] 2.1 Port search (`ask_memory`) and the remaining read tools, one stage group at a time, with the both-engine tests and the turn set for each.
- [ ] 2.2 Extend parity to restricted callers and authorisation sessions, proven as in 1.10 and 1.11. This is a Phase 2 gate.
- [ ] 2.3 Add `shadow` and per-operation entries to `read_engine` (D10). Add the bounded diff log with its rebuildable `reserved_paths` descriptor (D15).
- [ ] 2.4 Add the paired-change data file and its pure-Python test, and run the test as a merge check until the cut-over (D12).
- [ ] 2.5 Build the companion distribution `evermatter-native` on a per-platform `build-artifacts` matrix, and install it pinned in every image and in the managed install where a wheel matches (D12). Ship the PyO3 kernel module in the same wheel, and prove that one maturin wheel holds both (D5).
- [ ] 2.6 With the owner's explicit go, start shadow on the owner's managed service. Work each new diff kind under D13's fix rule.
- [ ] 2.7 Turn review findings into rules in `AGENTS.md`, lints and drift tests (D15).
- [ ] 2.8 With the owner's explicit go for each operation, switch it from `shadow` to `rust` when shadow timings and memory beat the baseline (D15). Check that status names the engine.
- [ ] 2.9 Route Python's governance functions to the Rust kernel when the companion is installed (D5).
- [ ] 2.10 With the owner's go for each operation, remove the backstop once D5's cut-over conditions hold.

## 3. Closure

- [ ] 3.1 Archive this change with `openspec archive` once groups 0–2 are done. If the gate of 1.13 misses, record the outcome here, keep `python` as the default, and archive after the owner decides. Run the strict gate before and after.
