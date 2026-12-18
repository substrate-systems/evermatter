## 1. Seam and gain bound (stop here if the bound misses)

- [ ] 1.1 Add the per-vault `read_engine` setting (D10). Memoise it by the config file's signature, add the `EVERMATTER_READ_ENGINE` override, and honour `rust` only in the managed serving process.
- [ ] 1.2 Add the engine seam to every reader in the census (D4, D6): find, activation, `domain_profile_selection`, `topic_brief`, `passage_evidence`, `corpus_aware`, warm-up, the derived-drain advisory, and the CLIP-orphan and audit sweeps.
- [ ] 1.3 Add the `oracle` engine, which answers the index stages from a recorded warm `python` run (D13).
- [ ] 1.4 Build the contention drill of D13 on manual dispatch, with paired engines on one runner.
- [ ] 1.5 Run `python` against `oracle`. Record the gain bound in the owner's private evidence. When the oracle's contended activation p95 is not at most 0.7 times `python`'s, stop and report to the owner.

## 2. The core (Rust)

- [ ] 2.1 Write `native/read-core/protocol.json` (D1), with byte blocks and staged changes. Add the drift test that loads it from both bindings.
- [ ] 2.2 Create the crate `native/read-core/`: the frame reader and writer, the handshake, the ping on the frame-reader thread, and the two request classes with the progress floor (D1, D7, D8).
- [ ] 2.3 Build the lexical index of D3: the term store keyed by path and identity, the statistics entries, `need_rows` and `need_texts`. Add candidate selection, frequencies, Okapi parity with `rank_bm25` 0.2.2 and carry statistics (D4).
- [ ] 2.4 Build the vector, unit and CLIP indexes of D6: token-checked staged patches, side builds with an atomic swap, masks, every operation listed in D6, and the exact-token rule for units.
- [ ] 2.5 Add cargo tests for each operation, and `rust-read-core.yml` with `cargo test` and `cargo clippy`.

## 3. The serving process (Python)

- [ ] 3.1 Add the client: supervision, the writer lock, the reader thread, futures with stage deadlines, faults, restarts and the cold fallback (D1, D8).
- [ ] 3.2 Route the vector, unit and CLIP feed paths of D2 to the core for `rust` vaults. Make the whole-index load seams refuse for them.
- [ ] 3.3 Route the `rust` engine through the seam of 1.2: the lexical keys and miss replies, with the status column added to `_read_catalogue_rows` (D3, D5), the vector filters and operations (D6), and the second decision with its rejection count.
- [ ] 3.4 Add the visible degradation of D9, `not_checked` for sweeps that cannot read, and the find trace's engine name.
- [ ] 3.5 Add `caches.read_core` to status (D9).

## 4. Proof

- [ ] 4.1 Extend `tests/test_admitted_ranking_equivalence.py` into the differential test of D13: exact lexical parity, vector parity within D6's tolerance, and zero second-decision rejections.
- [ ] 4.2 Add the unicode61 tokeniser test (D4).
- [ ] 4.3 Run the governance canary and the read-surface equality checks a second time with `EVERMATTER_READ_ENGINE=rust` in a managed runtime, and assert from the client's per-operation counts that the core served every command read that touches an index (D5).
- [ ] 4.4 Build the core once per CI run on pull requests that touch the shared read paths, and on `main`. Pass the binary to the jobs that run 4.1 and 4.3 (D12).

## 5. Drill, packaging and switch

- [ ] 5.1 Run the contention drill on CI's core binary to the bar of D13. Keep its figures in the owner's private evidence.
- [ ] 5.2 Only when the drill meets the bar, build the companion distribution `evermatter-native` with maturin `bindings = "bin"` on a per-platform `build-artifacts` matrix. Cover recovery, attestation, qualification and licence notices.
- [ ] 5.3 Install `evermatter-native==<release>` in every image through `--find-links`, and in the managed install only where a wheel matches (D12).
- [ ] 5.4 The owner registers the PyPI trusted publisher for `evermatter-native` before the first release that publishes it.
- [ ] 5.5 After the release, switch the owner's vault to `rust` on the personal service. Compare its activation spans before and after on the same instrument, and check that status names the engine.

## 6. Closure

- [ ] 6.1 Archive this change with `openspec archive` once groups 1–5 are done. If the bound of 1.5 or the bar of 5.1 misses, record the outcome here, keep `python` as the default, and archive after the owner decides whether to iterate or remove the code. Run the strict gate before and after.
