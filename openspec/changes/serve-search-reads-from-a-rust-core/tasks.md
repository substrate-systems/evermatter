## 0. Phase 0: trace and baseline

- [x] 0.1 Trace the filesystem reads on the owner's store-mode activation path, each with its file and line. Record which reads have a store equivalent (design, Context).
- [ ] 0.2 Record the owner's answer on the instrument (design, Open Question 1). Build the live-shaped instrument of D14, and check that its thread CPU per activation is within twice the real clients' median.
- [ ] 0.3 Prepare the synthetic turn set of D13 from the instrument's own titles and topics, plus hostile turns.
- [ ] 0.4 Measure the Python baseline on the instrument, with the caching change shipped: request-thread CPU, process CPU, p50 and p95 wall time, served share per lane, and resident memory by owner. Keep the figures in the owner's private evidence.

## 1. Phase 1: build

- [ ] 1.1 Write `native/read-core/protocol.json` and its drift test (D1). Create the child: the frame reader and writer, staging, the handshake with the tokeniser probe over the assigned Unicode ranges, the ping, the two queues, `release_store`, and the `load_begin`, `load_end` and `load_interrupt` frames with the parent-held load pin (D1, D2, D7, D8).
- [ ] 1.2 Add read-only store access (D2): `mode=ro` and `query_only` pools, one transaction per file per request, and reopening on identity change. Hold `pinned_read` for snapshot reads and a reader-gate slot for Records reads. Bound request reads by the request budget, and loads and catch-ups by `read_core.load_budget_seconds`, with `sqlite3_interrupt`. Port `derived_behind`, `rows_behind` and `require_current_parser`, and take `reserved_paths` as data.
- [ ] 1.3 Add the state of D16 to the request frame, with the input identities of D13, the tombstone marker revision and the policy fingerprint included. Fall back with `frame_state_over_cap` above `read_core.frame_state_max_bytes`.
- [ ] 1.4 Port the read parity surface of D4: `bm25.tokenize` with its stemmers, Okapi, the lexical statistics of D3 under the per-child `read_core.term_store_max_bytes`, and the Records functions `exomem_native_operand_v1` and `exomem_title_fold_v1` with the Unicode version check.
- [ ] 1.5 Turn the lazy lookups of `membership.evaluate_subject` and `page_admission.subject_scopes` into input data. Port the read-side governance decisions of D5 over the stored scope rows. Catch panics at the frame boundary, use no `unsafe`, and fuzz policy compilation.
- [ ] 1.6 Port owner activation end to end: admission and release, the catalogue, task context, projection, skills, the vocabulary delta, lexical and carry, the vector lanes of D6 with full loads, the bounded catch-up and its retry backoff, fusion and packet assembly.
- [ ] 1.7 Return every write and request-state entry of D17 as an intent. In Python, install the skills pin, run the backstop inside the sent tombstone pin after rechecking the plane identities, then apply the remaining intents filtered by what the backstop removed. Send the guard-reserve inputs in the frame, and port `_guard_reserve` to set the child's interrupt point. Serve a deadline's interrupt reply as a budget-limited packet within `read_core.reply_grace_ms`, or as `revision_skew` on a plane mismatch. Without a reply, serve on Python. Kill the child at the `no_reply` bound and release the request's pin, slot and kept outcomes. Park a late reply until the request's `finally` has run, then apply its refusals, deduplicated by `(request id, path, outcome)` and dropped for released paths (D5, D9, D13, D17).
- [ ] 1.8 Add the Python client: `read_core.child_path` under the override only, the `read_core.child_sha256` check, `not_installed` and `child_unverified` (D12), supervision, faults, restarts and the cold fallback (D8), the visible fallback reasons and `caches.read_core` in status (D9), and the input-generation check with its one retry (D13).
- [ ] 1.9 Add the CI of D12: crate builds only for changes under `native/`, and a nightly workflow that this programme owns. Both run `cargo test`, `cargo clippy` and the both-engine tests.

## 2. Phase 1: parity

- [ ] 2.1 Add the write-census test of D17. It records every write and the request-scoped state that a later step reads, such as `principal.invocation_served()`, across multi-turn sessions, on the served, deadline, abstention, fault and late-reply paths.
- [ ] 2.2 List the command-driving activation tests that can reach the engine. Run them on `python` and `rust`. Assert in each Rust run that the child served every activation, and compare packets, receipts and due-state claims. Assert the deadline tests as D13 step 5 says.
- [ ] 2.3 Run the turn set on both engines over one store copy, in multi-turn sessions. Fingerprint every packet and write diff and group the fingerprints by kind. Fix each kind under D13's fix rule until no governance or release diff remains.
- [ ] 2.4 Run the store-access drills of D13 on Linux and Windows, including WAL growth and catch-up under ingestion, a lexical publisher in another process, and a child killed mid-request.

## 3. Phase 1: gate

- [ ] 3.1 Run the gate of D14 on the instrument, warm and under representative background load, against the baseline of 0.4. Report `k` on request CPU, process CPU per activation, the child's load CPU, p50 and p95, the served share per lane with skew requests excluded, the skew rate and resident memory.
- [ ] 3.2 Have a fresh evaluator re-derive every figure from the run files. When the gate misses, stop and report to the owner.

## 4. Closure

- [ ] 4.1 When the gate passes, write the follow-up change from the design's "Follow-up change" list, with the gate's evidence.
- [ ] 4.2 Archive this change with `openspec archive`. If the gate misses, record the outcome here, keep `python` as the default, and archive after the owner decides. Run the strict gate before and after.
