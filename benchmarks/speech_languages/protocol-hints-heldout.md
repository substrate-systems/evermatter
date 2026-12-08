# Held-out decision protocol: speech vocabulary hints

Drafted 2026-12-07 from the development results, before any held-out case is built or decoded. It is frozen by the commit dated 2026-12-08 that adds this sentence, after the eval-runs record of the development rerun (section 7) stated each layer's verdict. A later change is a numbered amendment with its reason (section 14).

## 1. Decision

The run decides, per layer, whether faster-whisper applies that layer's terms by default. A layer is a source of hint terms with its own switch, `speech.hints.layers.<layer>`:

- **Gate R (`recording`):** names that a person or agent gives for one recording, usually spoken in it. R passes, or `faster_whisper.hints.max_tokens` becomes 0.
- **Gate Vs (`vocabulary_scoped`):** a vocabulary with `match`, such as one scoped to a channel's family tag. Its names belong to the recordings in its scope: some are spoken in a given recording, most are not.
- **Gate Vu (`vocabulary_unscoped`):** a vocabulary without `match`. It reaches every recording, so its names are mostly unrelated to the one being decoded.
- **Gate G (GPU confirmation):** the product's GPU configuration repeats the R, Vs and Vu rules (section 8).
- **The channel prior (`channel`) is reported, not gated.** It ships off. The owner decided this before the freeze, because this corpus cannot measure the prior's gain: its channels are unrelated companies, so a name rarely recurs across recordings. A later change evaluates the prior on recordings whose names recur across a channel, and that evaluation decides switching it on.

Order: R first. Vs and Vu are judged only when R passes, because a budget of 0 turns every layer off. Vs and Vu are judged independently of each other. A failed or undetermined gate turns that layer's switch off and leaves the other layers as decided. Each layer ships on only when the CPU run (sections 5 and 6) and the GPU run (section 8) both pass it.

The eval-runs record of the development rerun (section 7) states each layer's development verdict before the freeze; the margins here were fixed before that rerun.

The ONNX engine has no gate in this run. It ships with hints off (`decoding.hints.max_tokens: 0`), because the pinned upstream int8 decoder's cache branch drops speech under a prompt (section 9).

## 2. Arms

All faster-whisper arms run the product's own decode at the commit under test through `hints.py run --engine faster-whisper`. They use the product's CPU configuration: `large-v3`, the product's CPU compute type, the batched path at the policy's `cpu_batch_size`, and 4 threads. They use the policy revisions that the commit under test ships, with `faster_whisper.hints.max_tokens` 220. The prior arms switch every layer on in the harness's own process; nothing else changes the shipped switches. No arm runs from a stand-in copy.

| Arm | Prompt | Cases | Gate |
|---|---|---|---|
| `none` | No terms | All | Baseline |
| `true` | The case's true terms as the recording's own terms | Term, language | R; Vs on language cases |
| `vocabulary-scoped` | Every tagged name of the case's own call, in a seeded order, as a scoped vocabulary | Term | Vs |
| `true+distractors` | The true terms, then distractors up to the budget, one decode per distractor seed | Term, language | Vu |
| `distractors` | Distractors only, up to the budget, one decode per distractor seed | Term, language, noise | Vu |
| `catalogue-c{1,5,20}-v5000`, `catalogue-c20-v100` | The product's channel prior for a channel of 1, 5 or 20 calls | Later term excerpts | Reported |
| `catalogue-lang` | A channel prior in the terms' language | Language | Reported |
| `oracle` | The `true` decode on the later excerpts: the ceiling of the prior's gain | Later term excerpts | Reported |

Arms whose prompts pack to the same text share one decode, as `hints.py` already does. A vault holds only the names that some no-hints decode of its channel spelled right, so every vault stays far below its size cap. The `v5000` arms therefore hold the whole channel's names. `catalogue-c20-v100` is kept as a stress case of a small vault.

## 3. Cases and unit

- **Term cases:** every turn that `hints-heldout.json` lists, cut by the rules of its `selection` block, as `hints.py build` cuts development turns. Each call's first half of turns is `earlier` and its second half is `later`, by the same rule as development. The build records the case count. The set holds about one hour of audio by the plan's `target_seconds`.
- **Keys:** the Earnings-21 tagged name tokens of each turn, with the labels in `hints-labels.json`. No model aligns, cuts or keys a case.
- **Scoped vocabulary:** for each term case, every tagged name token of its own call in the corpus transcript, both halves, deduplicated by the build's normalisation, shuffled by `random.Random(f"{seed}:{call_id}")` with the distractor seed. It never holds a name of another call.
- **Distractors:** 80 per case, drawn by `draw_distractors` from the names of every other call that `hints-dev.json` or `hints-heldout.json` lists, at 3 seeds starting from 20261207 (`--distractor-seeds 3`). A distractor is never a name of the case's own call and never spoken in the excerpt.
- **Channels:** the call under test, then a seeded order of the other held-out calls and the `member_calls` of `hints-dev.json` (seed 20261208). Development calls are never channel members, so no development decode feeds a held-out prior. The largest held-out channel holds every held-out and member call, which is fewer than 20; the record states its size.
- **Language cases:** the bilingual cases of `recipes-heldout.json`: its sustained, rapid, minority and quiet-second categories and its two switch-into-a-low-confidence-language cases. The terms follow the `language_cases.terms` rule of `hints-dev.json` (at least 7 characters, at most 12 terms). Each case's terms language is chosen before the build with `random.Random(f"20261207:{case_id}").choice(sorted(languages))` over the case's languages. A language written without spaces between words gives no terms, so such a case takes its terms from its other language (`hints.terms_language`). Keys: the FLEURS `transcription` and each utterance's FLEURS language.
- **Noise cases:** the noise-only cases of `recipes-heldout.json`.
- **FLEURS cases wait for their first decision:** these cases decode here only after the eval-runs record of the per-window language decision run exists (design, Migration Plan step 1). They were never used to tune hints.
- **Unit:** the case. Excerpts of one call share speakers, audio and a scoped vocabulary, so every Earnings-21 interval clusters by call (section 4).

## 4. Measures

Every paired difference is d = arm − `none`, per case, on the same cases. Every gated measure is "higher is worse", so d > 0 is a loss. 1 point = 0.01. An arm decoded at several distractor seeds enters each case as the mean over its seeds; the record reports the spread between seeds.

- **Term error:** missed mentions over mentions, per case (`hints_score.term_outcomes`). A mention is right only when every word of it aligns exactly.
- **Ordinary-word errors:** per case, the substitutions and deletions on reference words outside every mention, plus the inserted words outside every mention. The rate divides by the reference words outside every mention. Counting insertions here catches a decode that writes text nobody said.
- **Net cost:** per case, d(ordinary-word errors) + k × d(missed mentions), in words, with k = 5. A name fixed lowers it by 5; each ordinary word made wrong raises it by 1. This is the trade the gates accept: up to five ordinary-word errors per name fixed.
- **Name insertions:** per case, the pool names that the transcript writes more often than the reference speaks them (`hints_score.insertions`). The pool is the arm's own terms. The `none` row counts over the same pool.
- **Generation limit:** windows that reach the engine's generation limit, per language, summed over cases.
- **Main windows:** main windows whose language differs from the `none` decode's twin (`changed`), and main windows with no twin (`unmatched`).
- **Language cases:** per-region CER on regions whose language differs from the terms' (`cross_language_cer`), and wrong-language share.
- **Noise-only:** characters of the case's normalised hypothesis.
- **Reported, not gated:** continuation-window changes and unmatched windows, whole-case WER, CPU and wall seconds, the distractor seed spread, every channel-prior measure, the true names the prior missed (`packing.true_missing`, which decision 9 reads), and the `oracle` gain.

**Intervals.** Every Earnings-21 check uses one method: the call-clustered interval of `hints_score.cluster_interval` (a cluster-robust CR1 variance of the case mean, Student-t on calls − 1 degrees of freedom). A percentile bootstrap over a handful of calls under-covers, which would make a non-inferiority check too easy to pass. The case-level bootstrap is reported beside it. FLEURS language and noise cases are independent utterances and use `run.case_interval` (the bootstrap over cases, seed 20261205, 10,000 resamples, 95% percentile, for 20 cases or more; Student-t under 20). Absolute checks use the point value.

## 5. Gates R, Vs and Vu

| Check | R arm | Vs arm | Vu arms | Rule | Largest accepted loss L |
|---|---|---|---|---|---|
| Term gain | `true` | `vocabulary-scoped` | `true+distractors` | Upper bound of d(term error) below 0 | — (a measured gain) |
| Net cost | `true` | `vocabulary-scoped` | `true+distractors`, `distractors` | Upper bound of net cost ≤ L | 0.5 words per case |
| Ordinary-word cap | `true` | `vocabulary-scoped` | `true+distractors`, `distractors` | Upper bound of d(ordinary-word error rate) ≤ L | 5 points |
| Name insertions | `true` | `vocabulary-scoped` | `true+distractors`, `distractors` | Upper bound of d(name insertions) ≤ L | 0.10 per case |
| Generation limit | `true` | `vocabulary-scoped` | `true+distractors`, `distractors` | Per language, windows at the limit ≤ `none`'s | 0 |
| Main windows | `true` | `vocabulary-scoped` | `true+distractors`, `distractors` | `changed` = 0 on every case | 0 |
| Language cases | `true` | `true` | `true+distractors`, `distractors` | Upper bound of d(cross-language CER) ≤ L; upper bound of d(wrong-language share) ≤ L | 1 point each |
| Noise-only | — | — | `distractors` | Per case, emitted characters ≤ `none`'s, and name insertions = 0 | 0 |

`distractors` has no term gain check: it holds no spoken name. It gates Vu's harms, because an unscoped vocabulary's names are unspoken in most recordings it reaches.

Reasons for the margins:

- **Term gain.** The feature exists to spell names right, so a layer that shows no measured gain on names does not pay for its cost (the root ablation rule). The size of the gain is weighed by the net cost.
- **k = 5.** A misspelled name breaks the link from a transcript to the person, company or product it names, and with it every later recall of that link. A wrong ordinary word rarely changes what a sentence is about. Five ordinary-word errors for one name fixed is the trade the owner accepts. It is set before the development rerun, so no result tunes it.
- **Net cost, 0.5 words per case.** After the names fixed are credited, the transcript may carry at most half a wrong word per excerpt more than without hints, below what a reader notices in an excerpt.
- **Ordinary-word cap, 5 points.** One word in 20 outside the names. It stops a layer from fixing many names while it degrades the rest of the transcript, which the net cost alone would allow.
- **Name insertions, 0.10 per case.** An unspoken name in a transcript becomes a false mention, which `name_mentions` links to an Entity page. 0.10 per case is about one unspoken name per ten excerpts.
- **Generation limit and main windows, 0.** A window at the limit loses text. Design decision 6 states that hints never move a main window's language.
- **Language cases, 1 point.** This is the per-region CER margin that the per-window language protocol (`protocol-heldout.md`) sets on the same FLEURS categories. Vs shares R's arm there because both are related terms in one language, the same prompt shape.
- **Noise, 0.** A name written into noise is a fabricated mention.

## 6. The channel prior, reported

The record reports, for each catalogue arm against `none`, with the call-clustered interval: d(term error), net cost, d(ordinary-word error rate), d(name insertions) over the arm's catalogue, the generation limit and the main windows; for `catalogue-lang`, the language-case measures; and the `oracle` gain with the true names the prior missed. None of these decides anything in this run.

What decides the prior later: a set of recordings in which names recur across a channel, with keys written from source truth, evaluated by the same measures. The members stage of section 8 still runs, because the reported prior arms read it.

## 7. Before the freeze

The development set is rerun, and the record scores it against sections 5 and 6, before this protocol is committed:

1. The term stage, with every case's `none` decoded in its own job and 3 distractor seeds.
2. One dispatch of `none` and `vocabulary-scoped` over every development term case.
3. One dispatch of the language and noise cases of `hints-dev.json`.
4. The whole pipeline of section 8, steps 1 and 5, at the commit under test on the development set: build twice and compare, pack report, score, pool, intervals.

The record states the rerun's verdict per layer. When a layer fails on development, the protocol still freezes with the margins above: a margin never moves to pass a layer. If Vu fails again, the owner may choose a lower vocabulary token budget on development and freeze that value, as a numbered amendment before the build.

Continuation-window language changes stay reported: a hinted decode's continuation windows need not line up with the `none` decode's, so a change rate cannot always be read.

## 8. Draws, order, dispatch

One draw per arm, and one per distractor seed for the distractor arms. The batched path decodes at the first temperature only, so a decode on one machine is deterministic.

1. Run the free checks. Build the held-out set twice; both manifests must match, and the record keeps the manifest sha256 and `repo_head`. The pack report must show every true term applied in the `true` arm. The ONNX pack report at the shipped policy must show no term applied (section 9).
2. Run the members stage. On GitHub-hosted runners, decode the no-hints arm of the held-out calls and the `member_calls`, at the commit under test. Its run files feed the reported prior arms only.
3. Run the term stage, sharded by whole held-out calls, with the members' run files as seeds. Every case's `none` decodes in the same job as its other arms, and each decode records its runner (CPU model and runner name).
4. Run the language and noise stage in one dispatch.
5. Run the validity checks of section 10 on every run file. Then score each dispatch, pool the score files, and compute the section 4 intervals.
6. Run the GPU confirmation on a local GPU with steps 2 to 5. Use the product's GPU configuration (CUDA, the batched path at the policy's `batch_size`, the product's GPU compute type) and the same held-out manifest. Start each job as its own service, so that restarting a terminal does not stop it. Admit each job with `harness resources admit`, run one job at a time at the lowest CPU and I/O priority, and confirm in `nvidia-smi` that no other compute process uses the card. The same tables (section 5) apply.
7. Write the eval-runs record before anyone quotes a number.

No judge: every measure is deterministic against corpus keys. The run spends no metered model money; the record states the runner minutes. Run artifacts keep the workflow's retention (30 days); the record keeps the score files' sha256.

## 9. ONNX

The ONNX engine ships with a hints budget of 0, so no ONNX result decides anything here. A held-out ONNX decode is not needed for the check that a hints request decodes the same as a no-hints request. At budget 0 the packer applies no term, every arm packs to the empty prompt, and `hints.py` gives them one decode key, so a decode could not show a difference. The wiring is proved without a decode:

1. In step 1 of section 8, the ONNX pack report at the shipped policy shows no applied term in any arm.
2. The worker test of task 5.2 checks that budget 0 sends no prompt and records `disabled`.

A later change that corrects the decoder carries its own protocol and decides whether it can reuse this held-out case set.

## 10. Failed or partial run

A run is partial, and decides nothing, when any of these holds:

- a case is missing, failed or skipped in a gated arm or seed;
- a manifest differs between dispatches, or between the CPU and GPU runs;
- a run header names a commit other than the commit under test, or `code` shows uncommitted changes under `src/`;
- a faster-whisper decode ran a path other than `batched`, or ran on the wrong device;
- a main window is `unmatched` on faster-whisper's batched path;
- the arms of one case come from more than one runner, or a case's `none` decode was copied from another job;
- a CPU run used a thread count other than 4.

Under a partial run, the change does not merge with a layer on until a complete run passes that layer. An infrastructure fault (a crash or an out-of-memory error) allows one `--resume` of that dispatch, recorded. `--resume` decodes again every arm of any case that is not complete in all arms, `none` included, so a case's arms always come from one runner. A dispatch that stops at its decode time limit resumes the same way, and that does not count as the infrastructure resume. A dispatch that refuses to start because a channel lacks a member decode is not partial: rerun the members stage for the calls it names.

A fix to the harness alone, with `src/` unchanged at the commit under test, keeps the held-out set: rescore or rerun the affected dispatch. No held-out result tunes anything. A candidate whose `src/` changes after this run needs a fresh held-out set. This corpus has none left: every call is a development, member, held-out or unmappable call, and the member calls cannot serve, because their decodes feed this run's priors and appear in its record. A repaired candidate therefore needs another corpus with tagged names.

## 11. Confounds

- A `none` decode copied from another job would mix the arms with runner differences. The development rerun and the held-out run decode `none` in the same job (section 8, step 3).
- The distractor arms move with the prompt's content as well as its length. Three seeds, averaged per case, keep one draw from deciding Vu; the record reports their spread.
- The scoped-vocabulary arm takes every tagged name of the case's call. A real scoped vocabulary may hold fewer of the names spoken, or more unspoken ones; the arm stands for a vocabulary kept for one channel.
- The FLEURS language and noise cases served the per-window language decision before this run. They were never used to tune hints.
- Main-window language checks are exact on the batched path only. The sequential path decodes after a CUDA out-of-memory fallback, and section 10 makes such a decode partial.

## 12. Harness and product work before the build

Each item is done before the freeze, at the commit under test:

1. `hints.py build --set heldout` builds the held-out set only with an explicit `--heldout-protocol` path, and heavy-media has a `cases=hints-heldout` value.
2. `hints.py run` decodes each case's `none` in its own job, records a runner per decode, and decodes again every arm of an incomplete case on `--resume`.
3. `--distractor-seeds N` decodes the distractor arms once per seed; the scorer averages per case and reports the spread.
4. The faster-whisper engine of `hints.py` takes a device, so the GPU confirmation runs the same harness.
5. `hints_score.py` computes the call-clustered interval of section 4, the ordinary-word errors with insertions, and the net cost.
6. The `vocabulary-scoped` arm and a `--arms` selector.
7. The product switches each layer off alone (`speech.hints.layers`), records the layers a decode ran without in `asr_hints_layers_off`, and tells the agent when a layer it used is off.

## 13. Decision record

The eval-runs record holds the case counts, the manifest sha256, the commit under test, every gated difference with its interval and method, each gate's verdict, the reported measures, the distractor seed spread, and the runner of each decode. A repository report cites the record and holds no number that the record does not hold.

## 14. Amendments

None.
