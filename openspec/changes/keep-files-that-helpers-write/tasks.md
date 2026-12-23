The hook half (sections 1 to 4) and the server half (sections 5 to 7) are separate pull requests. Neither needs the other.

## 1. Hook half: live client facts

- [ ] 1.1 In one real Claude Code session with two helpers and one workflow run, record the structure of the Stop payload and of the helper transcripts. Confirm `background_tasks` with its type and status values, `last_assistant_message`, and that a finished helper's last row is on disk at Stop. Change D1 before the build if one of them is wrong.
- [ ] 1.2 Add invented transcripts with that structure to `tests/hook_transcripts/`.

## 2. Hook half: the file check

- [ ] 2.1 In `src/evermatter/_hooks/evermatter_capture_nudge.py`, read the reports of the helpers that changed since the last look, within the limits of D1.
- [ ] 2.2 Resolve the paths in a report and apply the tests of D2 to named files and their neighbours.
- [ ] 2.3 Keep the last look and the digests of named files in one state file per session, through the existing private write helper.
- [ ] 2.4 Render the reminder within its two byte ceilings. Join it with a due capture reminder or episode ask. Run it before the save gate and the cooldown.
- [ ] 2.5 For next-turn delivery, let the marker carry the text and let `src/evermatter/_hooks/evermatter_retrieve_nudge.py` deliver it. A marker without text delivers the capture reminder, as today.
- [ ] 2.6 Add the sentence of D8 to `src/evermatter/_scaffold/_Schema/references/engagement.md`.
- [ ] 2.7 Regenerate the plugin copies and pass the generated-file checks.
- [ ] 2.8 Add the user note.

## 3. Hook half: tests, in `tests/test_capture_nudge_files.py`

- [ ] 3.1 A file counts from each envelope: a text report, a hand-back tool, a fixed-shape output of a workflow step, a helper that wrote with `Write`, a helper that wrote with a shell command, and a shell file that the main reply names.
- [ ] 3.2 A bare name resolves in a named folder. A neighbour of the same type counts. A neighbour of another type does not.
- [ ] 3.3 These do not count: a file older than the helper, a file inside a git working tree, a file below the client's configuration folder, a hidden, empty or too large file, and a file whose path or digest a successful save carries.
- [ ] 3.4 The check fires in a turn that already saved a conclusion and inside the cooldown.
- [ ] 3.5 A second Stop does not repeat a file, also after a move or a copy. New bytes are named. A continued Stop is silent.
- [ ] 3.6 The check waits while a helper runs, and the next Stop names the files of both helpers in one reminder.
- [ ] 3.7 The levels `off` and `light`, Codex, Antigravity and Grok Build get no file check. The capture reminder fires in the same cases as before.
- [ ] 3.8 The reminder stays within its ceilings with a hundred files, long paths, and names that hold quotes and line breaks.
- [ ] 3.9 The time and transcript limits stop the look, and the next Stop continues with the rest. State that cannot be written gives no reminder.

## 4. Hook half: real client

- [ ] 4.1 Add the case `helper-reports-are-kept` to `benchmarks/membench/outcome/incidents/cases/`, with the research task of D7. Let a case allow the helper tool in the runner.
- [ ] 4.2 Run it once with and once without the repair. Report the share of the six files stored and the number of scratch files stored. Finish only if the repair stores more reports.
- [ ] 4.3 After the release, on an installed client, read back one file check and the pages that it led to.

## 5. Server half: the address line

Merge this half only after 2026-12-31, because it changes a reply text.

- [ ] 5.1 Measure the lookup of eight addresses and the parse of a long note on a large invented vault. Apply the limit of D10 to decide where the step runs.
- [ ] 5.2 In a new `src/evermatter/cited_addresses.py`, take the added addresses of a write, skip those of D11, look up the rest, and keep the memory of D12.
- [ ] 5.3 Call it after the commit in `src/evermatter/semantic_writes.py`, beside the structure suggestion. A fault there leaves the write and its reply unchanged.
- [ ] 5.4 Carry `unsaved_addresses` through `src/evermatter/mutation_terminal.py` at the default detail, within its ceilings.
- [ ] 5.5 Regenerate the derived files that describe replies, and add the user note.

## 6. Server half: tests, in `tests/test_cited_addresses.py`

- [ ] 6.1 A new note, an edit and an observation each name an address that no Source holds, as a Markdown link and as a bare address. An address in code is not named.
- [ ] 6.2 These name nothing: an address that a Source holds in another spelling of the same canonical form, an address that the page had before, an address without a path, a local host, a Record, a plan item, an entity page, a Source, a recap, and `proactive_capture` at `off`.
- [ ] 6.3 Four or more addresses give three. A repeat for the same caller gives none. A host is quiet after three addresses without a Source, and speaks again after one of them became a Source.
- [ ] 6.4 An index that cannot answer, a fault and the time limit leave the write committed and the reply without a wrong claim.
- [ ] 6.5 A Source that the caller may not read is not disclosed. Another caller's memory does not change this caller's reply.

## 7. Server half: real client

- [ ] 7.1 Add the cases `pasted-article-is-kept` and `pull-request-note-saves-no-source` to `benchmarks/membench/outcome/incidents/cases/`.
- [ ] 7.2 Run both with and without this half. Finish only if more runs keep the article and no run stores the pull request as a Source.
