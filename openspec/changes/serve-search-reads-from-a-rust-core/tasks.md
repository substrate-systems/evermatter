## 0. Trace

- [x] 0.1 Trace the filesystem reads on the owner's store-mode activation path, each with its file and line. Record which reads have a store equivalent (design, Context).

## 1. The instrument

- [ ] 1.1 Build the gate harness of D10 step 1: the managed service on a store copy with its real background threads, a writer process and a second client. Define each load level by its workload, chosen from the live curve.
- [ ] 1.2 Compute `c` and the scaled budget on each run, and accept an instrument with `c` between 0.5 and 2.
- [ ] 1.3 Prepare the synthetic turn set of D11 from the store copy's own titles and topics, plus hostile turns.
- [ ] 1.4 Measure Python on the instrument at every level: request-thread CPU, process CPU, p50 and p95, served share per lane and resident memory. Keep the figures in the owner's private evidence.

## 2. The Python half and the stop rule

- [ ] 2.1 Write `native/read-core/protocol.json` and its drift test. Add the Python half of D1: framing, staging, the reader thread, the harness override and lazy start after an exit.
- [ ] 2.2 Add the pins of D2: `pinned_read` and reader-gate slots held by the waiting thread, the loader thread for loads, the interrupt point of D9, and kill-then-exit on a missing reply.
- [ ] 2.3 Add state by digest (D12): one sha256 per held identity, `state_missing` and `put_state`, and the input identities of D11 with the plane recheck and its one retry.
- [ ] 2.4 Add the backstop and intent applier of D5 and D13: render the seven held blocks from the binary's selected units and pin them, run the release check inside the sent tombstone pin, and apply filtered intents. Discard every reply after a fallback.
- [ ] 2.5 Build the replay child, which returns recorded packets and intents. Measure `R` quiet and at the live write rate, as p50 and p95, with the span that holds its tail. Apply the stop rule of D10, and report to the owner when it fires.

## 3. The port

- [ ] 3.1 Create the read binary: the frame reader and writer, staging, the state cache, the handshake with the tokeniser probe, the request pool and the loader thread (D1, D2, D12).
- [ ] 3.2 Add read-only store access (D2): `mode=ro` and `query_only` pools, one transaction per file per request, reopening on identity change, and `sqlite3_interrupt` at the interrupt point. Port `derived_behind`, `rows_behind` and `require_current_parser`, and take `reserved_paths` as data.
- [ ] 3.3 Port the read parity surface of D4: `bm25.tokenize` with its stemmers, Okapi, the lexical statistics of D3, and the Records functions with the Unicode version check.
- [ ] 3.4 Turn the lazy lookups of `membership.evaluate_subject` and `page_admission.subject_scopes` into input data. Port the read-side governance decisions of D5. Catch panics at the frame boundary, use no `unsafe`, and fuzz policy compilation.
- [ ] 3.5 Port owner activation end to end: admission and release, the catalogue, task context, projection, skills, the vocabulary delta, lexical and carry, the vector lanes of D6, fusion and packet assembly. Return every write and request-state entry of D13 as an intent.
- [ ] 3.6 Add the CI of D8: crate builds, `cargo test`, `cargo clippy` and the both-engine tests, only for pull requests that change `native/`.

## 4. Parity

- [ ] 4.1 Add the write-census test of D13 across multi-turn sessions, on the served, abstention and not-served paths.
- [ ] 4.2 Run the command-driving activation tests on `python` and on `rust` under the harness override, as D11 says.
- [ ] 4.3 Run the turn set on both engines over identical store copies, with background threads quiesced. Fingerprint every packet and write diff and group them by kind. Fix each kind under D11's fix rule until no governance or release diff remains.
- [ ] 4.4 Run the store-access drills of D11 on Linux.

## 5. Gate

- [ ] 5.1 Rebuild the binary and rerun parity. Then run the gate of D10 on the instrument: the quiet arm, and the loaded arms against decontended Python once it has shipped.
- [ ] 5.2 Have a fresh evaluator re-derive every figure from the run files. When the gate misses, stop and report to the owner.

## 6. Closure

- [ ] 6.1 When the gate passes, write the follow-up change from the design's "Follow-up change" list, with the gate's evidence.
- [ ] 6.2 Archive this change with `openspec archive`. If the programme stops, record the outcome here and archive after the owner decides. Run the strict gate before and after.
