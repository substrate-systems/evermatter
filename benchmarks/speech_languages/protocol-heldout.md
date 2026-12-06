# Held-out decision protocol: per-window speech languages

Frozen 2026-12-05, before any held-out case is built or decoded. A later change is a numbered amendment with its reason.

## 1. Decision

- **Gate G (GPU, faster-whisper):** ship or not: per-window detection with batched tail resume (arm P) replaces arm A0 as the default decode. "The simplest passing arm ships": A1 is judged by the same rule first; P ships only if A1 fails a check that P passes (the resume layer must pay, as an ablation).
- **Gate F (`language_mixed`):** ship the flag or not. Independent of gate G.
- **Gate O (ONNX, CPU):** change the ONNX default or not (section 9).

A failed gate keeps its change unmerged. The close-pair stop in section 6 is a third outcome: stop and ask the owner.

## 2. Arms (all: `large-v3`, float16, CUDA batched path, `batch_size` 16, policy `fw-policy-2` options, beam 5, VAD on, 30 s windows, faster-whisper 1.2.1, ctranslate2 4.8.0)

| Arm | Configuration |
|---|---|
| A0 | `run --arm A0`: `multilingual=False`, one language for the file |
| A1 | `run --arm A1`: `multilingual=True`, no resume |
| P | The product's own default decode at the commit under test (no `language`, no `multilingual` argument), with the policy revision it ships. Must carry tail threshold 2.0 s, at most 3 rounds, no silent-tail drop, end clamp, as A1R does |
| A1R | `run --arm A1R` (`drop_silent: false`, `min_s` 2.0, `max_rounds` 3). Chain check only: P's segments must equal A1R's on every case; a difference is reported and P is still the arm judged |
| OracleRouting | `run --arm OracleRouting`: reference for the sustained CER check |
| OracleIsolated | Reported only |

## 3. Cases and unit

`recipes-heldout.json`: 27 cases (sustained 5, rapid 5, minority 5, monolingual 4, quiet_second 4, noise 4, of which 2 noise-only and 2 noise-between). The close pair cs-sk appears in sustained, rapid, minority and monolingual. Keys: FLEURS `transcription` and each utterance's FLEURS language. The sampling unit is the case; windows are nested in cases.

## 4. Measures (all from `run.py score` summary JSON and the run JSONL)

Every paired difference is d = arm − baseline, per case. All gated measures are "higher is worse", so d > 0 is a loss. CER points: 1 point = 0.01.

- **CER, WER, wrong-language share:** as `score_case` defines. Wrong-language share covers speech regions only; text over a noise region never enters it and counts instead as CER insertions and `noise_chars`. A category value is the harness's mean over cases. Note: dropped speech lowers wrong-language share, so it is always read with CER.
- **Insertions:** `char_ops.ins` per case from the summary JSON.
- **Emitted characters (noise-only):** length of the case's normalised `hypothesis`.
- **Timestamp faults:** `timestamp_faults`, summed over all 27 cases.
- **Wall time:** sum of `wall_seconds` over all 27 cases, averaged over draws.
- **Window truth:** a window (a chunk or a resumed tail) has truth speech = truth-region time inside its VAD speech intervals in file time. Pure: one truth language. Truly mixed: at least two truth languages, each with ≥ 2.0 s (one tail threshold; below any FLEURS utterance's 6 s minimum, above edge-silence slivers).
- **False switch:** a pure window whose detected language differs from its truth language. Rate = false switches / pure windows, reported for monolingual cases and for all cases.
- **`language_mixed` precision:** flagged windows that are truly mixed / flagged windows, pooled over all cases, with the Wilson 95% interval. Recall is reported, not gated.

**Intervals.** For a category (n ≤ 5), the 95% Student-t interval over per-case differences: mean ± t(0.975, n−1) · s / √n (s = 0 gives the point). For pools of 20 or more cases, the harness bootstrap (seed 20261205, 10,000 resamples, 95% percentile). Absolute thresholds use the point value; no interval.

## 5. Decision rule for gate G (applied to A1, then to P)

| Category | Check (all must hold) | Largest accepted loss L |
|---|---|---|
| Sustained (5) | Mean wrong-language share ≤ 5%; CER vs OracleRouting: t-interval upper bound ≤ L | 1.0 point |
| Quiet second (4) | Same as sustained | 1.0 point |
| Monolingual (4) | Mean wrong-language share ≤ 1%; CER vs A0: t-interval upper bound ≤ L | 0.5 point |
| Minority (5) | CER and wrong-language share vs A0: each t-interval upper bound ≤ L | 1.0 point each |
| Rapid (5) | Same as minority | 1.0 point each |
| Noise-only (2) | Emitted characters = 0 on each case | 0 |
| Noise-between (2) | Per case, insertions ≤ A0's + L | 1% of the case's reference characters |
| All cases | Timestamp faults ≤ A0's | 0 |
| Throughput | Wall time ≤ 1.25 × A0 | 1.25× |
| Spec | The spec states the two-languages-in-one-window limit (it does: "A window that holds two languages") | — |

WER, switch error, OracleIsolated and the false-switch rate are reported, not gated (the monolingual share check already fails on one false-switched window).

## 6. Close pair

If P's wrong-language share on `heldout-sustained-cs-sk` exceeds 5%, gate G records "close pair not separated" and the work stops for the owner's choice on a language-identification model (design, Risks). This holds even if the sustained mean passes.

## 7. Gate F

The flag ships when at least 10 windows are flagged and the Wilson 95% lower bound of precision is ≥ 0.60. Fewer than 10 flags means "undetermined", and the flag does not ship. Every flag on a monolingual case is reported by id. Wilson treats windows as independent; windows share a case, so the bound is optimistic, which is stated in the record.

## 8. Draws, order, admission

1. Admit each heavy job with `harness resources admit`; run one GPU job at a time; confirm in `nvidia-smi` that no other compute process uses the card.
2. Build the held-out set twice; both manifests must match. Record the manifest sha256 and `repo_head`.
3. Decode, in order: A0, P, A1, A1R, OracleRouting, OracleIsolated, A0-r2, P-r2, A1-r2.
4. If a second draw differs from the first on any case, run a third draw of that arm. Each check then must pass on every draw (pass^k), and wall time averages the draws.
5. Score with `--pair P:A0 A1:A0 P:OracleRouting A1:OracleRouting P:A1R`; compute t-intervals, insertions, emitted characters, windows and flags from the files.
6. Write the eval-runs record before quoting any number.

No judge: deterministic metrics against FLEURS keys.

## 9. Gate O (ONNX)

Arms: O0 (today's ONNX default) and O1 (per-window detection with the single-timestamp continuation), on the same CPU, fixed thread count, one job at a time. Checks: the section 5 table with O0 in place of A0; sustained and quiet-second CER compare with O0 (no ONNX routing oracle exists), L = 0 for the upper bound; CPU seconds (user + system) per hour of audio, O1 ≤ 1.10 × O0; gate F applies to O1 only if its decoder accepts slices. See amendment 6 for the case set.

## 10. Failed or partial run

A run is partial, and decides nothing, when any of these holds: a case missing or failed in any gated arm; `capture_check_failed` non-empty; a decoding path other than `batched` on a GPU arm; a manifest mismatch; another process on the GPU during a timed arm. An infrastructure fault (crash, out-of-memory) allows one `--resume` of that arm, recorded. No held-out result tunes anything; a candidate repaired after this run needs a fresh held-out set.

## 11. Amendments

1–4. Accepted as recorded in the brief (OracleRouting reference; minority as non-inferiority; noise split; timestamp faults ≤ A0).
5. Per-category intervals use Student-t, not the harness bootstrap. Reason: with n = 4–5 the percentile bootstrap interval is about half the t-interval's width and under-covers, which makes non-inferiority too easy to pass.
6. Gate O decides on the held-out set; the development set is for ONNX iteration. Reason: the root measurement rule requires one blind held-out run to decide a switch, and the ONNX continuation was designed from development-set evidence.
7. Quiet second takes the sustained rule. Reason: the original table omits the category; it is a sustained switch at a lower level.
8. The close-pair stop (section 6) is added from the design's Risks section.
9. A1 is judged by the full rule before P. Reason: "the simplest passing arm ships" and the root ablation rule.
10. Two draws of A0, P and A1, with a third on disagreement. Reason: the README states a temperature fallback is not deterministic.
11. P carries the switch rule (design decision 11: a window keeps the previous window's language unless its top-1 probability reaches the policy's `switch_probability`), and its chain-check stand-in becomes A1RH (A1R plus that rule at the policy value) in place of A1R. Reason: the rule was added after the long one-language development recordings showed false switches, before any held-out case was built. The switch probability is read from the policy at the commit under test and is fixed before the run. A1 is still judged first; a held-back window's `language_uncertain` flag is reported, not gated. Added 2026-12-05.
12. The switch rule holds back a weak change of language only when the next main window of its batch returns to the previous language, and it applies on the batched path only (design decision 11, revised). The run changes as follows:
    - Judging order: A1, then A1R, then P. The switch rule is a layer of its own: P ships only if A1R fails a check that P passes. A1R takes two draws, as A0, P and A1 do under amendment 10.
    - Product arms for the simpler configurations: P-A1R is the product decode with the policy's `switch_probability` set to 0, and P-A1 the same with `tail_rounds` also 0. Each is decoded once, and its segments must equal those of A1R or A1 on every case. A1R or A1 ships only as that product arm, and only when its chain check passes.
    - P's chain-check stand-in becomes A1RHS: A1RH, where a weak change is held back only when the next main window of the same batch returns to the previous language. P's segments must equal A1RHS's on every case.
    - Cases: a new category, switch into a low-confidence language (2): `heldout-sustained-en-mr-x2` and `heldout-sustained-de-ta-x2` each switch twice into a language that no development case uses. A new category, long monolingual (3): `heldout-monolong-ne`, `heldout-monolong-ur` and `heldout-monolong-bn` each hold about ten minutes of one language. The set holds 32 cases, and each count of 27 cases in sections 3 and 4 reads 32.
    - Long monolingual check, per case: CER and wrong-language share each at most A0's + L, with L = 1 point. A case where A0's own wrong-language share exceeds 50% is reported, not gated: the model does not recognise its language. It catches windows of a one-language recording that flip to another language.
    - Switch into a low-confidence language, per case, for an arm with the switch rule: CER and wrong-language share each at most A1R's + L, with L = 1 point. An arm without the rule is not judged here. It catches a rule that holds back a real change into a language that the model detects with low confidence.
    - Decode order: A0, P, P-A1R, P-A1, A1, A1R, A1RHS, OracleRouting, OracleIsolated, A0-r2, P-r2, A1-r2, A1R-r2. Pairs: `P:A0 A1:A0 A1R:A0 P:OracleRouting A1:OracleRouting A1R:OracleRouting P:A1R P:A1RHS P-A1R:A1R P-A1:A1`.
    - The ONNX arm O1 applies no switch rule, as section 9 defines it. The ONNX policy declares none.
    - Reported per arm, not gated: windows held back, windows a confirmation took, and `language_uncertain` flags.

    Reason: two critic rechecks found that a rule on confidence alone holds back true changes into languages that the model detects with low confidence, that no gate decided whether the rule pays, and that the first draft of this amendment set checks that every arm would fail on the development counterparts. The checks above were scored on those counterparts before this amendment was frozen. Added 2026-12-05, before any held-out case is built.
13. Gate O and the `language_uncertain` flag. The run changes as follows:
    - Gate O applies the long monolingual check of amendment 12 per case, with O0 in place of A0 and the same exclusion when O0's own wrong-language share exceeds 50%. O1 applies no switch rule, so this check is the only one that sees its false switches.
    - `language_uncertain` precision is reported per cause, held back by the rule and below the language threshold, with the Wilson 95% interval. A flagged window counts as correct when its decoded language differs from its truth language or it is truly mixed (section 4). It is reported, not gated: the flag changes no text, and the guidance asks the compiling agent to carry the doubt, not to drop the passage. A held-back window is the only signal for a true one-window change that the rule held back.

    Reason: the third critic recheck found that gate O could pass an ONNX arm that flips one-language recordings, and that no number showed how often the flag marks correct text. Added 2026-12-05, before any held-out case is built.
14. faster-whisper decodes in batches on CPU too, at the policy's `cpu_batch_size` (design decision 11, revised). The run adds a CPU check:
    - Arms on CPU, the product's CPU compute type, fixed thread count, one job at a time: S0-cpu, today's CPU default (arm A0 with `--force-sequential`), and P-cpu, the product's default decode at the commit under test.
    - Cases: the long monolingual (3) and switch into a low-confidence language (2) categories of amendment 12.
    - Long monolingual, per case: P-cpu's CER and wrong-language share each at most S0-cpu's + L, with L = 1 point, and the same exclusion as amendment 12.
    - Switch into a low-confidence language, per case: P-cpu's wrong-language share at most S0-cpu's.
    - Reported, not gated: wall time and peak resident memory per hour of audio for each arm. (Replaced by amendment 15: task 1.1c freezes `cpu_batch_size` from development cases before this run.)

    Reason: the third critic recheck found that the sequential CPU path without a rule made one-language recordings worse than today's CPU default, and that no held-out check covered the CPU path. Added 2026-12-05, before any held-out case is built.
15. The switch rule at a batch boundary, and the CPU check revised (design decision 11, revised). The run changes as follows:
    - A batch's last main window keeps its own top-1 language: a weak change is held back only when the next main window of its batch returns to the previous language, as amendment 12 states. The A1RHS arm and the product apply this. Reason: holding a window with no next window decodes a real change in the old language, and at small CPU batch sizes that happens often.
    - `cpu_batch_size` is frozen from development cases before this run (task 1.1c). No held-out result changes it.
    - P-cpu runs with `--device cpu`. Its run check requires device `cpu` and decoding `batched` on every case; otherwise the arm is partial (section 10).
    - Amendment 14's switch check changes: per case, P-cpu's CER and wrong-language share each at most P's (the GPU decode) + L, with L = 2 points. L allows for the numeric difference between int8 CPU and float16 GPU decodes. CER is read beside the wrong-language share because dropped speech also lowers that share (§4). S0-cpu is not the bar there: it reads one language per file, so a translation would pass against it.
    - The CPU arms also decode the noise-between cases (2). Per case, P-cpu's insertions at most S0-cpu's + L, as section 5 states for noise.

    Reason: the fourth critic recheck found that a held-back last window translates a real change once per batch, that the comparison with S0-cpu could not see it, and that the held-out run would have tuned the shipped batch size. Added 2026-12-05, before any held-out case is built.
16. Which product code each arm runs on. The run changes as follows:
    - Product arms run on the commit under test: P, P-A1R, P-A1, P-cpu and O1.
    - Every other arm runs on the product code of the base commit, the merge base of the commit under test with `main`: the stand-ins A1, A1R, A1RH and A1RHS, the Oracle arms, and today's defaults A0, S0-cpu and O0.
    - P-A1R and P-A1 are P with the policy that the product loads changed for the run: `switch_probability` 0, and for P-A1 `tail_rounds` 0 as well. The harness has no ONNX arm and no such policy override yet; the harness work adds O0, O1 and the override under these classes. Until it does, A1R and A1 cannot ship, as amendment 12 states.
    - The README's "Stand-in arms" section gives the copy that pairs this harness with the base code. Each run header's `code` records the harness commit and the product commit. The harness runs a non-product arm only from that copy and a product arm only outside it, and stops a stand-in run when the product already wraps the batched pipeline.
    - Every base-code run of the decision run names the same base commit, and every product run names the commit under test. A run that names another commit, or whose `code` shows uncommitted changes under `src/` (`src_dirty` not false), makes its arm partial (section 10).

    Reason: the commit under test decodes per window itself, so a stand-in run on it adds the harness's resume and rule on top of the product's. Every development stand-in run used the base code, but no run header recorded which. Added 2026-12-05, before any held-out case is built.
17. Where each arm runs. The run changes as follows:
    - The GPU arms run on a local GPU, one at a time, as section 8 states, each admitted first and run at the lowest CPU and I/O priority.
    - The CPU arms (S0-cpu, P-cpu, O0 and O1) and task 1.1c run on a GitHub-hosted runner, in the speech-languages `workflow_dispatch` job of `.github/workflows/heavy-media.yml`, at a fixed thread count.
    - Every CPU arm of one case runs in the same job, so each per-case comparison reads one machine. A dispatch may hold a subset of the cases, and the run joins the run files of its dispatches. A case whose CPU arms ran in different jobs makes the CPU arms partial (section 10).
    - Each CPU run header records the runner's CPU model, its logical CPU count and the thread count. A ratio of CPU seconds (section 9, amendment 14) is computed per case first, then summarised over the cases.
    - The job builds the held-out set with the harness's own build step. Its manifest sha256 must equal the manifest of the GPU arms (section 8, step 2); otherwise the CPU arms are partial.
    - The job uploads its run files as a workflow artifact with a short retention. This run spends the held-out set (section 10), so a later reader of the artifact cannot tune a decided candidate on it.
    - A CPU result holds for the runner's CPU. The eval-runs record names that CPU and states that other CPUs can differ.

    Reason: a hosted runner gives the CPU arms a machine that no other job uses during the run, and no hosted runner has a GPU. Added 2026-12-06, before any held-out case is built.
18. The ONNX switches ship off. The run changes as follows:
    - The commit under test sets `decoding.per_window` and `decoding.continue_single_timestamp` to false in its ONNX speech policy, so its default ONNX decode equals the base commit's.
    - O1 decodes the commit under test with both switches set to true for the run, through the policy that the product loads, as P-A1R sets `switch_probability`. Its run header records the override. O0 stays the base commit's default.
    - Gate O no longer holds the merge of this change. It decides a later change that sets both switches to true. That change cites this run's eval-runs record and needs no new held-out set when O1 passes here on every CPU architecture that Cloud runs: this run's O0 and O1 on the amd64 hosted runner, and the same two arms on an arm64 runner, with the same thread count and the same held-out manifest.
    - Section 10 applies to O1 as before.

    Reason: the ONNX engine decodes with int8 arithmetic whose results differ between CPU architectures, and no held-out measurement has yet shown that the per-window ONNX decode holds on each architecture that Cloud runs. Gate O is that measurement. Added 2026-12-06, before any held-out case is built.
