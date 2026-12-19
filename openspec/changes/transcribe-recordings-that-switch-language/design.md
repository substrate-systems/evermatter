## Context

The faster-whisper engine detects a language per window of up to 30 seconds in its multilingual mode. Voice-activity detection first joins speech segments into windows of that length, so a window often holds both languages of a mixed recording and takes one of them. In the default single mode, the whole file takes the language that leads its first windows. Either way, speech in the other language is decoded as if it were the leading language: as fluent invented text, or as a translation. Neither matches what a person asks.

The engine decides a language per window, so the default and multilingual modes give the same text on mixed speech. A short detection window can tell two languages apart, but it also lets a window take a language that the recording does not hold: noise or a weak phrase can lead with any language. Limiting each window to a declared set, ignoring short windows and requiring a clear lead to switch keeps each long stretch in its own language without stray lines.

## Goals / Non-Goals

**Goals:**
- A recording that switches between declared languages for long stretches is transcribed with each long stretch in its own language.
- A recording without a declared set decodes as it does today.
- Every threshold is policy data.

**Non-Goals:**
- A short phrase in the other language, such as a one-line question in a lecture. It shares a window with the current language or is too short to vote, so it is written in the current language, as today.
- Speaker-by-speaker language. A run of one language is the unit, whoever speaks.
- A set declared by the deployment or the operator. Such a set would reach recordings that arrive without a request (uploads, drops, sync, reconcile); it needs a refusal at startup on an engine that reads one language per file, and every such recording would pay the detection pass (task 3.2), so it is its own change. Until then those recordings decode as today.
- Reprocessing existing recordings automatically. Translation.
- Engines other than faster-whisper.

**Deferred:**
- Discovering a recording's languages without a declaration. Per-window shares alone cannot separate a real minority language from a stray one, because a stray language can lead short windows in a one-language recording. The vote rules of D4 might separate them, but they were not tested for discovery, and a language related to a declared one can lead real windows.
- A look-back at a switch, which would give the windows just before a confirmed switch to the new language (see Risks).
- Cheaper detection, such as a language-identification model that reads a short window without padding it to 30 seconds.

## Decisions

### D1. A request declares a set as `languages`

A process or reprocess request MAY carry `languages`, a list of codes. `language` holds one code: a request whose `language` lists several is refused with a reason that names `languages`, so one field declares one thing. A request that carries two of `language`, `languages` and the multilingual mode is refused. The set pins on the sidecar like a language (`asr_language_requested` holds its codes separated by commas), so a later reprocess without a declaration reads in the same set. A job stores the set the same way. Every code must be one the loaded model publishes. A set of one code is a language.

The deployment's `EVERMATTER_ASR_LANGUAGE` keeps one code and never declares a set: engines that read one language per file would fail every job under a deployment-wide set, so such a set needs a refusal at startup, which is its own change (Non-Goals). Cost is a second reason: every recording under a deployment-wide set would pay the detection pass, which costs markedly more than today's decode even on a recording that does not switch (task 3.2). The bare multilingual mode keeps today's meaning and never takes a set.

Only faster-whisper reads a set. The request is refused before a job is queued when the host's configured engine, as `extract.configured_engine` chooses it without loading a model, reads one language per file (onnx-asr, mlx-whisper). The job-time refusal stays for a pinned set read later on such an engine and for the bare multilingual mode.

### D2. No set, no change

Without a requested set of two or more codes, the stage decodes exactly as it does today, and it runs no detection pass.

### D3. Detection on short windows, batched

With a set, the stage runs the library's voice-activity detection with its longest stretch set to `window_seconds`, so the library splits longer speech at its last pause of over 100 ms, and cuts at a fixed point only speech with no such pause. These windows differ from the ones today's decode uses: the batched decode asks the library for 30-second chunks, and the sequential decode uses its default options. It detects only windows at least `min_vote_seconds` long, because the vote never reads a shorter one; when no window is that long, it detects every window. It encodes the windows in batches of `detection_batch` on CUDA and `detection_batch_cpu` on the CPU, and reads each window's language probabilities from the encoder output in one call per batch. The model scores every language, and the stage reads only the set's. Each window is padded to the engine's 30 seconds, so the pass costs one encode per voting window, however short the window.

### D4. A switch needs a voice and a lead

A window shorter than `min_vote_seconds` does not vote; it takes the current language. The opening language is the first that a voting window gives the switch lead over every other language of the set; the windows before it take that language. When no window gives any language that lead, the recording takes the language that leads the most voting windows, and it has no switch. When no window is long enough to vote, the recording takes the code of the set with the most seconds of speech weighted by its probability. With no speech window at all, the set's first code is forced. A recording under a set never decodes in a language outside it. A voting window switches the current language only when another language of the set leads it by at least `switch_margin`. The probabilities are the model's own over every language it knows, not rescaled to the set: a noise window that gives every language of the set a low probability then leads with none of them by the margin.

Why: a window that leads with a language foreign to the recording is typically a short burst of noise or a weak phrase, which the engine decodes to a stock phrase such as a thank-you. A real switch is long speech with a clear lead.

What the rule gives up: it looks forward only. Windows before the first clear window take that window's language, and after a real switch the earlier language holds until a window gives the new one the lead. A language of the set that the model confuses with a language outside it, such as Estonian with Finnish, can lose its lead and stay in the earlier language. These stretches are written in the wrong language. At the opening this can be worse than today: when the main language reaches no clear lead before a stretch in another language of the set does, the windows before that stretch take the other language, where today's single mode would pick the main one. `asr_language_rule` then reads `lead`, as it does for a right opening.

### D5. Runs decode with their language forced

When the assignment finds no switch, the stage decodes the whole recording on today's path, forced to its one language. Only a recording that switches decodes per run.

Adjacent windows of one language join into a run while the gap between them is at most `max_gap_seconds` and the run is at most `max_run_seconds`. The policy is rejected when `max_run_seconds` exceeds 30, the engine's window. The stage decodes each language's runs as clips, with that language forced and voice-activity detection off, because the runs are speech already. A gap longer than `max_gap_seconds` starts a new run, so a clip never holds a long silence, which the engine would otherwise read with voice-activity detection off. It merges the lines in time order.

The engine pads each clip to 30 seconds, so decode work grows with the number of runs, not with the number of languages. `max_gap_seconds` shortens runs where speech pauses, and `max_run_seconds` caps them at the engine's window.

### D6. CPU and memory fallback

The detection pass runs on the CPU too, one window at a time, as today's CPU decode encodes. When a detection batch runs out of GPU memory, the stage detects its windows one at a time. On the CPU path, each language's runs decode sequentially as clips. On CUDA, when the batched decode of a language runs out of GPU memory before its first line, that language's runs decode sequentially, as the existing fallback does for a whole file. Known limit: the fallback is per language, not per batch, so one batch that runs out of memory sends all of that language's runs to the sequential path. On the CPU, each window is padded to the engine's 30 seconds before it is encoded, and the sequential decode computes the whole file's features once per language, so the CPU path's cost is measured in task 3.2 before merge.

### D7. The sidecar says what decided

`asr_language_mode` is `multilingual` when a set of two or more decided. A new `asr_languages` maps each code of the set to the seconds of speech that the detection windows gave it, zero where none, on a recording that switches and on one that does not, so one instrument measures it. Under a set, `asr_speech_seconds` is their sum: the length of the detection windows, not the engine's report after its own voice-activity pass, so it is not comparable with a sidecar written without a set. A recording with no speech window gives every code zero. `asr_language_rule` names the rule of D4 that chose the opening language (`lead`, `most_often_ahead`, `likeliest`, or `none` with no speech), and `asr_voting_windows` counts the windows long enough to vote, so a wrong language can be traced to a fallback or a short recording. `asr_language` names the language with the most seconds, so readers of one language keep working. `asr_language_probability` is empty for a set, because one number cannot describe it. For a recording with several tracks, `asr_languages` and `asr_voting_windows` sum across tracks, and `asr_language_rule` lists each distinct rule once, in track order.

## Risks / Trade-offs

- **Speech in a language outside the set** is decoded as the nearest language of the set, as today.
- **A switch shorter than `min_vote_seconds`** keeps the current language. A one-word answer in the other language is written in the current language, as today.
- **Lag at a switch and at the opening** (D4). The stretch between the true switch and the first window with a clear lead is written in the earlier language.
- **A false switch holds** until a window gives the other language a clear lead. `switch_margin` trades false switches in a one-language recording against missed real switches; it was set on the recordings of task 3.1, so task 4.2 checks each reprocessed recording's `asr_languages`.
- **Cost.** The detection pass encodes each voting window once, so its cost grows with the number of windows, and choppy speech costs more than a lecture. A recording that switches decodes one clip per run (D5). The change sets no speed target: only a request that declares a set pays the detection pass, and a person declares one to get both languages right. Task 3.2 recorded the cost: on CUDA too, a recording that does not switch takes markedly longer than today's decode, and the CPU result narrows the user note to computers with an NVIDIA GPU. A set still works on the CPU, more slowly.
- **A run boundary cuts a word** only where speech runs longer than `window_seconds` without a pause of over 100 ms. Elsewhere windows, and so runs, end at a pause. Each clip decodes on its own, so a clip edge can drop a word, as a chunk edge can in today's decode; task 3.1 found no more dropped words than today's decode.

## Migration Plan

Nothing changes until a request declares a set. A recording read under a set keeps it through its pin. An existing recording changes only on an explicit reprocess, which keeps the prior extraction.
