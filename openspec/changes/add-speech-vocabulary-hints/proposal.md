## Why

The speech stage misspells the names that matter most to a person: products, brands, places and people that are rare in general speech. Whisper writes such a name as common words that sound alike, or as a word that changes the meaning. Nothing lets a person or an agent tell the transcriber which names to expect. A wrong name then spreads into the notes compiled from the transcript, and a search for the right name does not find the recording.

The fix has to scale. A person can hold thousands of such terms, but Whisper's decoder prompt holds a few hundred tokens. The fix also has to leave per-window language detection intact: a hint in one language must not pull the speech of another language into it.

## What Changes

- **Automatic by default.** With no list and no request, a recording decodes with the names the vault already knows for it: vocabulary terms, and the Entities that notes from the same channel or project link. Other Entities stay out of the prompt. The names go into the one decode that runs anyway, so this costs no extra transcription. A name whose page other people cannot read never enters a prompt. Nobody has to maintain a list; an Entity created while compiling one recording helps the next recording of that channel.
- **Per-recording hints.** `process_media` accepts `hints` on `process` and `reprocess`, and an upload's file handle accepts `hints`, so a new upload decodes once with its terms. The sidecar keeps them as a declaration, so a later reprocess keeps them, the way it keeps a requested language. `hints: []` clears them.
- **Vocabularies in Records.** A Records collection whose manifest declares `speech_hints` is a speech vocabulary. Agents add, list and remove terms with the existing Records tools, on a local vault and on Cloud; the collection inventory shows which collections are vocabularies, and the call that adds the first term can create and declare one. A vocabulary without `match` applies to every recording. A vocabulary with a `match` applies only to recordings whose sidecar matches it, by the predicate that `claims.match` uses (type, category, project, tags). Every sidecar carries its family tags, so a vocabulary can follow a channel with no tagging by the person.
- **Resolved when the job runs.** The worker reads the recording's terms from the sidecar and the vocabularies from a snapshot that the serving process keeps current, so a term added during an import reaches the rest of that import.
- **Bounded, ranked prompt.** The worker ranks the recording's own terms first, then matching vocabularies, then the channel prior, then vocabularies without `match`. Each engine packs whole terms into a token budget from policy data, with its own tokenizer, and never cuts a term. The budget always leaves the decoder room to generate.
- **One term rule.** One validator refuses an invalid term on `process_media`, on the upload handle and on every Records write to a vocabulary. Rows that arrive another way are skipped and counted where the person can see them.
- **Per engine.** faster-whisper takes the terms through its `hotwords` option on every decoding path. The ONNX engine puts them in the decoder prompt before the start token; this needs the model's tokenizer file in the shared artifact. mlx-whisper records that it applied no hints.
- **The sidecar says what was used.** `asr_hints` lists the applied terms with where each came from, and `asr_hints_dropped` counts the terms that did not fit. The compile proposal shows them, and `asr_hints_withheld` counts the names withheld because other people read their pages. `asr_hints_state` says `applied`, `none`, `disabled`, `unsupported` or `vocabulary_unreadable`. `asr_hints_vocabulary` holds a digest of the vocabularies read. With no applicable term, decoding is the same as today.
- **Agent guidance.** The media skill tells the agent to add a misheard name to a vocabulary or to the recording's hints, to find transcripts that hold the misheard form, and to reprocess them.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `automatic-media-processing`: speech decoding takes ranked, bounded vocabulary hints, and the sidecar records them.
- `command-surface`: `process_media` accepts `hints`.
- `structured-collections`: a collection manifest can declare `speech_hints`.

## Impact

- Code: `media_processing.py`, `media_worker.py`, `public_tools.py` (upload handle and `new_collection`), `extract.py`, `onnx_asr_runtime.py`, `preserve.py`, `asr_facts.py`, `structured_collections.py`, `media_models.json`, the `media-cpu` extra (`tokenizers`), and the media workflow skill.
- Cloud: the ONNX speech artifact gains the model's tokenizer file and a new digest. A cell that still has the old artifact records `unsupported` and decodes as before.
- Evaluation: a dispatch-only GitHub Actions job measures term errors, insertions of unspoken terms and language safety on public corpora, per engine. One held-out run decides whether the hints ship on each engine.
- No change to the decode when no term applies.
