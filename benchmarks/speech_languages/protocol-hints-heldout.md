# Held-out decision protocol: speech vocabulary hints

Drafted 2026-12-07 from the development results, before any held-out case is built or decoded. It is frozen when it is committed. A later change is a numbered amendment with its reason (section 14).

## 1. Decision

The run decides, per layer, whether faster-whisper applies that layer's terms by default. A layer is a source of hint terms with its own normal case:

- **Gate R (the recording's own terms):** names that a person or agent gives for one recording, usually spoken in it. R passes or `faster_whisper.hints.max_tokens` becomes 0.
- **Gate V (vocabularies):** terms from declared vocabularies. A vocabulary applies to every recording in its scope, so most of its names are not spoken in any one recording.
- **Gate C (channel prior):** Entity titles that the name catalogue infers from a channel's earlier notes (design decision 8). Nobody asked for these names, so C has the strictest bar.
- **Gate G (GPU confirmation):** the product's GPU configuration repeats the R, V and C rules (section 8).

Order: R first. V and C are judged only when R passes, because a budget of 0 turns every layer off. V and C are judged independently of each other. A configuration with fewer layers is the cheaper one, so each layer ships only on its own pass.

A failed or undetermined gate turns that layer off and leaves the others as decided. R failing sets the engine budget to 0. V or C failing turns off that layer only, through the per-layer switch of section 12. Each layer ships only when the CPU run (sections 5 to 7) and the GPU run (section 8) both pass it.

The ONNX engine has no gate in this run. It ships with hints off (`decoding.hints.max_tokens: 0`), because the pinned upstream int8 decoder's cache branch drops speech under a prompt (section 9).

## 2. Arms

All faster-whisper arms run the product's own decode at the commit under test through `hints.py run --engine faster-whisper`. They use the product's CPU configuration: `large-v3`, the product's CPU compute type, the batched path at the policy's `cpu_batch_size`, and 4 threads. They use the policy revisions that the commit under test ships, with `faster_whisper.hints.max_tokens` 220. No arm runs from a stand-in copy.

| Arm | Prompt | Cases |
|---|---|---|
| `none` | No terms | All |
| `true` | The case's true terms as the recording's own hints | Term, language |
| `true+distractors` | The true terms, then distractors up to the budget | Term, language |
| `distractors` | Distractors only, up to the budget | Term, language, noise |
| `catalogue-c{1,5,20}-v{100,1000,5000}` | The product's channel prior for a channel of 1, 5 or 20 calls and a synthetic vault of up to 100, 1,000 or 5,000 Entity pages | Later term excerpts |
| `catalogue-lang` | A channel prior in the terms' language | Language |
| `oracle` | The `true` decode on the later excerpts: the ceiling of the prior's gain. Reported only | Later term excerpts |

Arms whose prompts pack to the same text share one decode, as `hints.py` already does.

## 3. Cases and unit

- **Term cases:** every turn that `hints-heldout.json` lists, cut by the rules of its `selection` block, as `hints.py build` cuts development turns. Each call's first half of turns is `earlier` and its second half is `later`, by the same rule as development. The build records the case count. The set holds about one hour of audio by the plan's `target_seconds`.
- **Keys:** the Earnings-21 tagged name tokens of each turn, with the labels in `hints-labels.json`. No model aligns, cuts or keys a case.
- **Distractors:** 80 per case, seed 20261207 (from `hints-dev.json`). They are drawn by `draw_distractors` from the names of every other call that `hints-dev.json` or `hints-heldout.json` lists. A distractor is never a name of the case's own call and never spoken in the excerpt.
- **Channels:** the call under test, then a seeded order of the other held-out calls and the `member_calls` of `hints-dev.json` (seed 20261208, sizes 1, 5 and 20, vaults of 100, 1,000 and 5,000 pages). Development calls are never channel members, so no development decode feeds a held-out prior. The prior links only the names that a no-hints decode at the commit under test spelled right, as in development.
- **Language cases:** the bilingual cases of `recipes-heldout.json`: its sustained, rapid, minority and quiet-second categories and its two switch-into-a-low-confidence-language cases. The terms follow the `language_cases.terms` rule of `hints-dev.json` (at least 7 characters, at most 12 terms). Each case's terms language is chosen before the build with `random.Random(f"20261207:{case_id}").choice(sorted(languages))` over the case's languages. Keys: the FLEURS `transcription` and each utterance's FLEURS language.
- **Noise cases:** the noise-only cases of `recipes-heldout.json`.
- **FLEURS cases wait for their first decision:** these cases decode here only after the eval-runs record of the per-window language decision run exists (design, Migration Plan step 1). They were never used to tune hints.
- **Unit:** the case. Excerpts of one call share a vault and a prior, so the catalogue gates resample calls (section 4).

## 4. Measures

Every paired difference is d = arm − `none`, per case, on the same cases. Every gated measure is "higher is worse", so d > 0 is a loss. 1 point = 0.01.

- **Term error:** missed mentions over mentions, per case (`hints_score.term_outcomes`). A mention is right only when every word of it aligns exactly.
- **Other-word error:** substitutions and deletions on the reference words outside every mention, over those words, per case. Insertions are not in it; whole-case WER is reported.
- **Insertions:** per case, the pool names that the transcript writes more often than the reference speaks them (`hints_score.insertions`). The pool is the case's true terms and distractors for the term arms, and the vault's whole catalogue for a catalogue arm. The `none` row counts over the same pool.
- **Generation limit:** windows that reach the engine's generation limit, per language, summed over cases.
- **Main windows:** main windows whose language differs from the `none` decode's twin (`changed`), and main windows with no twin (`unmatched`).
- **Language cases:** per-region CER on regions whose language differs from the terms' (`cross_language_cer`), and wrong-language share.
- **Noise-only:** characters of the case's normalised hypothesis.
- **Reported, not gated:** continuation-window changes and unmatched windows, whole-case WER, CPU and wall seconds, the true names the prior missed (`packing.true_missing`, which decision 9 reads), and the `oracle` gain.

**Intervals.** Term, language and noise gates use `run.case_interval`: the harness bootstrap over cases (seed 20261205, 10,000 resamples, 95% percentile) for 20 cases or more, and the Student-t interval under 20. Catalogue gates use a call-clustered bootstrap: resample the calls with replacement, take the mean of the per-case differences of the drawn calls' cases, and use the 95% percentile (seed 20261205, 10,000 resamples). Absolute checks use the point value.

## 5. Gate R and gate V

| Check | Gate R arms | Gate V arms | Rule | Largest accepted loss L |
|---|---|---|---|---|
| Term gain | `true` | `true+distractors` | Upper bound of d(term error) below 0 | — (a measured gain) |
| Other words | `true` | `true+distractors`, `distractors` | Upper bound of d(other-word error) ≤ L | 3 points |
| Insertions | `true` | `true+distractors`, `distractors` | Upper bound of d(insertions) ≤ L | 0.10 per case |
| Generation limit | `true` | `true+distractors`, `distractors` | Per language, windows at the limit ≤ `none`'s | 0 |
| Main windows | `true` | `true+distractors`, `distractors` | `changed` = 0 on every case | 0 |
| Language cases | `true` | `true+distractors`, `distractors` | Upper bound of d(cross-language CER) ≤ L; upper bound of d(wrong-language share) ≤ L | 1 point each |
| Noise-only | — | `distractors` | Per case, emitted characters ≤ `none`'s, and insertions = 0 | 0 |

Reasons for the margins:

- **Term gain.** The feature exists to spell names right, so a layer that shows no measured gain on names does not pay for its cost (the root ablation rule). The size of the gain is weighed through the other-word margin instead of a superiority margin. A superiority margin would need more excerpts than the held-out set holds to detect a gain of the size development suggests.
- **Other words, 3 points.** That is about one more wrong word in every 33 words that are not names. An explicit term is a person's own correction, so the explicit layers may cost something to fix names. Above that loss, the transcript reads worse than the names repay. The `distractors` arm belongs to V: a vocabulary's terms are unspoken in most recordings of its scope.
- **Insertions, 0.10 per case.** An unspoken name in a transcript becomes a false mention, which `name_mentions` links to an Entity page. 0.10 per case is about one unspoken name per ten excerpts.
- **Generation limit and main windows, 0.** A window at the limit loses text. Design decision 6 states that hints never move a main window's language.
- **Language cases, 1 point.** This is the per-region CER margin that the per-window language protocol (`protocol-heldout.md`) sets on the same FLEURS categories.
- **Noise, 0.** A name written into noise is a fabricated mention.

## 6. Gate C

| Check | Arms | Rule | Largest accepted loss L |
|---|---|---|---|
| The prior pays | Per case, the mean of d(term error) over `catalogue-c1-v5000`, `catalogue-c5-v5000` and `catalogue-c20-v5000` | Call-clustered upper bound below 0 | — |
| No channel size harms names | Each of the nine catalogue arms | Call-clustered lower bound of d(term error) ≤ 0 | 0 |
| Other words | Each of the nine catalogue arms | Call-clustered upper bound of d(other-word error) ≤ L | 1.5 points |
| Insertions over the whole catalogue | Each of the nine catalogue arms | Call-clustered upper bound of d(insertions) ≤ L | 0.10 per case |
| Generation limit, main windows | Each of the nine catalogue arms | As in section 5 | 0 |
| Language cases | `catalogue-lang` | As in section 5 | 1 point each |
| Noise-only | `distractors` | As in section 5 (a full budget of unspoken names stands in for a prior on noise) | 0 |
| Enough cases | — | At least 30 later excerpts from at least 5 calls; otherwise C is undetermined and stays off | — |

Reasons:

- **The prior pays.** Design decision 7 makes the insertion and language gates necessary for the prior. The root ablation rule adds that a layer stays only when it shows a gain. Averaging over the three channel sizes per case asks one question, whether a recording of a channel of unknown size gains, without testing three times. The 5,000-page vault is the catalogue's load target.
- **Other words, 1.5 points.** This is half the explicit layers' margin, because nobody asked for these names.
- **Every catalogue arm gates the harms.** Each vault and channel size is a state that the product meets, so the worst one binds.
- **Call-clustered intervals.** All the later excerpts of one call share one vault and one prior. Resampling excerpts would treat them as independent and narrow the interval.

## 7. Measures that development shows are unready to gate

The following are reported, not gated:

- **Continuation-window language changes.** A hinted decode's continuation windows need not line up with the `none` decode's, so a change rate cannot always be read.
- **The prior's term gain against the `oracle`, and the true names the prior missed.** These feed decision 9 (the deferred second decode). They decide nothing here.

Two gated measures carry a stated limit:

- **The prior's gain** (section 6) is underpowered. The synthetic prior links only names that a no-hints decode already spelled right, and a recurring name is rare in this corpus. The check stays gated because the root ablation rule requires it.
- **The language and noise checks** have no development result: the development dispatches cut term cases only. Before the held-out build, one development dispatch runs the language and noise cases of `hints-dev.json` on faster-whisper at the commit under test. The record scores them against sections 5 and 6. If an arm fails a check there, the owner amends this protocol before the held-out build.

## 8. Draws, order, dispatch

One draw per arm. The batched path decodes at the first temperature only, so a decode on one machine is deterministic.

1. Run the free checks. Build the held-out set twice; both manifests must match, and the record keeps the manifest sha256 and `repo_head`. The pack report must show every true term applied in the `true` arm. The ONNX pack report at the shipped policy must show no term applied (section 9).
2. Run the members stage. On GitHub-hosted runners, decode the no-hints arm of the held-out calls and the `member_calls`, at the commit under test.
3. Run the term and catalogue stage, sharded by whole held-out calls, with the members' run files as seeds. Every case's `none` arm decodes in the same job as its other arms. A seeded copy feeds the channel priors only. Where both exist, the record reports whether the in-job and seeded decodes are identical.
4. Run the language and noise stage in one dispatch.
5. Score each dispatch, pool the score files, and compute the section 4 intervals.
6. Run the GPU confirmation on a local GPU with steps 2 to 5. Use the product's GPU configuration (CUDA, the batched path at the policy's `batch_size`, the product's GPU compute type) and the same held-out manifest. Admit each job with `harness resources admit`, run one job at a time at the lowest CPU and I/O priority, and confirm in `nvidia-smi` that no other compute process uses the card. The same tables (sections 5 to 7) apply.
7. Write the eval-runs record before anyone quotes a number.

No judge: every measure is deterministic against corpus keys. The run spends no metered model money; the record states the runner minutes.

## 9. ONNX

The ONNX engine ships with a hints budget of 0, so no ONNX result decides anything here. A held-out ONNX decode is not needed for the check that a hints request decodes the same as a no-hints request. At budget 0 the packer applies no term, every arm packs to the empty prompt, and `hints.py` gives them one decode key, so a decode could not show a difference. The wiring is proved without a decode:

1. In step 1 of section 8, the ONNX pack report at the shipped policy shows no applied term in any arm.
2. The worker test of task 5.2 checks that budget 0 sends no prompt and records `disabled`.

A later change that corrects the decoder carries its own protocol and decides whether it can reuse this held-out case set.

## 10. Failed or partial run

A run is partial, and decides nothing, when any of these holds:

- a case is missing, failed or skipped in a gated arm;
- a manifest differs between dispatches, or between the CPU and GPU runs;
- a run header names a commit other than the commit under test, or `code` shows uncommitted changes under `src/`;
- a faster-whisper decode ran a path other than `batched`, or ran on the wrong device;
- a main window is `unmatched` on faster-whisper's batched path;
- a case's `none` decode was copied from another job;
- a CPU run used a thread count other than 4.

Under a partial run, the change does not merge with a layer on until a complete run passes that layer. An infrastructure fault (a crash or an out-of-memory error) allows one `--resume` of that dispatch, recorded. A dispatch that stops at its decode time limit resumes, and that does not count as the infrastructure resume. A dispatch that refuses to start because a channel lacks a member decode is not partial: rerun the members stage for the calls it names. No held-out result tunes anything. A candidate repaired after this run needs a fresh held-out set, and the record states whether the corpus has enough unused calls for one.

## 11. Confounds

- A `none` decode copied from another job would mix the arms with any difference between runner machines. Section 8, step 3 removes this for the held-out run. The run headers recorded no CPU model, so the development hop is unverified.
- The synthetic prior links only names that a no-hints decode spelled right. A vault in which agents correct names (design decision 10) can hold more true names, so the measured gain is a lower bound for the product.
- One draw of distractors fixes which unspoken names enter each prompt. The other-word measure moves with the prompt's content as well as its length, and one draw does not separate the two.
- The FLEURS language and noise cases served the per-window language decision before this run. They were never used to tune hints.
- Main-window language checks are exact on the batched path only. The sequential path decodes after a CUDA out-of-memory fallback, and section 10 makes such a decode partial.

## 12. Harness and product work before the build

1. `hints.py build` gains a held-out path that reads `hints-heldout.json` once and takes the rest from section 3.
2. `hints.py run` decodes each test case's `none` arm in its own job (section 8, step 3) and compares it with a seeded copy.
3. Each run header records the runner's CPU model and logical CPU count.
4. The faster-whisper engine of `hints.py` takes a device, so the GPU confirmation runs the same harness.
5. `hints_score.py` computes the call-clustered interval of section 4.
6. The product gains a per-engine switch, as policy data like `max_tokens`, that turns vocabularies and the channel prior off independently, so that a failed V or C leaves R on. Without it, a failed V or C sets the engine budget to 0, and the record says so.

## 13. Decision record

The eval-runs record holds the case counts, the manifest sha256, the commit under test, every gated difference with its interval and method, each gate's verdict, the reported measures, and the CPU model of each job. A repository report cites the record and holds no number that the record does not hold.

## 14. Amendments

None.
