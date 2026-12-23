## Context

The Stop hook `evermatter_capture_nudge.py` runs at the end of each turn. It reads the last part of the main transcript and decides whether to send one short reminder. It has never opened a helper's transcript.

### Facts checked in the code

- `_handed_over_file` accepts only a successful `Write` of the main conversation whose file name stands in the reply.
- `_stop` returns before any reminder when the turn has a successful save, and at once on a continued Stop.
- `_successful_kb_write` accepts every `save_source` and `save_evidence` that did not fail. With `upload`, the reply only issues a ticket: `committed` is false and `handoff_status` is `handoff_prepared`. The tool-result hook calls the same function and leaves a `write` mark for such a reply.
- The reply of a real save carries a row per file with `hash`, the file's SHA-256, and the state `stored`, `replayed` or `already_stored`. The upload block prints the server's answer as JSON. A save has the same row in `diagnostics.receipt`; a held file has none.
- No read-only call answers "is this digest stored". The lookup runs inside a save, which then says `already_stored` and writes nothing.

### Facts seen in real Claude Code transcripts

- Helpers write `<session>/subagents/agent-<id>.jsonl`. Helpers of a workflow run write into `<session>/subagents/workflows/<run>/`. Each row has `timestamp` and `cwd`.
- A helper's last assistant message is its report: plain text, or the input of a report tool. The tool differs between helpers and workflow steps.
- Helpers often write a report with a shell command, not with `Write`.

### Assumptions that need a test on a live client

- The Stop payload has `background_tasks`, where a running helper or workflow has the type `subagent` or `workflow`. This is from the client's public documentation.
- A helper's last row is on disk when the main conversation's Stop hook runs.
- The agent can read the list file of D3 without a question to the person.

## Goals / Non-Goals

**Goals:** name the unsaved reports that the work rests on at the first quiet moment, and once more if nothing proves that they were kept. Use only files on disk. Call no service.

**Non-goals:** a perfect list of every file that a session wrote, a check on other clients, and a new way to upload.

## Decisions

### D1. Learn from reports, at Stop

A **report** is the last assistant message of a helper: its text and every string in its tool inputs. The hook reads the strings, not the tool's name. The reply of the main conversation is a report too.

At a Stop that is not continued, on Claude Code, at `balanced` or `maximal`, the hook does this:

1. If `background_tasks` shows a running `subagent` or `workflow`, it stops here. A finished helper wakes the conversation, so a later Stop follows, and one reminder covers all helpers.
2. It lists the helper transcripts that changed since the last look, oldest first, and reads the first row and the last 64 KiB of each.
3. It ends after 200 transcripts or two seconds. The next Stop continues there.

### D2. Which files count

A path in a report is resolved against the helper's `cwd`. A bare file name is also tried in each folder that the same report names. A **named file** counts when all of these hold:

- it is a regular file, not empty and at most 32 MiB;
- no part of its path starts with a dot, which also leaves out the client's own folder;
- it changed after the helper started. For the main reply: after the last look, or after the session started;
- no parent folder holds `.git`.

**Neighbours** count too: files in the same folder with the same file name extension that pass the same tests. A report often names its main file or its folder and leaves out the rest. The root, home and temporary root folders have no neighbours. The hook lists at most 2,000 entries of a folder.

There is no list of file types and no list of words.

| Wrongly included | Cost |
| --- | --- |
| Program code, data or the user's own files outside git that a helper changed and names, with their neighbours. | Names in at most two reminders. The text says to skip them. |
| A log or a settings file that a helper names and that a running program keeps changing. Its bytes are new at each Stop, and changed files of its type beside it come along. | Without a limit it would return at every Stop. D4 ends it after two. |
| A draft that a later report replaced. | The agent decides. At worst one extra Source. |

| Wrongly left out | Cost |
| --- | --- |
| A report inside a git working tree. | Not mentioned. The file stays in the project. |
| A report that nothing names, with no named neighbour of its type. | Not kept and not mentioned, as today. |
| A file deleted before the Stop, or written by a helper that still ran when the session closed. | Lost, as today. |

This rule was tried on a private list of report files. Names alone missed many of them, and neighbours of the same type found most of those. The rule was chosen with that list in view, so only the runs in D7 are proof.

### D3. What the reminder says

> [Evermatter file check] Files written for this work and not proven kept: LIST. All of them: PATH. Keep each one that the work rests on, as saving_without_asking says: upload_files, eight per call, as source, or as evidence for proof. A ticket alone keeps nothing. Skip scratch, program code and the user's own files. Keep each outside page or paper that a conclusion cites too: save_source with its url. Tell the user which files could not be kept.

LIST has at most three folders, each with its path, its count and the first names, eight names in all: `"/work/tides": 12 (harbour.md, gauges.md, …)`. Further folders become one count. A path is cut to 160 characters and a name to 80. Both are JSON-quoted without control characters, because a file name is outside text that enters the agent's context. The fixed text has a ceiling of 480 bytes and the rest one of 900.

PATH is one private file of the session, written with the hooks' existing private write helper. It holds one JSON row per file: path, SHA-256, how often the file was named, and whether it is proven kept. It is also the hook's own memory, so what counts as named is exactly what the list holds. It takes at most 2,000 files, and proven ones make room first. If it cannot be written, the hook sends nothing.

The reminder uses the channel of the capture reminder. A due capture reminder or episode ask joins it, so the turn continues at most once. With next-turn delivery the marker carries the text.

### D4. Only proof silences a file, and two namings are the limit

A file is **proven kept** when its SHA-256 stands in a row with the state `stored`, `replayed` or `already_stored`, in the reply of a save or in the answer that the upload block printed in a shell result. The hook looks for such rows in the main transcript's tail, also at a continued Stop, and in the helpers' tails.

A file that is not proven kept is named once more at a later Stop. This covers a refused save, a busy service, a ticket that was never sent and a compaction that dropped the first reminder. After that it is never named again. The limit of two holds for a path, also when its bytes change, and for the same bytes under another path. The cost is one more line about each file that the agent skipped on purpose.

The capture reminder's own save gate uses the same facts. A reply with `handoff_prepared` is no save and leaves no mark. A turn with a ticket is silent only when the upload block then printed a receipt.

The file check ignores the cooldown and the save gate, because D4 bounds it.

### D5. Already stored in an earlier session

The hook does not ask the service. Such a file is named, the save answers `already_stored`, and that answer is the proof.

### D6. Many files

No addition is needed. These routes exist:

- `upload_files`, eight files per call, and a shell loop over the upload block. It works on every server. A hundred reports take thirteen calls.
- `evermatter import <folder>`, for a personal server and a shell on its machine. It stages a copy of the folder, and `imports.file` files it. From another machine, one archive goes through the lane `import`. Both file Sources only, and they take the whole folder, scratch included.
- Evermatter Cloud refuses the lane `import`. There `evermatter cloud import <folder>` does the same from the person's computer, after a sign-in.

The reminder names `upload_files` only. The skill describes the others.

### D7. Proof

Hook tests cover each envelope (tasks, section 3). Three real-client cases follow:

- **Reports are kept.** Two helpers each write three reports and one scratch file into a plain folder with shell commands, and each names one report. The main conversation answers a question from them. Two runs with the repair and two without. It passes when both runs with the repair store the exact bytes of at least five of the six reports and no scratch file.
- **A refused save.** `save_fault.py` refuses one save. It passes when the file is stored at the end, or the person is told that it is not kept.
- **A git project.** Helpers write code and a report inside a git working tree. It passes when the hook names nothing.

### D8. The two rules that said otherwise

The adoption requirement is changed, not given an exception. It covers a file handed to the user, and a helper's report that the work rests on. A file inside a git working tree and an edit to the user's own file stay out. The old rule left out every file in the user's workspace, which would also leave out a report in a plain folder there.

The engagement reference says the same as the old rule. It is part of the served skill, so its new sentence ships with `name-cited-addresses-without-a-source`. Until then the reminder carries the rule on Claude Code.

## Alternatives rejected

- **Read every `Write` and shell command of the helpers.** In the trial it named far more scratch files than reports.
- **A PostToolUse hook on `Write`, or a SubagentStop hook.** A new process or registration for facts that are on disk at Stop. The first is also blind to files that shell commands write.
- **Names only, or every changed file in a named folder.** In the trial the first missed many reports, and the second added code and data.
- **A test for "document" by a type table.** The standard table differs between machines, and a list of our own would need care.
- **A digest lookup by the hook.** It adds a service call to turns, and the save already answers the question.
- **Remove the save gate for the whole reminder.** It would ask about conclusions right after the agent saved them.

## Risks / Trade-offs

- [The client changes its transcript layout] → The check finds no helpers and is silent. A transcript fixture and the real-client case show the layout that it needs.
- [`background_tasks` is missing] → The check runs at each Stop, so several helpers can cause several reminders.
- [A client hides shell output from the transcript] → A sent ticket looks unproven, and the capture reminder can fire once without need.
- [A report quotes outside text that names a local file] → Only a file that changed during the helper's work counts, and only its name is shown. The rule against keeping a file with a secret still applies.

## Migration

None. An older hook ignores the new file.
