# Held-out decision protocol, second run: per-window language detection

Drafted 2026-12-07, before any case of this run is built. It is frozen when it is committed; a later change is a numbered amendment with its reason (section 9).

## 1. Why a second run

The first held-out run (`protocol-heldout.md`) did not pass, so its change stayed unmerged. Its set is spent and now counts as development. This run addresses three kinds of weakness:

- Most category checks are non-inferiority bounds on four or five cases. Per-case differences are mostly zero with a few large wins or losses, so the Student-t bound stayed wide even where the mean favoured the candidate.
- The candidate had faults that the development set had not exposed:
  - A batch's last window confirmed a one-window misdetection, because it had no next window to compare with.
  - The hold-back rule held a real change into a low-confidence language, and the held decode repeated itself.
  - The ONNX engine began a window inside a long stretch of noise.
- One check measured the wrong thing. The noise-between check compares insertions with the baseline's, and a baseline that drops a stretch of speech has nothing to insert into.

The candidate for this run fixes the three causes (section 3). This protocol keeps the first run's measures, margins and rules except where section 2 says otherwise.

## 2. What changes from `protocol-heldout.md`

Unless listed here, sections 2 to 10 and amendments 1 to 18 of `protocol-heldout.md` apply as written, with "this run's set" in place of `recipes-heldout.json`.

1. **A fresh, larger set: `recipes-heldout-2.json`.** Counts per category:

   | Category | Cases |
   |---|---|
   | Sustained | 12 |
   | Quiet second | 10 |
   | Monolingual | 20 |
   | Minority | 40 |
   | Rapid | 40 |
   | Noise-only | 2 |
   | Noise-between | 2 |
   | Long monolingual (amendment 12) | 3 |
   | Switch into a low-confidence language (amendment 12) | 2 |

   The counts give each category's bound about 80% power, if the candidate's true difference equals its mean on the development cases. The per-case spread on development sets that estimate. If the candidate is only as good as the baseline, these checks fail by design. The margins do not move.
2. **Utterances.** Utterances come from the FLEURS `test` split. The recipe file lists every sentence id that `recipes-dev.json` or `recipes-heldout.json` uses under `exclude`, and the build refuses a case that uses an excluded id. Each category spreads over at least six languages, so that no language's supply runs short. The long-monolingual and low-confidence categories use languages that neither earlier set used in that category. The seed is 20261207.
3. **Speaker overlap is unknown.** FLEURS lists no speaker per utterance, so a reader of a spent case can appear in this set. The record states this limit.
4. **GPU arms:** A0, A1, A1R, P and OracleRouting, then A0-r2, A1-r2, A1R-r2 and P-r2. The arms are interleaved: one draw of every arm runs before any second draw. The chain arms P-A1R and P-A1 and the OracleIsolated arm are dropped: they cost decode time, and no gate reads them except the chain checks. Those checks carry over to the development set (section 4). The A1RHS chain check is dropped: the candidate's switch rule now looks past a batch and decodes a repeating held window again, which the A1RHS stand-in does not do, so P is judged as the product itself.
5. **Wall time:** the throughput check reads the mean over the two draws of P's wall time against the mean of A0's. Reason: two draws of one arm can decode at different speeds with identical text, because the machine's load varies; a mean over the draws reads the decode, not the machine.
6. **Noise-between:** per case, the characters written over noise and over the silence between utterances (`noise_chars` and gap characters) are at most the baseline's + L, with the same L. Reason: insertions over the whole case compare against a baseline that may have dropped speech.
7. **Gate O does not run.** Amendment 18 already lets the ONNX switches ship off and moves gate O to the later change that switches them on. That change brings its own held-out set. The ONNX window-start fix of this candidate ships behind those switches.
8. **CPU arms (amendments 14, 15 and 17):** S0-cpu and P-cpu on GitHub-hosted runners, on this run's long-monolingual, low-confidence and noise-between cases, as before.

## 3. The candidate

The commit under test holds these changes on top of the first run's candidate. Each is checked on the development cases that exposed it before this protocol freezes (section 4):

- **The switch rule looks past a batch.** Before the switch rule decides a batch's last main window, or a tail whose parent is that window, the decode detects the language of the next batch's first window and uses it as the next window. Only the recording's last window has no next window and keeps its own language, as amendment 15 requires.
- **A held-back window that repeats itself decodes again.** When the switch rule held a window and the held decode repeats its segments, the window decodes again in its own top language. The repeat rule is policy data.
- **The ONNX engine starts a window at the next speech,** not inside noise. It ships off (section 2, item 7).

## 4. Before the freeze

1. The development set, which now includes the spent held-out cases, decodes the product arms at the commit under test: P on every development case dir, and the chain arms P-A1R and P-A1 on the spent cases and the levelled development cases. The base arms (A0, A1, A1R, OracleRouting, S0-cpu) reuse their earlier base-code runs of the same case dirs, because the candidate's fixes do not change them. The GPU arms run on a local GPU, and the CPU arms on hosted runners.
2. The record scores it against this protocol, with the chain checks.
3. The three fixed cases must pass their per-case checks.
4. If a fix makes another development case worse, the owner amends the candidate, not this protocol.
5. The harness builds `recipes-heldout-2.json` twice; the manifests must match. The build must also show that no case uses an excluded sentence id.
6. A blind critic reads this protocol and the development record before the freeze.

## 5. Order

1. Build the set twice and compare manifests.
2. Decode the GPU arms on the laptop, one job at a time. Each job runs as its own service, so restarting the terminal does not stop it, and each is admitted first.
3. Dispatch the CPU arms on hosted runners one at a time.
4. Run `run.py decide` over every run file.
5. Write the eval-runs record before quoting a number.

## 6. Failed or partial run

Section 10 of `protocol-heldout.md` applies. In addition, an arm that no gate reads and that leaves the batched path is reported as partial and does not make the run partial. This run has no such arm.

## 7. Decision

As section 1 of `protocol-heldout.md`, without gate O. A failed gate keeps its change unmerged. A candidate repaired after this run needs a further fresh set. FLEURS `test` then has fewer unused utterances, and that record states how many remain.

## 8. Retention

Run artifacts on hosted runners keep a short retention, as amendment 17 states. The record keeps the run files' sha256.

## 9. Amendments

None.
