## 1. Live client facts

- [ ] 1.1 In one real Claude Code session with two helpers and one workflow run, record the structure of the Stop payload and the helper transcripts. Confirm the three assumptions in the design. Change D1 or D3 before the build if one is wrong.
- [ ] 1.2 Add invented transcripts with that structure to `tests/hook_transcripts/`.

## 2. The hook

- [ ] 2.1 In `src/evermatter/_hooks/evermatter_capture_nudge.py`, let `_successful_kb_write` refuse a reply that only issues a ticket, and pass that fact from `evermatter_tool_result.py`. Read the proofs of D4 from save replies and shell results.
- [ ] 2.2 Read the reports of the helpers that changed since the last look, within the limits of D1.
- [ ] 2.3 Resolve the paths in a report and apply D2 to named files and their neighbours.
- [ ] 2.4 Keep the session's list file with the counts of D4.
- [ ] 2.5 Render the reminder within its ceilings, run it before the save gate and the cooldown, and join a due capture reminder or episode ask. Let a deferred marker carry the text, and let `evermatter_retrieve_nudge.py` deliver it.
- [ ] 2.6 Regenerate the plugin copies, pass the generated-file checks and add the user note.

## 3. Hook tests, in `tests/test_capture_nudge_files.py`

- [ ] 3.1 A file counts from each envelope: a text report, a hand-back tool, a workflow step's fixed output shape, a helper that wrote with `Write` or with a shell command, and a shell file that the main reply names.
- [ ] 3.2 A bare name resolves in a named folder. A neighbour of the same type counts, and one of another type does not.
- [ ] 3.3 These do not count: a file older than the helper, a file inside a git working tree, a hidden file or folder, and an empty or too large file.
- [ ] 3.4 A ticket without a send silences neither the file check nor the capture reminder, from the transcript and from the tool-result mark. A receipt that the upload block printed silences both. A held answer proves nothing.
- [ ] 3.5 A file without proof is named at two Stops and not at a third, also when its bytes change at each Stop or move to another path. A proven file is not named again. A continued Stop is silent and still records proofs.
- [ ] 3.6 The check fires in a turn that saved a conclusion and inside the cooldown. It waits while a helper runs.
- [ ] 3.7 At `off` and `light`, and on other clients, there is no file check. The capture reminder otherwise fires as before.
- [ ] 3.8 With a hundred files, long paths, and names with quotes and line breaks, the reminder stays within its ceilings and the list file holds every file.
- [ ] 3.9 The limits stop a look and the next Stop continues. A list that cannot be written gives no reminder.

## 4. Real client

- [ ] 4.1 Add the cases `helper-reports-are-kept`, `helper-report-after-a-refused-save` and `helpers-in-a-git-project` to `benchmarks/membench/outcome/incidents/cases/`. Let a case allow the helper tool in the runner.
- [ ] 4.2 Run the first case twice with and twice without the repair, and the other two once with it. Finish only if they pass as D7 says.
- [ ] 4.3 After the release, on an installed client, read back one file check and the pages that it led to.
