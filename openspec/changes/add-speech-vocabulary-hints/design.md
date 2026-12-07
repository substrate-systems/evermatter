## Context

The speech stage decodes each window of a recording with Whisper, on one of three engines: faster-whisper (local GPU or CPU, `large-v3`), an ONNX build of Whisper (Cloud, CPU, int8 `large-v3-turbo`) and mlx-whisper (Apple silicon). Whisper's decoder can take a text prompt before its start token. Text there conditions the decode: a name that appears in the prompt is more likely to be written the same way.

faster-whisper offers two prompt inputs. `initial_prompt` behaves differently on its two paths: the batched path puts it in every window, and the sequential path keeps it for the first window only when `condition_on_previous_text` is off, as the product sets it. `hotwords` reaches every window on both paths. Both are cut to `max_length // 2 - 1` tokens from the start, which can cut a term in half. The ONNX engine runs a decode loop that the product owns; its shared artifact ships the vocabulary file but not the merges, so it cannot yet encode text. mlx-whisper takes only `initial_prompt`, and its loop replaces the prompt in every window.

Whisper's text context holds 448 tokens. The ONNX policy caps generation at 224 tokens; faster-whisper sets no cap, so its generation room is 448 minus the prompt. A Whisper term with its separator takes about four tokens, so a budget of 220 tokens holds about 50 terms.

Language detection runs on the encoder output alone, before any prompt: in faster-whisper's batched and sequential paths, in the ONNX engine (it decodes from the start token only) and in the language check of `check_languages`. Hints therefore cannot change which language a main window is detected in. A continuation window (the batched path's tail resume, the ONNX loop and the sequential path) starts at a decoded timestamp, so hints can move where it starts.

Every media sidecar carries family tags from its preserve scope and category (`tags: [label, scope, category]`). The worker already reads the sidecar's language, diarization and track pins when it claims a job. In store mode the media child cannot commit to the store; the serving process commits for it.

## Goals / Non-Goals

**Goals:**

- Hints are automatic: with no list and no request, a recording decodes with the names the vault already knows that are likely in it. Nobody has to think about hints.
- A person or agent can still name the terms to expect for one recording, for a channel of recordings or for every recording, each in one call, including at upload.
- A vocabulary of any size stays usable when it is scoped to a channel. An unscoped vocabulary contributes only what the token budget holds, and the sidecar says how many terms did not fit.
- The sidecar says which terms were applied and why none were.
- Hints never move a main window's language and never translate.
- With no applicable term, the decode is unchanged.

**Non-Goals:**

- Rewriting transcripts after decoding (find-and-replace lists or a language model pass).
- Biasing the decoder's logits or a trie of terms. CTranslate2, which runs faster-whisper, has no logits hook.
- A search of the vault with the decoded text as the query. The query is the misheard text itself, so it finds the right name only through context, and a whole re-decode with every retrieved name behaves like the distractor arm of decision 7.
- Near-miss string matching as the decider. A misheard name and its true spelling can score lower than a common decoy (for example `gunyear` against `gungnir` and `gunner`), so a match only flags a window; the decoder decides.
- Hints on mlx-whisper.

## Decisions

### 1. Hints live as user data in two places

- **Per recording.** The sidecar holds a `speech_hints` declaration: the terms, in the order given. It works like `speech_tracks`: a declaration, not an extraction fact, so it survives a reprocess and new bytes. A request with `hints` replaces it, `hints: []` clears it, and an omitted `hints` keeps it, with the same precedence as a requested language. `process_media` and the upload `FileHandle` both take `hints`, so a new upload decodes once with its terms.
- **Vocabularies.** A Records collection whose manifest declares `speech_hints: {term: <field>}` is a speech vocabulary; its rows are terms. An optional `match` takes the `claims.match` predicate (type, category, project, tags), parsed and evaluated by the same code, against the recording's sidecar frontmatter. A vocabulary without `match` applies to every recording. `match: {tags: [<family tag>]}` scopes a vocabulary to a channel with no tagging by the person, because every sidecar carries its family tags.
- Code finds a vocabulary by its declaration, never by its title: a collection's title belongs to the person, and a lookup by title would branch on an entry key.
- **First use creates the vocabulary.** `add_record`'s `new_collection` accepts a `speech_hints` declaration, so the call that adds the first term also creates and declares the vocabulary. No scaffold collection and no vault upgrade are needed.
- **Agents can find a vocabulary.** The Records collection inventory shows a collection's `speech_hints` declaration and its `match`, so an agent adds to the existing vocabulary instead of creating a second one. Many terms go in through the existing bulk row path in one call.

Rejected: a `_Schema` YAML file (no agent operation edits one term; a whole-file rewrite loses concurrent edits and per-term provenance); `memory_settings` (a closed catalogue of choices, not a list); the vocabulary registry (it holds category sets that code branches on; terms are instance data); entity pages as the vocabulary (no call lists or removes flagged pages, and not every term is an entity); a scaffold collection plus a vault upgrade (no upgrade path adds collections today; first use is simpler).

### 2. The worker resolves the terms when it claims the job

- The worker reads the sidecar's `speech_hints` when it claims a job, as it reads the language and track pins.
- The serving process keeps a snapshot of the declared vocabularies (terms, `match`, collection ids and versions) in its state root. It rebuilds the snapshot whenever any collection's version changes: a row write, a manifest edit that adds or removes a declaration or a `match`, a rename, a delete, or a hand edit that the vault picks up. A trigger on vocabulary writes alone would miss a manifest change and leave stale terms with no visible sign.
- Before each claim the worker reads the snapshot again if its digest changed, evaluates each `match` against the sidecar frontmatter it already holds, and ranks the terms.

A term added while an import is being transcribed reaches every job claimed after the write. The job row gains no column, and no enqueue site changes.

### 3. Rank, then pack whole terms per engine

- Candidate order: the recording's own terms in declared order; then terms from vocabularies whose `match` holds; then terms from vocabularies without `match`. Within a vocabulary, the newest row comes first.
- One validator checks a term (1 to 64 characters, one line, NFC). `process_media`, the upload handle and every Records write path to a declared vocabulary (add, edit and bulk rows) refuse an invalid term through it.
- Rows that reach a vocabulary another way (a hand edit, an import, a manifest that declares an existing collection) can still be invalid. The snapshot builder skips them and counts them, and the media status shows the count with the vocabulary's title.
- Duplicates are dropped ignoring case.
- Each engine packs whole terms, in order, into `speech.hints.max_tokens` of its own policy, with its own tokenizer, through one shared function. faster-whisper's own cut then never fires.
- Policy load refuses a budget that leaves the decoder fewer than 224 tokens to generate, on both engines. This keeps faster-whisper's generation room at the ONNX cap.
- The per-recording term limit is a property of the request and lives once in media policy, outside the engine blocks.

### 4. Per engine

- **faster-whisper:** the packed terms go to `hotwords`, on the batched options, on the sequential options used after an out-of-memory fallback, and through the tail continuation. `initial_prompt` stays unused: it behaves differently on the two paths and would share the same budget.
- **ONNX:** the prompt becomes the previous-text token, the hint tokens, then the start, language and task tokens. The shared artifact adds the model's upstream tokenizer file, read with the `tokenizers` library, which the `media-cpu` extra gains. The resume record's identity includes the hints digest. A cell with the old artifact records `unsupported` and decodes as before. **Shipped off:** `decoding.hints.max_tokens` is 0 because the pinned upstream int8 decoder's cache branch drops speech under a prompt — its KV-cache step returns logits that differ from a full recompute — so hint terms wait for a corrected decoder, the decode is the one without hints and the sidecar records `disabled`.
- **mlx-whisper:** records `unsupported`.
- **An engine that applies no hints says so first.** When the configured speech engine has a budget of 0 or cannot take hints, the `process_media` and upload replies say that hints are off on that engine, and the media skill tells the agent not to promise a fix.

### 5. The sidecar records what was used

Extraction facts, which move to the prior page with the old text on a reprocess:

- `asr_hints`: the applied terms, in order;
- `asr_hints_dropped`: how many candidates did not fit;
- `asr_hints_withheld`: how many catalogue names were withheld because other people read their pages (decision 8);
- `asr_hints_state`: `applied`, `none` (no term applies to this recording), `disabled` (budget 0), `unsupported` (engine or artifact) or `vocabulary_unreadable` (the snapshot could not be read; decoding went on with the recording's own terms);
- `asr_hints_vocabulary`: a digest of the vocabulary versions read;
- `asr_hints_layers_off`: the candidate layers the hints policy had switched off for the decode (decision 8).

A snapshot that cannot be read does not stop transcription: the transcript is still worth having, and the state names the fault.

### 6. Hints stay safe on multilingual recordings

- On the batched path, main windows and their detected languages are the same with and without hints.
- Continuation windows can start elsewhere, and so can their languages. The evaluation reports how often they differ.
- A term in one language can pull the decoded text of a window in another language toward it. The terms go in as a bare list, never as sentences. The evaluation measures per-region CER on regions whose language differs from the terms.
- If the language gate fails, the next step is terms tagged with a language and filtered per window, which needs a decode hook on faster-whisper. It is built only on that evidence.

### 7. The evaluation decides per engine

A `workflow_dispatch` input of `.github/workflows/heavy-media.yml` runs the evaluation on a GitHub-hosted CPU runner, with keys from corpus transcripts.

- **Term cases:** whole speaker turns of 20 to 90 seconds from the Earnings-21 corpus that hold at least one tagged name: organisation, product, person and place names, the failure the feature targets. The corpus's transcripts carry no token timestamps, so the cut follows speaker turns. A call's diarization turns map to its transcript's speaker runs in order, and the call is used only when the turn counts and the speakers agree. The transcript gives each excerpt's reference text and true terms; no model aligns, cuts or keys a case. Earnings-22 carries number tags only, so it is not used. Number, money, date and percent tags are left out, so number formatting does not swamp the score. Distractors are names from other calls, drawn with a fixed seed. Development and held-out sets split by call, so one company's names never sit in both.
- **Language cases:** the bilingual cases of `benchmarks/speech_languages`, with terms in one of the two languages.
- **Negative cases:** a full budget of distractors on speech and on noise.
- **Arms**, in the product's own order:
  - no hints;
  - true terms as the recording's hints (the gain when the term reaches the prompt);
  - true terms followed by distractors up to the budget (the gain inside a full prompt);
  - distractors only, up to the budget (the harm).
  How many true terms survive packing follows from the order and the tokenizer, without a decode.
- **Measures:** error rate on hinted-term occurrences, error rate on other words, insertions of unspoken terms, windows that reach the generation limit per language, per-region CER on regions whose language differs from the terms, wrong-language share, main-window languages (must not change) and continuation-window language changes (reported).
- **Engines:** faster-whisper at the product's CPU configuration and the ONNX engine, each gated on its own. An engine that fails ships with a budget of 0. A candidate layer that fails its gate ships with `speech.hints.layers.<layer>: false` — that layer alone, the others stay on (decision 8). The channel prior ships off ahead of the gates: the held-out run reports it without gating it, and a later evaluation on recordings whose names recur decides switching it on. The product's GPU configuration gets one confirmation run on a local GPU, admitted and at idle priority.
- **Draws:** one per arm. The batched path decodes at the first temperature only, and the ONNX engine seeds its sampler from the window position, so both are deterministic.
- **The automatic layer:** synthetic vaults of 100, 1,000 and 5,000 Entity pages built from the Earnings-21 name tags of the calls whose speaker turns map. Calls are grouped into channels of 1, 5 and 20 calls, so the prior must rank names from other calls of the same channel within the budget; a channel holds only calls whose turns can be decoded, so the largest holds all of them. The channel prior comes from notes that link only the names a no-hints decode spelled right, as a compiling agent would: for the call under test, its earlier excerpts; for every other call of the channel, its own name-holding turns, never its true names. The call's later excerpts are the test cases. Bilingual cases from `benchmarks/speech_languages` get a channel prior in one of their languages. Arms: no hints, catalogue prior, and the oracle. Insertions are counted over the whole catalogue. The run also reports how many true names the prior missed, which decides whether the deferred second decode (decision 9) is worth building. With the channel prior shipped off, the run reports its insertion and language results without gating them; the later recurring-names evaluation decides switching the layer on.
- **Sets:** development and held-out sets of about one hour of audio each. A protocol fixes the gates from development results before any held-out case is built.

### 8. The vault's names are hints by default

The serving process extends the vocabulary snapshot of decision 2 into a name catalogue:

- vocabulary terms;
- Entity titles and aliases;
- a channel prior: the Entities that notes compiled from earlier Sources of the same family tag or project link, ranked by how many distinct notes link them, newest first.

Each name carries its page's disclosure class, and an Entity marked `name_mentions: skip` is left out. Every candidate, from every source (the recording's terms excepted), passes the `transcript_links` disclosure rule against the recording before it enters a prompt: a name whose page, vocabulary row or linking note has other readers than the recording is withheld, and the sidecar counts the withheld names (`asr_hints_withheld`), so a vault whose Entities and recordings have different readers shows why no name applied. The serving process rebuilds the affected part of the catalogue whenever a collection, an Entity page or alias, a `name_mentions` setting, a note's links or the vault's disclosure policy changes, not only on collection versions; a full rebuild runs at start. **Load target.** The catalogue holds for a vault of 5,000 Entity pages and the Records load target's 100,000-row store collection on one personal service. The full build runs once at start, in the background, outside every request; an incremental update touches only the changed page, row or note and the channel counts it feeds. Neither holds the write boundary longer than the Records bound for a single hold (p99 at most 0.5 s). The serving process writes each new catalogue as a whole file with a new digest, and a worker keeps using the previous catalogue until the new one is complete, so a rebuild never delays a claim. The evaluation measures the full build and one incremental update at that size on a GitHub-hosted runner. A store vocabulary whose collection is above the store's read bound is marked `unreadable` in the catalogue and keeps its last published terms, so a refused read removes no name that already reaches prompts.

Candidate order for the first decode becomes: the recording's own terms, matching vocabularies, the channel prior, vocabularies without `match`. An Entity reaches the prompt only through the channel prior, as its title: a vault's Entities outnumber the budget many times over, and a name that no note of the channel links has no signal that it belongs to this recording, so adding it is the distractor arm of decision 7. Aliases stay in the catalogue for `name_mentions`, which finds a name the transcript already spells. A recurring name therefore reaches the first decode at no extra cost, and an Entity created while compiling one recording reaches the next recording of that channel once a note links it.

Each layer ships one on/off value in the hints policy (`speech.hints.layers.<layer>`), because the evaluation decides each layer separately and a layer that fails must go off alone. The recording's terms and both vocabulary kinds ship on; the channel prior ships off until the later evaluation of decision 7 on recordings whose names recur shows it pays. The layer list is the candidate order above — `recording`, `vocabulary_scoped`, `channel`, `vocabulary_unscoped` — with the vocabulary split in two kinds: a `match` scopes one to some recordings and the other reaches every recording, and the two carry different risks, so a failure of one kind switches that kind off alone. Claim-time resolution and the catalogue skip a layer that is off, so packing never sees its terms and none of its names counts as withheld. The sidecar records the layers a decode ran without in `asr_hints_layers_off`, and a reply to a call that used an off layer says the written value is kept and which route still works, through the same reply-note mechanism as the engine's own hints-off note.

### 9. Deferred: a targeted second decode

A second decode of the windows where a catalogue name looks missing is the route past what the first decode's prompt holds. It is not part of this change. It ships later, as its own change behind its own gate, and only when this change's evaluation shows names that the prior misses. That change must meet four constraints that this design found:

- It accepts only a swap at a flagged near-match span, rejects a name that appears with nothing removed, and never flags a window on a low `avg_logprob` alone. A decoder with the name in its prompt writes the name over a real "gunner", so "adds a name" alone is what an insertion looks like.
- On ONNX it needs the whole first-decode text before it picks names, and it must say whether the next seek follows the first decode or the kept one.
- On faster-whisper it must decode in the window's chosen language outside the hooked pipeline, because the pipeline's forward call detects the language again.
- Its cost gate reads the per-recording 95th percentile, because poor audio flags many windows.

### 10. Provenance per term

`asr_hints` records each applied term with its source (`recording`, `vocabulary_scoped`, `vocabulary_unscoped` or `channel`; a `channel` term names its Entity page) and the page or collection it came from. The compile proposal shows the applied terms and their sources, so the compiling agent knows which names the decoder was told to expect. When a name is still wrong, the agent fixes the Entity title or alias and links it from the note; explicit lists remain for names that have no page.

### 11. Revert safety

`speech.hints.max_tokens: 0` turns hints off on an engine with a policy-data release and no code change; the sidecar then records `disabled`. Each candidate layer also switches off alone (`speech.hints.layers.<layer>: false`), so a layer that fails its evaluation gate ships off without a code change. Removing a vocabulary row takes effect at the next claim; a reprocess applies it to an existing transcript.

## Risks / Trade-offs

- [Unspoken terms written into silence or noise] → the batched path has no no-speech skip; the negative cases gate insertions.
- [A long prompt shortens the decode of dense windows] → policy load keeps 224 generation tokens; the generation-limit measure is read per language.
- [An unscoped vocabulary larger than the budget] → only its newest terms apply; `asr_hints_dropped` shows the loss, and the guidance tells agents to scope.
- [Old ONNX artifact on a cell] → records `unsupported`, decodes as before.
- [A vocabulary edit does not reprocess old recordings] → the guidance has the agent find transcripts that hold the misheard form with a lexical search and reprocess them.

## Migration Plan

1. Land after `transcribe-languages-per-window-by-default` and its held-out decision run. Both change the speech decode; with no term this change decodes the same.
2. Publish the ONNX artifact with the tokenizer file before the release that reads it.
3. Rollback: set `max_tokens` to 0 in a release, or revert the release. Sidecar facts written by this change stay readable as unknown fields.
