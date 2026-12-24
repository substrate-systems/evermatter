## 1. Live client facts

- [x] 1.1 In one real Claude Code session with two helpers, record the structure of the Stop payload and the helper transcripts, and find a place for the list that the client reads without a permission question.
- [x] 1.2 Give the tests of section 3 invented transcripts with that structure.

## 2. The hook

- [x] 2.1 In `src/evermatter/_hooks/evermatter_capture_nudge.py`, let `_successful_kb_write` refuse a reply that only issues a ticket, and pass that fact from `evermatter_tool_result.py`. Read the proofs of D4 from save replies and shell results.
- [x] 2.2 Read the reports of the helpers that changed since the last look, within the limits of D1.
- [x] 2.3 Resolve the paths in a report and apply D2 to named files and their neighbours.
- [x] 2.4 Keep the session's list file with the counts of D4.
- [x] 2.5 Render the reminder within its ceilings, run it before the save gate and the cooldown, and join a due capture reminder or episode ask. Let a deferred marker carry the text, and let `evermatter_retrieve_nudge.py` deliver it.
- [x] 2.6 Regenerate the plugin copies, pass the generated-file checks and add the user note.
- [x] 2.7 Make the check exact by the three rules of D2: leave out fenced code blocks and neighbours of the main reply, and files created before the session started. Read a stored report without the new field as a helper's report. Regenerate the plugin copies.

## 3. Hook tests, in `tests/test_capture_nudge_files.py`

- [x] 3.1 A file counts from each envelope: a text report, a hand-back tool, a workflow step's fixed output shape, a helper that wrote with a shell command, a report in two rows, and a file that only the main reply names.
- [x] 3.2 A bare name resolves in a named folder. A neighbour of the same type counts, and one of another type does not.
- [x] 3.3 These do not count: a file older than the helper, a file inside a git working tree, a hidden file or folder, and an empty or too large file.
- [x] 3.4 A ticket without a send silences neither the file check nor the capture reminder, from the transcript and from the tool-result mark. An answer with the ticket's `status` and a saved page silences both, also at a later Stop or in another transcript. A held answer proves nothing.
- [x] 3.5 A file without proof is named at two Stops and not at a third, also when its bytes change at each Stop or move to another path. A proven file is not named again. A continued Stop is silent and still records proofs.
- [x] 3.6 The check fires in a turn that saved a conclusion and inside the cooldown. It waits while a helper runs, and it still records proofs then.
- [x] 3.7 At `off` and `light`, and on other clients, there is no file check. The capture reminder otherwise fires as before.
- [x] 3.8 With a hundred files and long paths, the reminder stays within its ceilings and the list file holds every file. A name with quotes and a line break stays quoted data on one line.
- [x] 3.9 The limits stop a look and the next Stop continues, also after a kill. A check that hangs costs no older reminder. A list that cannot be written gives no reminder, and an unchanged one is not written again.
- [x] 3.10 A network or device path meets no file system call. A link does not lead past the folder rules. A later reply can name an earlier report. Evidence sent with `upload_files` counts as a save in both checks.
- [x] 3.11 In the main reply, a path inside a command in a fence does not count. One alone on its line, one in inline backticks and one after a fence of a list item or a quotation do. A helper's list in a fence counts. A neighbour counts for a helper and not for the main reply.
- [x] 3.12 A file from before the session does not count, for the main reply and for a helper. An unknown creation time and a failing call leave the file counted.
- [x] 3.13 Files that only the main reply names continue one turn per cooldown, wait for the next one or join a capture reminder or an episode ask, and bring no file beside them. A helper's file does not wait.

## 4. Real client

- [x] 4.1 Add the cases `helper-reports-are-kept`, `helper-report-after-a-refused-save` and `helpers-in-a-git-project` to `benchmarks/membench/outcome/incidents/cases/`. Let a case allow the helper tool in the runner.
- [x] 4.2 Run the first case six times with and six times without the repair, and the other two with it. Finish only if they pass as D7 says.
- [x] 4.3 After the release, on an installed client, read back one file check and the pages that it led to. A session outside a test kept the proof files that its conclusions rested on, with matching checksums, and left out the raw dumps. The second reminder named only what it had left out.
- [x] 4.4 Add the case `main-report-is-kept`, and check its files and bounds in `tests/test_incident_helper_file_cases.py`.
- [x] 4.5 Run `main-report-is-kept` with and without the three rules, and commit its admission line. Every run on both sides kept only the report, so the case guards the behaviour and does not prove the rules. The rules show in the reminder: without them it named two files that the work did not need, with them only the report, in each of three runs.
- [ ] 4.6 Say the rule in all three served texts that still say the old one: `references/engagement.md`, `references/write-scope.md` and `_ADOPTION_TRIGGER` in `src/evermatter/prominence.py`, and in the documents `QUICKSTART.md`, `docs/ai-assistant-guide.md` and `docs/prominence.md`. The instructions are at their byte ceiling, so replace words there.
  - Run the quiet cases with the new texts before the release: an agent must not begin to save the person's own files.
  - Try the rule in the server's instructions at connection, on `helper-reports-are-kept` with the connector only. Keep it there only when it passes D7's rule and the quiet cases stay quiet. In this run the text of each report counts as kept, not only its bytes, because a client with the connector alone may have no way to send a file.
- [x] 4.7 Test whether a served text can replace the file check, on `helper-reports-are-kept`. The sentence in the reply of `recall_context`, with the skill installed and the Stop hook off, led to no save. The agent opened neither reference file. With the connector only, the agent called no tool and never saw the sentence. The phrase in the description of `save_source` led to no save in either setup. The file check stays.
- [ ] 4.8 Open a change for each other client whose hooks can see that a turn ended and what its helpers wrote. This task is done when each supported client with hooks has such a change or a stated reason against it. The checks themselves are built and proven there.
