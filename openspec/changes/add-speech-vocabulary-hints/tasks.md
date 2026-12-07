## 1. Vocabularies and declarations

- [ ] 1.1 `structured_collections`: parse and validate the `speech_hints` manifest key (`term` a string field; `match` through the `claims.match` parser and evaluator, imported, not copied); `add_record`'s `new_collection` accepts the declaration; every Records write path to a declared vocabulary (add, edit, bulk rows) refuses a term that fails the speech term validator; the collection inventory shows the declaration and its `match`
- [ ] 1.2 One speech term validator (1 to 64 characters, one line, NFC) and the per-recording term limit, once in media policy outside the engine blocks
- [ ] 1.3 Sidecar `speech_hints` declaration, kept across reprocess and new bytes like `speech_tracks`

## 2. Request, upload and claim

- [ ] 2.1 `process_media` `hints` on `process` and `reprocess`, and `hints` on the upload file handle, on MCP, REST and CLI, with the refusals of the command-surface spec; regenerate tool schemas and the skill chain
- [ ] 2.2 The serving process rebuilds a vocabulary snapshot in its state root at start and whenever any collection's version changes (row write, manifest edit, rename, delete, hand edit); the builder skips invalid term rows and counts them; the media status shows the count with the vocabulary's title
- [ ] 2.3 The worker re-reads the snapshot before a claim when its digest changed, and resolves and ranks the terms from the sidecar declaration and the snapshot, evaluating each `match` against the sidecar frontmatter
- [ ] 2.4 The `process_media` and upload replies say when the configured speech engine applies no hints (budget 0 or unsupported)
- [ ] 2.5 The snapshot becomes a name catalogue: vocabulary terms, Entity titles and aliases, and the channel prior (Entities linked by notes compiled from earlier Sources of the same family tag or project), each passing the disclosure rule against the recording (withheld names counted in `asr_hints_withheld`); `name_mentions: skip` left out; incremental rebuild on collection, Entity page or alias, note link and disclosure policy changes, full rebuild at start; whole-file publication with a digest so a worker keeps the previous catalogue until the new one is complete; build and update times measured at 5,000 Entities and 100,000 rows on a GitHub-hosted runner
- [x] 2.6 One on/off value per candidate layer in `speech.hints.layers` (recording terms, `match`-scoped vocabularies, the channel prior, unscoped vocabularies — each vocabulary kind a separate layer), each on by default; claim-time resolution and the catalogue skip an off layer so packing never sees its terms and none of its names counts as withheld; `asr_hints_layers_off` records the layers a decode ran without; a reply to a call that used an off layer notes the written value is kept and which route still works; the media skill says how to read that note
- [x] 2.7 The channel prior ships off (`speech.hints.layers.channel: false`, hints policy revision bumped): the recording's terms and both vocabulary kinds stay on; the held-out run reports the channel prior without gating it; a later evaluation on recordings whose names recur decides switching it on

## 3. Engines

- [x] 3.1 One shared function packs whole terms into a token budget with a given encoder; `speech.hints.max_tokens` per engine policy, refused at load when it leaves fewer than 224 tokens to generate
- [x] 3.2 faster-whisper: `hotwords` on the batched options, the out-of-memory sequential options and the tail continuation
- [x] 3.3 ONNX: hint tokens before the start token; the upstream tokenizer file in the shared artifact and a new digest; `tokenizers` in the `media-cpu` extra; the hints digest in the resume identity; `unsupported` with the old artifact. Ships with hints off (`decoding.hints.max_tokens: 0`) until a corrected decoder: the upstream int8 decoder's cache branch drops speech under a prompt
- [x] 3.4 mlx-whisper: `unsupported`
- [ ] 3.5 (deferred to its own change, design decision 9) the targeted second decode

## 4. Facts and guidance

- [x] 4.1 `asr_hints` (each term with its source and page or collection), `asr_hints_dropped`, `asr_hints_withheld`, `asr_hints_state`, `asr_hints_vocabulary` as extraction facts, moved to the prior page on reprocess; the compile proposal shows the applied terms and their sources
- [x] 4.2 The media workflow skill: find an existing vocabulary in the collection inventory; add a misheard name to it (creating one on first use, scoped by a family tag where it fits; many terms through the bulk row path) or to the recording's hints; say when hints are off on the engine; find transcripts that hold the misheard form with a lexical search; reprocess them; keep the scaffold generic
- [x] 4.3 A user note

## 5. Proof

- [x] 5.1 Real-library test: the three-language fixture on the batched path gives the same main-window languages with and without hints
- [ ] 5.2 Worker tests: ranking and scoping, a term added while jobs wait, the persisted declaration, an unreadable snapshot, budget 0; withholding: a name whose Entity page, vocabulary row or linking note has other readers than the recording enters no prompt and is counted, including after the page moves into a restricted scope
- [ ] 5.3 Real-model check on the subscription: an agent that hears a user correct a misheard name adds it to a vocabulary and reprocesses the affected recordings, on a few scenarios, pass^k
- [ ] 5.4 Evaluation harness: a hints dimension in `benchmarks/speech_languages/run.py` for both engines, term cases from Earnings-21 excerpts (and Earnings-22 only if its files carry entity tags) around name tags only (organisation, product, person, place), development and held-out sets split by call, and a `workflow_dispatch` input in `.github/workflows/heavy-media.yml`
- [ ] 5.4a Automatic-layer cases: synthetic vaults of 100, 1,000 and 5,000 Entity pages from Earnings-21 name tags; channels of 1, 5 and 20 calls; channel prior from notes that link only the names a no-hints decode spelled right (the test call's earlier excerpts, each other channel member's own turns); bilingual cases with a prior in one language; arms none, catalogue prior, oracle; insertions over the whole catalogue; true names the prior missed, per engine
- [ ] 5.5 Write the held-out protocol and its gates from development results, before any held-out case is built
- [ ] 5.6 Run the held-out decision run per engine and record it in the eval-runs collection
