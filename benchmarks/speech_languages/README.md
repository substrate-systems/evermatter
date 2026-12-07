# Speech language evaluation (code-switching)

A real-model harness for one question: when a recording changes language, does the transcript keep
each stretch in the language that was spoken? Evermatter transcribes speech with faster-whisper
`large-v3`. With no language requested it detects one language per file and forces it on every
chunk, so a recording that switches language comes out translated into the first language.
faster-whisper's `multilingual=True` detects the language again for every chunk. This harness measures
the arms before the product changes.

## Layout

| Path | What |
|---|---|
| `run.py` | One script, three subcommands: `build`, `run`, `score` |
| `recipes-dev.json` | 27 development cases (FLEURS `dev` split), four of them switching into languages the model detects with low confidence. Iterate against these |
| `recipes-heldout.json` | 32 held-out cases (FLEURS `test` split, language pairs that dev does not use, including one close pair, two switches into languages the model may detect with low confidence, and three long one-language recordings) |
| `recipes-mono-long.json` | 6 development cases of about ten minutes each, one language per case (category `monolingual_long`, FLEURS `dev` split, languages that held-out does not use). Build with `--out <root>/cases/mono-long` |
| `hints.py` | The hints dimension (see "Hints dimension" below): `build`, `pack`, `run`, `score`, `pool`, `terms` |
| `hints-dev.json` | The hints development set: the corpus pin, the selected calls and turns, the member calls and their turns, the seeds, the FLEURS language cases and the channel sizes |
| `hints-heldout.json` | The held-out call list. Nothing in this directory reads or builds it; the held-out protocol does, once |
| `hints-labels.json` | Which corpus entity labels count as a name, and each one's category |
| `hints_corpus.py`, `hints_vault.py`, `hints_score.py` | Corpus cutting, synthetic vaults and scoring for `hints.py`. `hints_corpus.py plan` rewrites the call lists |
| `ci-hints.sh` | The hints evaluation and the catalogue timing on a GitHub-hosted runner |

Python standard library, numpy and the checkout's own environment (faster-whisper, ctranslate2,
`huggingface_hub`). The harness adds no dependency. Nothing here ships in the wheel.

## Licences and data

- The speech is FLEURS (`google/fleurs`, CC BY 4.0; Conneau et al., 2022, arXiv:2205.12446), pinned at
  revision `70bb2e84b976b7e960aa89f1c648e09c59f894dd`. `build` downloads only the files a recipe needs,
  under `/tmp/speech-languages/fleurs/`. No audio is committed.
- The noise is generated from the recipe's seed.
- The hints term cases use Earnings-21 (`revdotcom/speech-datasets`), pinned at revision
  `c05ab6fd8b4b627d123c922a22a39e993dd37635`. The repository's `LICENSE.md` states that its transcripts and
  associated text are CC BY-SA 4.0, and that statement does not cover the audio. `hints.py build` downloads
  only the files a recipe needs, under a cache outside the repository. No audio or transcript is committed.
- The Earnings-22 files of the same repository carry number-type entity tags only, so they hold no names
  and the hints cases do not use them.
- faster-whisper and the Whisper model weights are MIT licensed.
- The reference text is the FLEURS `transcription` column, which is source truth. The harness never takes
  an expected value from a model's output.

## Held-out rule

Held-out is not run during iteration. Build and run `recipes-heldout.json` once, on the final candidate,
and never use its results to tune a prompt, a threshold or a routing rule. A held-out failure is
reported as a failure, not repaired against the same cases. The development recipes are the place to
look at transcripts and fix things.

## How to run

Run from the repository root with the project environment. `-I` keeps a stray `json.py` in the current
directory from loading. The script puts this checkout's `src/` first on `sys.path`, so it measures this
checkout, not an editable install elsewhere.

1. Build the cases. Each case becomes a 16 kHz mono 16-bit WAV, a truth JSON and a `manifest.json` with
   the sha256 of every source and case file. A second build gives an identical manifest.

   `.venv/bin/python -I benchmarks/speech_languages/run.py build --recipes benchmarks/speech_languages/recipes-dev.json`

2. Run one arm per command. `--device` is required, because a GPU can belong to another job.

   `.venv/bin/python -I benchmarks/speech_languages/run.py run --arm A1 --cases /tmp/speech-languages/fleurs/cases/dev --out /tmp/speech-languages/fleurs/runs/dev-A1.jsonl --device cuda`

3. Score any set of runs. The first run is the baseline for the paired differences unless `--pair A:B` names others.

   `.venv/bin/python -I benchmarks/speech_languages/run.py score --cases /tmp/speech-languages/fleurs/cases/dev --runs dev-A0.jsonl dev-A1.jsonl dev-OracleIsolated.jsonl dev-OracleRouting.jsonl --out dev-summary.json`

A quick check without a GPU: `build --only dev-sustained-et-en dev-mono-et`, then `run` each arm from a
stand-in copy (see "Stand-in arms") with `--device cpu --model small`. On the sustained case A0 forces the first language on the second stretch,
and A1 labels the two stretches with different languages.

`build --only <case id>...` builds a subset and picks the same utterances as a full build.
`run --audio <file>` transcribes one arbitrary file (A0 or A1, from a stand-in copy) and prints its segments with their languages.
`run --resume` appends to an interrupted run file. `run --label A0-r2` names a repeat of an arm, so
`score` can take it beside the first run: a decode that falls back to sampling is not deterministic,
so repeat the arms that matter. `--model` and `--batch-size` default to `large-v3` and the policy's `batch_size`. `EVERMATTER_ASR_COMPUTE_TYPE` passes through to the product's loader.
`run --chunk-seconds N` (1 to 30) passes N to the batched pipeline as `chunk_length`, the longest VAD chunk.
Without it the library's 30 s applies. The run record keeps it as `chunk_seconds`. Only the batched path
honours it, and `media_models.json` is not touched. A chunk is padded to Whisper's 30 s window whatever N is.

## Arms

An arm is one entry in `ARMS`: a `decode` function and an optional audio `transform`. A new arm, for
example loudness normalisation or a routing rule, is one function and one row.

| Arm | What it does |
|---|---|
| `A0` | The product default. No language, `multilingual=False`: one language for the whole file |
| `A1` | The same, with `multilingual=True`: the language is detected again for every chunk |
| `A1R` | A1, then tail resume: after a batch decodes, each chunk whose last segment ends more than `TAIL_MIN_S` (2 s) before its speech does is decoded again from that segment's end (the chunk's own mel frames from there, padded to the window), through the library's own `forward`, so each tail detects its own language. A tail is padded to the full window and the decoder can stamp a segment's end inside the padding, so each resumed segment's end is clamped to its chunk's speech end. `--chunk-seconds N` applies to A1R like any batched arm; run it as `--arm A1R --label A1Rc15 --chunk-seconds 15`. At most `MAX_RESUMES` (3) rounds per chunk; a chunk with no decoded segment is skipped. Batched path only. The chunk record keeps `main_segments`, `resumes`, `recovered_s` and a `tails` list (`from_s`, `to_s`, `no_speech_prob`, `avg_logprob`, `capture`) |
| `A1Rq` | A1R, but a tail is dropped when the library's no-speech rule calls it silence: `no_speech_prob` above `TAIL_NO_SPEECH_PROB` (0.6) and `avg_logprob` below `TAIL_LOGPROB_FLOOR` (-1.0), the sequential decoder's own defaults, which the batched pipeline carries but never applies |
| `A1RH` | A1R plus a language switch rule, applied to every window (`--switch-probability T`, default 0.9; 0 never overrides, so the arm then equals A1R). The first main chunk is compared with the file-level language the library resolved (the tokenizer's `language_code`); each later main chunk with the language chosen for the previous main chunk; a tail with the language chosen for its parent decode (its chunk, then the previous round). A window keeps its own top-1 language when it equals that language or its probability is at least T; otherwise it decodes in that language. The decode uses the chosen language because `detect_language`'s answer is reordered to put it first, at the same call the capture wraps. The capture item keeps the model's own `dist` and adds `chosen` and `overridden`; a segment's `language` is the chosen one (`language_source` is `switch_override` when the rule changed it). Batched path only |
| `A1RHL` | A1RH, but the next main chunk of the same batch confirms a change: a window keeps a new top-1 language below T when the next main chunk's top-1 is the same language. A tail looks ahead to the main chunk after its own. A batch's last chunk has no look-ahead, so only T can take its change. The capture item adds `confirmed`, and the run check counts `switch_confirmations`. Batched path only |
| `A1RHS` | A1RH, but a weak change is held back only when the next main chunk of the same batch returns to the language before it, an isolated flip. A tail looks ahead to the main chunk after its own. A batch's last chunk has no look-ahead and keeps its own top-1 language. The capture item adds `confirmed`, and the run check counts `switch_confirmations`. Batched path only |
| `OracleIsolated` | Each speech region decoded alone with its true language forced. It measures isolated decoding as well as language, so it is the ceiling for transcript quality, not for routing. `Oracle` is its old name; `run --arm Oracle` still works and run files written under that name still score |
| `OracleRouting` | The A1 decode of the whole file (same VAD chunks, same product decode) with each chunk's language detection replaced by its truth language: the language with the most speech time in the chunk. It isolates the language decision from isolated decoding. It cannot name a language that is not the majority of a chunk, so a short utterance inside a host-language chunk stays in the host language. Needs `--cases`, for the truth, and the batched path: CUDA, or `--force-batched` for a wiring check |

Every arm except `P` is a stand-in: it calls the product's own `_start_decoding` with the policy from
`media_models.json` (`speech` → `faster_whisper`), on the model `_get_whisper()` loads, and adds the
harness's capture, tail resume and switch rule. `P` calls the product's speech backend as a default
request does (`product_arm.py`). Each run records the decoding path
that ran (`batched` on CUDA, `sequential` on CPU or after the silent CUDA out-of-memory fallback), the
model, the compute type, the batch size, the wall seconds and the peak GPU memory. GPU memory is the
device-wide `nvidia-smi` figure for device 0, so another process on the card counts in it.

### Stand-in arms

A stand-in arm measures the library's own batched pipeline with the harness's mechanism on top, or today's
default. Run it on the product code of the base commit, the merge base with `main`, not on a commit that
already decodes per window: there the harness's resume and rule would stack on the product's. The harness
runs a stand-in arm only from a stand-in copy, and runs `P` only outside one, on the commit under test.
Each run header's `code` names the harness commit and the product commit.

1. Bring `main` up to date: `git fetch origin main`.
2. Make an empty folder for the copy: `mkdir -p /tmp/speech-languages/standin`.
3. Copy this checkout's harness into it: `git archive HEAD benchmarks | tar -x -C /tmp/speech-languages/standin`.
4. Copy the base commit's product code into it: `git archive "$(git merge-base HEAD origin/main)" src | tar -x -C /tmp/speech-languages/standin`.
5. Record both commits in it: `printf '{"harness": "%s", "base": "%s"}\n' "$(git rev-parse HEAD)" "$(git merge-base HEAD origin/main)" > /tmp/speech-languages/standin/standin.json`.
6. Run each stand-in arm with `/tmp/speech-languages/standin/benchmarks/speech_languages/run.py` and the project environment.

Expected result: the run file's header shows `code` with the base commit as `product` and `standin_copy: true`.

### The decision run's two halves

`driver-heldout.sh` runs section 8's GPU half locally (admission and the nvidia-smi
exclusivity check per job); the CPU arms run on GitHub Actions, because benches and
evals run on runners, not on local machines. One dispatch of the `speech-cpu` job in
`.github/workflows/heavy-media.yml` runs, on one runner and one job at a time: S0-cpu,
P-cpu at the policy's `cpu_batch_size`, P-cpu at half of it, O0 and O1, at a fixed
thread count (`threads` input), then uploads its run files, score summaries and
`decide` output as the `speech-cpu-runs` artifact. The job makes the stand-in copy
itself; `cases=heldout` is this driver's dispatch, `dev-*` sets iterate. `only`
restricts every arm to named cases so a too-long set splits over dispatches; run
files carry a shard tag in the name, and `decide` merges same-label files whose case
sets are disjoint into one draw (a repeated decode is labelled `-r2`, so disjoint
shards cannot be mistaken for one). Groups key on the build's manifest sha256, so a
runner path and the local copy of the same build land in one group.

### How per-chunk languages are captured

faster-whisper does not put a language on a segment. The harness wraps the loaded CTranslate2 model in a
proxy that delegates everything and records every `detect_language` call with its full distribution.

- Batched path: `BatchedInferencePipeline.forward` runs in a subclass that tags each batch's detections
  and keeps its chunks. Segments map to chunks by order, and the batch's detection gives the chunk's language.
- Sequential path: a segment takes the latest detection when it is yielded.
- File-level detection runs eagerly inside `transcribe()`. It is recorded as phase `file` and kept apart
  from the per-chunk phase.

In an `OracleRouting` run the capture hands the engine a one-hot distribution for the truth language
instead of the model's answer. The segment's `language_source` is `routed`, its `language_probability` is
empty, and `top3` keeps what the model's own detection said. A chunk with no truth speech in it keeps the
model's answer (`chunks_unrouted`, `segments_unrouted` in the check). The chunk's speech comes from
`options.clip_timestamps`, not from the chunk's own `segments` list: faster-whisper 1.2.1's `collect_chunks`
leaves the first segment of every chunk after the first out of that list.

Each case record carries `capture_check`. On the batched path the number of per-chunk detections must
equal the number of chunks (plus the number of tail decodes, in A1R and A1Rq), and no segment may lack a language. On the sequential path every segment must
carry a detection. `score` prints the decoding paths each arm used, so a silent CUDA out-of-memory
fallback to sequential shows, and lists the cases whose check failed (`capture_check_failed` in the summary).

`run --force-sequential` decodes with the product's sequential branch (`WhisperModel.transcribe` with the policy's
`options`) on CUDA too. The model stays on the GPU; for the one `_start_decoding` call the harness answers that
the model is not on CUDA. The case record keeps `decoding: sequential` and `forced_sequential`. With `multilingual=True`
that path detects the language again at every window it opens, and a window starts where the last one ended in time,
not at a fixed VAD chunk. Each segment takes the latest detection at the moment the engine yields it. `OracleRouting`
refuses the flag, and so do `--force-batched`, `--chunk-seconds` and `--batch-size`.

`--force-batched` exists to check the batched capture on a machine without a GPU. It makes the product's
CUDA branch run on the CPU. Never measure with it.

## Metrics

The text normalisation is the same for every language: Unicode NFKC, casefold, drop every character whose
category starts with `P` or `S`, collapse whitespace.

| Metric | Definition |
|---|---|
| CER, WER | Levenshtein distance over characters or words between the case's whole transcript and its whole reference. The transcript is every segment's text in time order, whatever the segment overlaps. The reference is every speech region's text in order, joined by a space. Noise regions have no reference, so text emitted in them counts as insertions. A case's CER is its edits over the reference's characters, so a segment that spans two utterances costs nothing |
| per-region CER, WER | The same alignment, each edit given to one region. A substitution or a deletion goes to the region of the reference item it touches. An insertion goes to the region of the next reference item, and the last region takes the ones after the end. A region owns the space that follows it, so `ref_chars` counts it. `char_ops` splits a region's edits into `sub`, `del` and `ins`. An edit next to identical characters can land on either neighbouring region, so read a single region's figure as indicative. The case figures are exact |
| wrong-language share | Share of a speech region's time that segments of another language overlap. An A0 segment takes the file language |
| switch error (s) | For each true switch, the distance from the gap between the two utterances to the nearest predicted boundary into the new language. 0 inside the gap. Unknown, not 0, when the arm never labels that language (`switch_found_rate` shows how often) |
| repetitions | Consecutive segments with the same normalised text |
| high compression | Segments whose text has a zlib compression ratio above 2.4 |
| noise chars | Characters of the segments that overlap a noise region more than any other region. A long segment that runs from the noise into the next utterance counts whole |
| gap chars | Characters of the segments that overlap no region |

The summary holds each metric per case, per category and for all cases, and the paired difference
between arms with a bootstrap 95% interval over cases (seed 20261205, 10,000 resamples). An interval that
contains zero means no measured change. A failed or missing case stays in the denominator and shows in `n_failed`.

## Recipes

A recipe file is data: a case has an id, a category, a gap in seconds, a seed and an ordered list of parts.
A speech part names its FLEURS config, split, utterance count and Whisper language code; there is no
language table in the code. Optional fields: `gain_db`, `min_seconds` and `max_seconds` (default 6 to 20 s),
and `"wer": false` for a script without word spaces. A noise part names `kind` (`white` or `pink`),
`seconds` and `level_db` (RMS, dBFS). Silence of `gap_seconds` separates the parts and the utterances.
`exclude` lists sentences that no case may use. One of them is an existing test fixture.

| Category | What the case does |
|---|---|
| `sustained` | One switch: six utterances in one language, then six in another |
| `rapid` | The language alternates every utterance |
| `minority` | One short utterance in a third language inside a host language |
| `monolingual` | Control: one language throughout. Any language switch here is false |
| `quiet_second` | A switch where the second language is 18 dB quieter |
| `noise` | Noise only, and noise between two stretches of speech |

Selection is seeded and never reuses a source utterance. FLEURS translates each sentence into every
language, so a case never takes one sentence id twice.

## Hints dimension (speech vocabulary hints)

This dimension measures one question for both engines: do vocabulary hints keep a name spelled right
without costing the rest of the transcript? It follows design decision 7 of the change
`add-speech-vocabulary-hints`. `hints.py` runs the product's own decode with hints passed to it. It
re-implements neither packing nor decoding.

**Cases.** `hints.py build` writes the same case format as `run.py` (16 kHz mono WAV and a `truth.json` per
case, plus a manifest) with a `hints` block in each truth file.

- *Term cases* are whole speaker turns of 20 to 90 seconds from Earnings-21 that hold at least one tagged name.
  The transcripts have no token timestamps, so a turn is cut where the diarization turn is. A call's
  diarization turns map to its transcript's speaker runs in order. A call is used only when the turn counts
  and the speakers agree. Reference text and true terms come from the transcript tokens, and no model aligns,
  cuts or keys a case.
- A name is a token run that the corpus tags with a label listed in `hints-labels.json`: organisation,
  product, person and place. Number, money, date and percent labels are never terms. The label file maps
  `FAC`, the corpus's facility label, to a place; change that file to change the reading.
- *Distractors* are names from other calls, drawn with a fixed seed. The key is the tagged tokens. The corpus's
  `oracle_list.txt` is never used. Each case's `truth.json` records the draw (seed, count, pool, exclusions), so
  a rerun draws the same distractors and a `--distractor-seeds` run adds draws without rebuilding the case.
- *Language cases* are bilingual cases of this directory's FLEURS recipes, with terms in one of the two
  languages. *Negative cases* give a full budget of distractors on speech and on noise.
- Development and held-out calls are split by call with a fixed seed. `hints.py build` builds the development
  set by default. `--set heldout` builds the held-out list only when `--heldout-protocol` names an existing
  protocol file — a guard against an accidental build — and expands it with the development set's term rule,
  member calls, distractor pool and channel sizes, plus the language and noise cases of
  `recipes-heldout.json`. A mapped call on neither side is a *member*: its turns get the no-hints
  decode only, to teach channel priors. A call whose turns do not map is pool: its names feed the distractors,
  and its audio is never used.

**Arms.** In the product's order: no hints; the true terms as the recording's own hints; the case's own call's
names as a `match`-scoped vocabulary; the true terms then distractors up to the budget; distractors only. The
`vocabulary-scoped` arm models a channel's vocabulary: the tagged names of every turn of the case's own call,
most of them unspoken in the excerpt, which `build` writes into the truth as `hints.scoped` so a rerun
reproduces it and the scorer counts its insertions over that list alone. Arms whose prompts pack identically
share one decode. Each case's `none` arm decodes in the same job as its other arms — a members-stage run file
may feed a channel's prior but never stands in for a case's `none`, and `run` refuses a seeded decode of a
case's own audio. The distractor-bearing arms decode once per fixed draw when `--distractor-seeds` is above
1, and each decode records the runner identity (name, CPU model, logical count) and whether it matches a
seeded decode of the
same audio. `hints.py pack` reports how many true terms survive packing, from the order and the tokenizer,
without a decode.

**Automatic layer.** The catalogue arms use synthetic vaults of up to 100, 1,000 and 5,000 Entity pages built
through the product's catalogue code, with channels of 1, 5 and 20 calls. A channel holds the call under test
and other calls whose turns were decoded without hints: the development calls and the members. The channel
prior comes from notes that link only the names a no-hints decode spelled right, for every call in it. For the
call under test that is the decode of its earlier excerpts. For any other call it is the decode of all its
excerpts, read from the run files the members stage left. A name that no decode spelled right has no page and
no link, so no true spelling of it reaches the vault, and a channel with a missing member decode gets no prior:
`run` stops before its first decode and names the calls to decode. The call's later excerpts are the test
cases. Arms: no hints, catalogue prior, oracle. A call whose turns do not map has nothing to decode, so a
channel never holds more calls than `calls` and `member_calls` of `hints-dev.json` list; the vault record
shows how many calls each channel size holds. A vault holds only the names that some member's decode spelled
right, so a requested page count above that is capped, and the run file records both sizes.

**Measures.** Error rate on hinted-term occurrences; error rate on other words; insertions of unspoken terms
over each vault's whole catalogue; windows that reach the generation limit, per language; per-region character
error rate where the region's language differs from the terms'; wrong-language share; main-window languages
(these must not change); continuation-window language changes (reported). The ordinary-word error rate adds
the words a decode inserts outside every mention to the other words' substitutions and deletions, over the
same outside-mention reference words. The net cost is, per case, the paired difference in those ordinary-word
errors plus five times the paired difference in missed mentions — the protocol's trade of five ordinary-word
errors per name fixed. `score` writes per-case rows and
per-arm summaries with Wilson intervals and paired differences against the no-hints arm. Where a check's
cases cluster by call, a call-clustered interval sits beside the case-level one: the mean over cases with a
cluster-robust (CR1) standard error and Student-t on calls - 1 degrees of freedom. With more than
one distractor seed the score averages each case's draws and reports the spread between them. It decides
nothing. A failed, skipped or missing decode keeps its own state in the rows and never counts as zero.

**Limits to read the numbers with.**

- CTranslate2 stops after half of `max_length` generated tokens whatever the prompt length, so the faster-whisper
  generation limit is that half. The ONNX limit is its decoding policy's `max_new_tokens`.
- The ONNX engine's windows follow the transcript, so the arms' windows differ. `score` counts a main window
  with no twin in the no-hints decode as `unmatched`, never as unchanged.
- A catalogue-layer case needs its call's earlier excerpts in the same run file. Shard a dispatch by whole
  calls; `hints.py run` records a `skip` for a later excerpt whose earlier ones did not run.
- A `hints-dev` or `hints-heldout` dispatch needs the members stage's run files of the same engine and model;
  they feed the channel priors only.
- `run --arms <name>...` decodes only the named term-layer arms — `none` always decodes in the same job — and
  skips the automatic layers, so a subset never waits on a members stage or `seed_runs`. `--resume` re-decodes
  every arm of a case that is incomplete in any selected arm, `none` included, so a case's arms always come
  from one runner.
- `run`, `pack` and `build` take `--only` selectors: case ids, call ids, and `kind:<kind>` for `term`,
  `member`, `language` and `noise` cases. `kind:language kind:noise` names the bilingual cases with terms in
  one language and the negative distractor cases on speech and noise.
- The faster-whisper arm takes `--device cpu|cuda` (cpu is the default); cuda is for the design's one GPU
  confirmation run. `hints.py terms --language <code> --text-file <file>` prints the term pick for a text —
  a dry check of the language rule for scripts without spaces that decodes nothing.
- `score` takes the run files of one engine, shards included. `pool` joins score files across shards and engines.
  Pool the `hints-dev` scores only: the members stage writes none.

**Run it.** Decoding runs on a GitHub-hosted runner, not on a local machine. Each engine takes two stages. The
job keeps one dispatch running and one pending, so start the next dispatch when the last one ends.

1. Members stage. List the call ids with
   `jq -r '(.calls + .member_calls) | keys[]' benchmarks/speech_languages/hints-dev.json`. Split them into
   dispatches of about six calls and run each:
   `gh workflow run heavy-media.yml --ref <branch> -f suite=speech-hints -f cases=hints-members -f engine=faster-whisper -f only="<call ids>"`
2. Note each dispatch's run id: `gh run list --workflow heavy-media.yml --limit 10`.
3. Term and catalogue stage. List the development call ids with `jq -r '.calls | keys[]' benchmarks/speech_languages/hints-dev.json`.
   Shard them by whole calls, and pass every members run id in `seed_runs`:
   `gh workflow run heavy-media.yml --ref <branch> -f suite=speech-hints -f cases=hints-dev -f engine=faster-whisper -f only="<call ids>" -f seed_runs="<run ids>"`

   A dispatch whose channels lack a member's decode, for example after a members dispatch stopped at its time
   limit, fails before its first decode and names the calls. Rerun the members stage for those calls.
   `-f distractor_seeds=<n>` decodes each distractor-bearing arm once per fixed draw; the score averages the
   draws per case and reports their spread.
4. Language and noise subset. The bilingual language cases and the negative distractor cases need no members
   stage — they hold no channel — and run in one dispatch:
   `gh workflow run heavy-media.yml --ref <branch> -f suite=speech-hints -f cases=hints-dev -f engine=faster-whisper -f only="kind:language kind:noise" -f distractor_seeds=<n>`
5. Repeat the stages with `-f engine=onnx` for the ONNX engine. Seeds of the other engine are refused.
6. Download each `hints-dev` `speech-hints-runs-*` artifact. It holds the pack report, the run file,
   `score-*.json` and `suite.json`.
7. Pool the shards: `.venv/bin/python -I benchmarks/speech_languages/hints.py pool --scores <score files> --out pooled.json`

   The command prints one line per engine, kind and arm, and refuses a case that two shards both hold.

A run of named arms alone needs no members stage, because `arms` decodes only those arms and skips the
automatic layers (the language priors, each channel's catalogue and the oracle). The scoped vocabulary over
every development term case:
`gh workflow run heavy-media.yml --ref <branch> -f suite=speech-hints -f cases=hints-dev -f engine=faster-whisper -f only="kind:term" -f arms="vocabulary-scoped"`

The held-out run follows the same steps with `cases=hints-heldout`: its members stage is that dispatch with
`-f members=true`, its run ids feed `seed_runs`, and its artifact names end `-members`. The job builds the
held-out cases only because `ci-hints.sh` passes the frozen protocol file to `build --set heldout
--heldout-protocol`; `build` refuses the list without it. Dispatch it once, when the protocol's gates are met.

To build and score locally, run `hints.py build --out <dir>` then `hints.py score --cases <dir> --runs <run files>
--out <score>`. `build` caches the corpus under `/tmp/speech-languages/earnings21`.

**Catalogue timing (task 2.5).** `cases=hints-timing` runs `scripts/measure-speech-hints-catalogue.py` as a mode of
the same job. It builds an invented vault of 5,000 Entity pages and a Records store collection of 100,000 rows
that declares a vocabulary. It times the catalogue's full build and one incremental update after each of three
changes (a page, a row, a note link), and it reports the longest hold of the write boundary in each phase against
the design's p99 bound of 0.5 s. A result file records, per update, whether it patched the catalogue or fell back to
a full build, and whether the change reached it.

## Known limits

- The FLEURS TSV has no speaker column. The harness cannot choose distinct speakers.
- A region's time is its utterance's duration, including any silence at its edges.
- On the sequential path a decoding window runs on VAD-concatenated audio and can hold two languages.
  Its single detection then covers both, which is a property of the arm.
- Whisper may write Chinese in a different script from the reference. That bias is the same for every arm, so paired differences still hold.
- `OracleIsolated` does not decode noise regions, so it emits no characters there by construction.
- `OracleRouting` shares the whole-file VAD and chunking with A0 and A1. Speech that VAD drops from a long file is lost
  in all three, and `OracleIsolated` can still recover it, because VAD runs on the short clip alone.
- The alignment table holds 4 bytes per pair of reference and hypothesis characters: about 100 MB at 5,000
  characters each way. It is meant for a case of minutes, not hours of audio.
- Wall seconds and GPU memory describe the machine that ran them.
