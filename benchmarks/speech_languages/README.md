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
| `run.py` | One script; `run.py --help` lists its subcommands |
| `recipes-dev.json` | 27 development cases (FLEURS `dev` split), four of them switching into languages the model detects with low confidence. Iterate against these |
| `recipes-heldout.json` | 32 held-out cases (FLEURS `test` split, language pairs that dev does not use, including one close pair, two switches into languages the model may detect with low confidence, and three long one-language recordings) |
| `recipes-mono-long.json` | 6 development cases of about ten minutes each, one language per case (category `monolingual_long`, FLEURS `dev` split, languages that held-out does not use). Build with `--out <root>/cases/mono-long` |
| `recipes-heldout-2.json` | 171 held-out cases for the second decision run (FLEURS `test` split, seed 20261207). Its `exclude` lists every sentence id the three earlier recipes and the language screen used; `spent_ids.py` regenerates the earlier recipes' part |
| `recipes-heldout-3.json` | 171 held-out cases for the third decision run (FLEURS `test` split, seed 20261209). Its `exclude` adds every sentence id `recipes-heldout-2.json` used |
| `gen_recipes_heldout.py` | Draws a held-out run's recipes (`heldout --run heldout-2` or `--run heldout-3`) and the language screen's recipe (`screen`) |
| `language_map.py` | The language map stand-in behind `run.py map`: units, screen, main language, runs and boundaries |
| `map_score.py` | The language map's kill parts and reports behind `run.py map-score` |
| `map-settings.json` | The map's settings grid, committed before any map ran |
| `map-parts.json` | The kill parts: which categories or case ids each part scores, its bar, and the report categories |
| `ecapa-labels.json` | The ECAPA language model, pinned by revision, and its labels that differ from Whisper's codes |
| `ascend.json` | The ASCEND test split, pinned by revision, and its labels as Whisper codes |
| `parakeet-languages.json` | The languages of Parakeet TDT 0.6B v3 (arm `PK`) from its model card, pinned by revision |

Python standard library, numpy and the checkout's own environment (faster-whisper, ctranslate2,
`huggingface_hub`). The language map's ECAPA screen also needs speechbrain, from the checkout's
`diarization` extra. Arm `PK` needs onnx-asr and onnxruntime, which the `media` extra installs at the
versions `uv.lock` pins. The harness adds no dependency. Nothing here ships in the wheel.

## Licences and data

- The speech is FLEURS (`google/fleurs`, CC BY 4.0; Conneau et al., 2022, arXiv:2205.12446), pinned at
  revision `70bb2e84b976b7e960aa89f1c648e09c59f894dd`. `build` downloads only the files a recipe needs,
  under `/tmp/speech-languages/fleurs/`. No audio is committed.
- The noise is generated from the recipe's seed.
- faster-whisper and the Whisper model weights are MIT licensed.
- The reference text is the FLEURS `transcription` column, which is source truth. The harness never takes
  an expected value from a model's output.
- ASCEND (`CAiRE/ASCEND`, CC BY-SA 4.0) is for development only and is never redistributed.
  `build-ascend` downloads it under `/tmp/speech-languages/ascend/`.
- The ECAPA language model (`speechbrain/lang-id-voxlingua107-ecapa`) is Apache-2.0 licensed.
- Keyed owner clips are private. They and the cases built from them stay outside the repository.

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
| `PK` | Parakeet TDT 0.6B v3 (int8) through onnx-asr on CPU. onnx-asr cuts the file at Silero's speech segments and transcribes each one. The model has no language token, so no segment has a language. It uses no product code. See "Parakeet probe" |
| `CP` | The whole file decoded once with the main truth language forced and every truth language in each window's prompt, main first. A one-language case gets its first close relative from `close_relatives.json` as one wrong extra language. Its segments carry the main language, so the score gives it no language metrics. Needs `--cases` and the batched path. See "Language-set prompt probe" |
| `CF` | The whole file decoded with the main truth language forced and no other language in the prompt: `CP`'s comparator. Needs `--cases` |

Every Whisper arm except `P` is a stand-in: it calls the product's own `_start_decoding` with the policy from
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

A `P` run file's `windows` entries carry the faster-whisper product's language instrumentation. `slices` is the
fixed-width detections already used by the language checks: one `[language, probability]` pair per slice of the
window's encoder output, including padding. `groups` is instrumentation only: consecutive voice-activity chunks
merged until each group holds at least the policy's `group_min_seconds` of speech (a short last group joins its
neighbour). Each group entry holds `start` and `end` in original file seconds, `speech_seconds`, `top5` as ordered
`[language, probability]` pairs, and `chosen_probability`, the probability that group's detection gave the window's
chosen language. Group detection reads only encoder-output frames covering the group's speech; CTranslate2 batches
rectangularly, so groups batch with other groups of exactly the same frame count. Neither the switch rule nor the
scoring reads `groups`. The shipped policy declares neither `slice_seconds` nor `group_min_seconds`, so both fields
are empty unless a run passes them through `decode_product`'s policy patch.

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

## Second held-out run

`protocol-heldout-2.md` freezes the second decision run: 171 fresh cases under
`recipes-heldout-2.json`, with every sentence id the earlier recipes spent listed
under `exclude` (`spent_ids.py` recomputes that list from the recipes and the FLEURS
TSVs — it never edits it by hand). The build refuses a case that uses an excluded id
and the manifest records the exclude count.

1. Build twice and compare manifests (section 4 item 5):

   `.venv/bin/python -I benchmarks/speech_languages/run.py build --recipes benchmarks/speech_languages/recipes-heldout-2.json --root <fleurs-root>`

2. Run the GPU half with the driver; it re-launches itself under a `systemd-run`
   user unit so a terminal restart cannot stop it, and resumes an incomplete run
   file once:

   `CASES=<cases> RECIPES=benchmarks/speech_languages/recipes-heldout-2.json FLEURS_ROOT=<fleurs-root> PY=<python> benchmarks/speech_languages/driver-heldout.sh <run-dir>`

   The GPU order is A0, A1, A1R, P, OracleRouting, then second draws A0-r2, A1-r2,
   A1R-r2, P-r2 — the chain arms and OracleIsolated do not run this time.

3. Dispatch the CPU half (S0-cpu and P-cpu; gate O does not run):

   `gh workflow run heavy-media.yml --ref <branch> -f suite=speech-cpu -f cases=heldout-2 -f threads=4`

4. Decide with the second protocol's rules:

   `.venv/bin/python -I benchmarks/speech_languages/run.py decide --protocol 2 --runs <run files> --out decision.json`

## Third held-out run

`protocol-heldout-3.md` keeps the second run's rules on a fresh set,
`recipes-heldout-3.json`, whose `exclude` also lists every sentence id the second
run used. The steps are the second run's, with the third set:

1. Build twice and compare manifests with `--recipes benchmarks/speech_languages/recipes-heldout-3.json`.
2. Run the GPU half with `RECIPES=benchmarks/speech_languages/recipes-heldout-3.json`; the driver then dispatches `cases=heldout-3`, or prints that dispatch.
3. Dispatch the CPU half with `-f cases=heldout-3`.
4. Decide with `run.py decide --protocol 2`, because the third protocol changes no gate.

## Language map probe

The probe asks whether a cheap language map can find each recording's languages before any text decode.
`run.py map` builds the map only and decodes no text. Three maps exist:

| Map | Screen | Names the main language and the runs |
|---|---|---|
| `W` | Whisper `detect_language` on each unit | Whisper probabilities pooled over the units |
| `EW` | ECAPA on CPU | One Whisper detection on up to 30 s of the main language, and one per run |
| `E` | ECAPA on CPU | ECAPA probabilities pooled over the units |

`map-settings.json` holds the settings grid. `map-parts.json` holds the kill parts and their bars.
Edit those files, not the code, to change a setting or a bar.

Development round 2 changed two admission rules. A short run can draw one language from the ECAPA screen and
another from Whisper's confirm clip; neither instrument then supports a second language. Map `EW` now admits a
run only when Whisper's language matches one of the run's ECAPA labels after the `ecapa-labels.json` map. Some
languages are one spoken language in several scripts, such as Hindi and Urdu, so speech alone cannot tell them
apart. `same-spoken.json` lists
such groups, each with its source. In all three maps, a run heard in the main language's group keeps the main
language. In map `EW`, an ECAPA label and a Whisper language of one group also agree. Each case record names the
main language's group in `main_spoken_group`, and each run records `screen_agrees` and `same_spoken_as_main`.

Development round 3 changed two things. The `-run5` settings need 5 s of speech before a run can change
language, so a short stretch that sounds like a related language stays in the main language. One naming clip can
also lean to either member of a same-spoken group. The main language of a group is therefore named from the
naming clip pooled with every run heard as a member of the group. `main_naming` records the clip's own reading in
`clip_top` and those runs in `group_runs`. Round 3 is read on `recipes-heldout-3.json`, which no round used.

Development round 4 changed two things. `same-spoken.json` gains the Serbo-Croatian group (bs, hr, sr) and the
Malay group (id, ms). The `-heard0.8` settings admit a run only when its heard language reaches probability 0.8
(`heard_floor`), so a close relative heard with middling confidence stays in the main language. Round 4 is read on
`recipes-heldout-4.json`, which no round used; `heldout-3` now counts as development. The map's recipe sets can be
split over two dispatches with the `map_sets` input, and the fresh set is scored alone into
`map-summary-heldout-4.json`.

1. Build every recipe file as built and trimmed. `--trim` keeps each utterance from its first to its last
   speech sample and joins them without a gap. Its join check fails the build when too many joins carry a
   product VAD cut; it then writes `join-check.json` and no manifest.

   `.venv/bin/python -I benchmarks/speech_languages/run.py build --recipes benchmarks/speech_languages/recipes-dev.json --trim`

2. Run a map over a case directory. `--setting` takes one or more grid names; several names share one
   process's model readings, and each setting is charged as if it ran alone. Name every setting of the grid.
   `--scored` keeps the cases a kill part scores. `--resume` continues an interrupted run.

   `.venv/bin/python -I benchmarks/speech_languages/run.py map --map W --setting max6-floor0.05 max10-floor0.05 --cases /tmp/speech-languages/fleurs/cases/dev-trim --device cuda --scored --out '/tmp/speech-languages/map-runs/dev-trim-{map}-{setting}-{device}.jsonl'`

3. Time the GPU class on the heldout-2 build as built, every case, with `--a0-peak`. After each map, the
   same process runs one A0 decode and records its GPU peak.
4. Build the ASCEND test split with `run.py build-ascend` and map it like any build.
5. Build keyed owner clips with `run.py build-keyed --clips <private dir> --out <private dir>`. Each clip
   `<name>.<audio ext>` has a key file `<name>.key.txt`, one line per sentence:
   `<start in s or m:ss> <Whisper language code> <what was said>`. The command refuses a path inside the repository.
6. Score every map file with its case builds. `--baseline` takes the class's baseline run files: the A0
   run on the heldout-2 build for the GPU class, S0-cpu for the CPU class.

   `.venv/bin/python -I benchmarks/speech_languages/run.py map-score --cases <every case dir> --runs <map files> --baseline <A0 run file> --out map-summary.json`

`map-summary.json` holds one group per device class, map and setting. Each group has one row per kill
part, with its state (pass, fail, incomplete or untested) and failing case ids, and the reports that do
not gate: boundary error on trimmed switches, the rapid and sustained categories, ASCEND by length, and
the detection passes a one-language map saves. Its verdict names, per class, the maps and settings that
pass. Part 5 reads untested until keyed clips are mapped.

Each map run file starts with a `map-run` header: map, setting, its parameters, device, threads, model
revisions, product VAD settings, `repo_head`, the sha256 of `same-spoken.json` and the case manifest's sha256.
Then one record per case
follows: its units with the screen's top five, the main language, the runs with pooled probabilities and
admission, the boundaries, the language timeline, the passes per instrument and the seconds per phase.

The CPU class runs on CI. The dispatch builds the dev, mono-long, heldout, heldout-2 and heldout-3 recipes as
built and trimmed, then runs maps `EW` and `E` over the scored subset and the heldout-2 CPU scope. With
`map_baseline=rerun` it also runs S0-cpu on that scope. `map-summary-heldout-3.json` scores the heldout-3
builds alone. The artifact is `speech-map-runs`.

`gh workflow run heavy-media.yml --ref <branch> -f suite=speech-cpu -f cases=map -f maps="EW E" -f map_baseline=rerun`

`-f only="<case ids>"` splits the work over several dispatches; `map-score` then reads their files together.

## Parakeet probe

The probe asks whether a recogniser with no language token transcribes recordings in its languages as well
as Whisper. Arm `PK` decodes with Parakeet TDT 0.6B v3. Its segments carry no language, so the score gives
`PK` no wrong-language share, no switch metrics and no capture check. Each of them reads as not applicable,
never as 0.

`parakeet-languages.json` holds the model's languages. `--within <file>` on `run` and `score` keeps the
cases whose every truth speech language is in the file's `languages`. A case without speech is left out.
`--one-language` keeps the cases with one truth speech language. Edit the file, not the code, to change the set.

1. Make a stand-in copy (see "Stand-in arms"). `PK`, `A0` and `OracleIsolated` all run from it.
2. Run `PK` on a build's in-set cases:

   `.venv/bin/python -I /tmp/speech-languages/standin/benchmarks/speech_languages/run.py run --arm PK --cases /tmp/speech-languages/fleurs/cases/heldout-2 --device cpu --threads 4 --within benchmarks/speech_languages/parakeet-languages.json --out /tmp/speech-languages/parakeet/heldout-2-PK.jsonl`

3. Run `A0` and `OracleIsolated` with the same flags and `--force-sequential`, labelled `S0-cpu` and
   `OracleIsolated-cpu`. The base code's policy has no CPU batch size, so the run header fails without it.
4. Score the three runs with the same selection:

   `.venv/bin/python -I benchmarks/speech_languages/run.py score --cases /tmp/speech-languages/fleurs/cases/heldout-2 --runs heldout-2-PK.jsonl heldout-2-S0-cpu.jsonl heldout-2-OracleIsolated-cpu.jsonl --within benchmarks/speech_languages/parakeet-languages.json --pair PK:S0-cpu PK:OracleIsolated-cpu --out heldout-2-score.json`

Expected result: the score tables show CER and passage CER per category for each arm. The pair
`PK - S0-cpu` gives the one-language comparison in the `monolingual` rows. The pair `PK - OracleIsolated-cpu`
gives the passage comparison.

The CI dispatch runs six jobs in parallel, one for each build form and baseline. The forms are the
heldout-2 build as built, the heldout-2 build trimmed, and the dev and mono-long builds on their
one-language cases only. The baselines are `A0` and `OracleIsolated`. Each job runs `PK` on its builds
first, then its baseline with `--force-sequential`, and scores a build after each arm. `BUDGET_MINUTES`
stops a running arm before the job timeout, and the score then reads the records it wrote. The artifacts
are `speech-parakeet-<part>`, each with `<build>-score.json`, `<build>-score.md` and the run files.

`gh workflow run heavy-media.yml --ref <branch> -f suite=speech-cpu -f cases=parakeet`

## Language-set prompt probe

Direction C gives Whisper's decoder the recording's language set: `<|startoftranscript|><|et|><|en|><|transcribe|>`
in place of one language token. Arm `CP` measures its ceiling, because it reads the language set from the truth.
`with_prompt_languages` makes the change through faster-whisper's `sot_sequence` property, so the library builds
every window's prompt and word alignment from the set.

The probe kills direction C when any of these holds on heldout-2:

1. The upper end of the 95% interval of `CP - OracleIsolated` passage CER on minority cases exceeds 0.10.
2. `CP` mean CER on rapid cases is not below the window candidate's.
3. A one-language case loses more than 0.5 CER points in `CP - CF`.

`CP` and `CF` are stand-in arms. Run them on the GPU:

`.venv/bin/python -I benchmarks/speech_languages/run.py run --arm CP --cases /tmp/speech-languages/fleurs/cases/heldout-2 --device cuda --out heldout-2-CP.jsonl`

Score them against `OracleIsolated` and `CF`:

`.venv/bin/python -I benchmarks/speech_languages/run.py score --cases /tmp/speech-languages/fleurs/cases/heldout-2 --runs heldout-2-CP.jsonl heldout-2-OracleIsolated.jsonl heldout-2-CF.jsonl --pair CP:OracleIsolated CP:CF --out heldout-2-C-summary.json`

## Metrics

The text normalisation is the same for every language: Unicode NFKC, casefold, drop every character whose
category starts with `P` or `S`, collapse whitespace.

| Metric | Definition |
|---|---|
| CER, WER | Levenshtein distance over characters or words between the case's whole transcript and its whole reference. The transcript is every segment's text in time order, whatever the segment overlaps. The reference is every speech region's text in order, joined by a space. Noise regions have no reference, so text emitted in them counts as insertions. A case's CER is its edits over the reference's characters, so a segment that spans two utterances costs nothing |
| per-region CER, WER | The same alignment, each edit given to one region. A substitution or a deletion goes to the region of the reference item it touches. An insertion goes to the region of the next reference item, and the last region takes the ones after the end. A region owns the space that follows it, so `ref_chars` counts it. `char_ops` splits a region's edits into `sub`, `del` and `ins`. An edit next to identical characters can land on either neighbouring region, so read a single region's figure as indicative. The case figures are exact |
| passage CER | The per-region character edits of the regions outside the case's host language, over their reference characters. The host language has the most speech time; on a tie, the one heard first. Unknown, not 0, for a case in one language |
| wrong-language share | Share of a speech region's time that segments of another language overlap. An A0 segment takes the file language. Not applicable, not 0, for an arm that names no segment language (`PK`) |
| switch error (s) | For each true switch, the distance from the gap between the two utterances to the nearest predicted boundary into the new language. 0 inside the gap. Unknown, not 0, when the arm never labels that language (`switch_found_rate` shows how often) |
| repetitions | Consecutive segments with the same normalised text |
| high compression | Segments whose text has a zlib compression ratio above 2.4 |
| noise chars | Characters of the segments that overlap a noise region more than any other region. A long segment that runs from the noise into the next utterance counts whole |
| gap chars | Characters of the segments that overlap no region |

The summary holds each metric per case, per category and for all cases, and the paired difference
between arms with a bootstrap 95% interval over cases (seed 20261205, 10,000 resamples). An interval that
contains zero means no measured change. Each difference also carries `protocol_interval`, the protocol's
per-category interval: Student-t under 20 cases, the same bootstrap from 20. A failed or missing case stays in the denominator and shows in `n_failed`.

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
