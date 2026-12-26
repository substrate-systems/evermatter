## Context

The Stop hook `evermatter_capture_nudge.py` runs at the end of each turn. It reads the last part of the main transcript and decides whether to send one short reminder. It has never opened a helper's transcript.

### Facts checked in the code

- `_handed_over_file` accepts only a successful `Write` of the main conversation whose file name stands in the reply.
- `_stop` returns before any reminder when the turn has a successful save, and at once on a continued Stop.
- `_successful_kb_write` accepts every `save_source` and `save_evidence` that did not fail. With `upload`, the reply only issues a ticket: `committed` is false and `handoff_status` is `handoff_prepared`. The tool-result hook calls the same function and leaves a `write` mark for such a reply.
- The reply of a save from file handles carries a row per file with `stored_path` and `hash`, the file's SHA-256. The shell prints the same row for evidence that was sent with `upload_files`, and no ticket `status`.
- The answer to a send for `save_source` or `save_evidence` with `upload` has no hash and no receipt row. `_saved_answer` in `server_transfer.py` leaves `diagnostics` with `status` and those of `page`, `ref` and `cite` that exist, plus the state `already_stored` for a reused copy. `status` is the name that the ticket reply gave. A file that is held or still pending has only `status`.
- No read-only call answers "is this digest stored". The lookup runs inside a save, which then says `already_stored` and writes nothing.

### Facts seen in real Claude Code transcripts

- Helpers write `<session>/subagents/agent-<id>.jsonl`. Helpers of a workflow run write into `<session>/subagents/workflows/<run>/`. Each row has `timestamp` and `cwd`.
- A helper's last assistant message is its report: plain text, or the input of a report tool. The tool differs between helpers and workflow steps.
- Helpers often write a report with a shell command, not with `Write`.

### Facts tested on a live client, 2026-12-23

- The Stop payload has `background_tasks`, a list of `{id, type, status, description, agent_type}`. A running helper has the type `subagent` and the status `running`. A finished helper leaves the list, and the list is empty when all are done. The `id` is the `<id>` in `subagents/agent-<id>.jsonl`.
- The payload also has `last_assistant_message`, `transcript_path`, `session_id` and `stop_hook_active`, which is false at the Stop after a helper's notice.
- At the Stop after a helper finished, the last row of its transcript is the assistant row with its report. While it runs, the last row can be of the type `api-request`, without a message.
- The client reads a file in its own project folder, where the transcripts are, without a permission question. A file elsewhere outside the working folder needs one.

Not tested: a workflow entry in `background_tasks`. The type `workflow` is from the client's public documentation.

## Goals / Non-Goals

**Goals:** name the unsaved reports that the work rests on at the first quiet moment, and once more if nothing proves that they were kept. Use only files on disk. Call no service.

**Non-goals:** a perfect list of every file that a session wrote, a check on other clients, and a new way to upload.

## Decisions

### D1. Learn from reports, at Stop

A **report** is the last assistant message of a helper: its text and every string in its tool inputs. The hook reads the strings, not the tool's name. The reply of the main conversation is a report too.

At a Stop on Claude Code, at `balanced` or `maximal`, the hook does this:

1. The older checks decide first, so none of them waits for this one. The look of the file check ends 1.5 seconds after the process started, and at 2.5 seconds the hook answers without it. A client can stop the hook after five seconds.
2. It reads the rows that the main transcript and each finished helper's transcript gained since the last look. From these rows come the proofs of D4 and each helper's report. Then it lists the files that the reports name and digests them.
3. It keeps its position in every transcript, report and folder, and saves twice a second. The next Stop goes on from there, also when the client ended the process in between.
4. It names nothing before all finished transcripts are read and all reports are listed, because the proof can stand in any of them. Then it names the files that are digested so far.
5. It sends nothing while `background_tasks` shows a running `subagent` or `workflow`. A finished helper wakes the conversation, so a later Stop follows, and one reminder covers all helpers.

The look runs at every Stop, also while helpers run and at a continued Stop, so no proof is lost. The transcript of a running helper waits until it finished, because its last message is not a report yet.

### D2. Which files count

A path in a report is resolved against the helper's `cwd`. A bare file name is also tried in each folder that the same report names. A **named file** counts when all of these hold:

- it is a regular file, not empty and at most 32 MiB;
- no part of its path starts with a dot, it is not in the client's own folder, and no parent folder holds `.git`. The folder's real place decides, wherever a link leads;
- it changed after the helper started. A neighbour is compared with the earliest helper that named a file in its folder. For the main reply: after the session started, because a report can be older than the last look. D4 limits the repeats;
- it was not created before the session started, as rule 3 below says.

Three rules keep the check exact:

1. **In the main reply, a path inside a fenced code block does not count.** The assistant shows commands, code and examples there, and the files in them are often not its results. A line in the block that is only a path stays, also behind a bullet or a quotation mark, because an assistant also lists its results in a block: a path alone on its line counts, `cat <path>` does not. With spaces in it, only a full path counts, because `cat notes.md` looks like a relative path with a space. A fence is a line that starts with three or more backticks or tildes, at any indentation and also behind the marker of a list item or a quotation. It ends at a matching fence at any indentation. A fence that never closes hides nothing, because a needless name costs less than a lost report. A path in inline backticks still counts, because an assistant often names its result that way. A helper's report is read whole, because helpers often list their files in a fence.
2. **In the main reply, only the named files count, not the files beside them.** The assistant that wrote a file for the person names it. What lies beside it is often the person's own. A bare name still resolves in a folder that the same reply names.
3. **In every report, a file that was created before the session started does not count.** An assistant that adds a line to an old log, ledger or settings file changed it but did not produce it. The start is the first time in the main transcript, also for a helper's report, because a helper can finish a file that the main conversation began. Python gives the creation time on macOS and Windows. On Linux the hook asks the system call `statx` through `ctypes`, so it needs no new package. When the creation time is unknown or the call fails, the file counts, because a needless name costs less than a lost report.

A path that starts with two slashes or backslashes, or with a device prefix, is dropped before the hook looks at it. To look at a network path contacts its host, on Windows with the person's sign-in. A local link or a mapped drive that leads to a network share is followed like a local folder.

**Neighbours** of a file that a helper names count too: files in the same folder with the same file name extension that pass the same tests. A helper's report often names its main file and leaves out the rest. The main reply is written for the person and names what counts, so the files beside its files do not count. The root, home and temporary root folders have no neighbours. The hook finds a report in the last MiB of its transcript. It tries at most 2,000 words of a report, lists at most 2,000 entries of a folder, and tries a bare name in at most 20 folders.

There is no list of file types and no list of words.

| Wrongly included | Cost |
| --- | --- |
| Program code, data or the user's own files outside git that a helper changed and names, with their neighbours. | Names in at most two reminders. The text says to skip them. |
| A file that the assistant itself writes and names in a plain folder, such as program code. | An extra model turn, which the person pays for. D4 holds it to one per cooldown, also when each reply names a new file. |
| A log or a settings file that a helper names and that a running program keeps changing. Its bytes are new at each Stop, and changed files of its type beside it come along. | Without a limit it would return at every Stop. D4 ends it after two. |
| A draft that a later report replaced. | The agent decides. At worst one extra Source. |
| An old file that an editing tool saved as a new file under the old name. Claude Code's own `Edit` tool did this in a test on Linux. The file system then gives a new creation time. | Names in at most two reminders. A line that a shell command appends leaves the creation time alone. |
| An old file that was changed or recreated on a file system without creation times. The hook cannot tell the two apart. | Names in at most two reminders. |
| A path that stands alone on a line of a code block in the main reply, such as a listing, or a path in a block that never closes. | Names in at most two reminders. |

| Wrongly left out | Cost |
| --- | --- |
| A report inside a git working tree. | Not mentioned. The file stays in the project. |
| A report that nothing names, with no named neighbour of its type. | Not kept and not mentioned, as today. |
| A report that names only the folder of its files. | Not mentioned. A folder alone does not say which of its files are results. |
| A path with spaces that stands in a sentence without double quotes or backticks. | Not mentioned, unless a neighbour of its type is named. |
| A line of a code block in the main reply that is only a path, but relative with a space, in quotes with a space, behind a number, or with a space before a hyphen, a slash or a tilde. | Not mentioned, unless a helper's report covers it. |
| A file on a network path. | Not mentioned. |
| A file that the main reply names between a code block that Markdown ends without a closing line, such as one in a quotation, and a later code block. | Not mentioned, unless a helper's report covers it. |
| A file that the main reply names only inside a longer line of a code block, or that lies beside a file it names. | Not mentioned, unless a helper's report covers it. |
| An old file that the session rewrote in place, so that it is a new report under an old name. Windows can also give a file that is recreated within seconds its old creation time. | Not mentioned. |
| New reports beside an old file, such as an index, when a helper names only the old file. | Not mentioned. |
| A file deleted before the Stop, or written by a helper that still ran when the session closed. | Lost, as today. |

This rule was tried on a private list of report files. Names alone missed many of them, and neighbours of the same type found most of those. The rule was chosen with that list in view, so only the runs in D7 are proof.

### D3. What the reminder says

> [Evermatter file check] Files written for this work and not proven kept: LIST. All of them: PATH. Keep each one that the work rests on, as saving_without_asking says: upload_files, eight per call, as source, or evidence for proof. Then send them as the evermatter skill's references/upload-block.md says: pasted text or a ticket alone keeps no file. Skip scratch, program code, secrets and files the user already had. Keep outside pages and papers that a conclusion cites too: save_source with the url. Tell the user which files could not be kept.

LIST has at most three folders, each with its path, its count and the first names, eight names in all: `"/work/tides": 12 ("harbour.md", "gauges.md", …)`. Further folders become one count. A folder is cut to 160 bytes and a name to 60. Both stand in quotes as JSON strings, without characters that do not print, because a file name is outside text that enters the agent's context. The fixed text has a ceiling of 540 bytes and the rest one of 1,400, before a quote or backslash in a name is escaped.

PATH is one private file of the session, `<session>/evermatter-files.json` beside the transcript, where the client reads it without a permission question. The hooks' existing private write helper writes it. It holds one JSON row per file: path, SHA-256, how often the file was named, and whether it is proven kept. A last row holds the positions, the reports and folders that wait, the open tickets and the proofs. The hook writes the file only when its content changed. So the list is also the hook's own memory, and what counts as named is exactly what it holds. The hook reads it up to 32 MiB. If it cannot be read or written, the hook sends nothing.

The reminder uses the channel of the capture reminder. A due capture reminder or episode ask joins it, so the turn continues at most once. With next-turn delivery the marker carries the text.

### D4. Only proof silences a file, and two namings are the limit

A file is **proven kept** in one of two ways:

- A tool result has a row with `stored_path` and the file's SHA-256 as `hash`. When the bytes change later, the file is not proven any more.
- A ticket reply answered a call with this file as `upload.path`, and a later tool result has the ticket's `status` together with a `page`, `ref` or `cite`, or the state `already_stored`. The file must not have changed after that answer.

The answer can stand in the shell result of the upload block, in another transcript than the ticket, or at a later Stop.

A file that is not proven kept is named once more at a later Stop. This covers a refused save, a busy service, a ticket that was never sent and a compaction that dropped the first reminder. After that it is never named again. The limit of two holds for a path, also when its bytes change, and for the same bytes under another path. The cost is one more line about each file that the agent skipped on purpose.

The capture reminder's own save gate uses the same facts. A reply with `handoff_prepared` is no save and leaves no mark. A turn with a ticket counts as a save only when the answer to one of its tickets proves one, or when a stored file's row stands in it.

The file check ignores the save gate. Files that a helper names ignore the cooldown too: helpers finish seldom, and two namings are the limit.

Files that only the main reply names keep the pace of the capture reminder, with a clock of their own. The first one is named at once. For the length of the cooldown the next ones wait, then one reminder names all of them. When a capture reminder or an episode ask continues the turn, they join it. A helper's file does not take them along. Without this, an assistant that writes and names a new file in each reply would be held at each Stop, although no single file is named more than twice. The cost: a file that the assistant names shortly after another one is lost to the check when the session ends within the cooldown.

### D5. Already stored in an earlier session

The hook does not ask the service. Such a file is named, the save answers `already_stored`, and that answer is the proof.

### D6. Many files

No addition is needed. These routes exist:

- `upload_files`, eight files per call, and a shell loop over the upload block. It works on every server. A hundred reports take thirteen calls.
- `evermatter import <folder>`, for a personal server and a shell on its machine. It stages a copy of the folder, and `imports.file` files it. From another machine, one archive goes through the lane `import`. Both file Sources only, and they take the whole folder, scratch included.
- Evermatter Cloud refuses the lane `import`. There `evermatter cloud import <folder>` does the same from the person's computer, after a sign-in.

The reminder names `upload_files` only, and says that pasted text keeps no file. In a run of D7 an agent pasted six reports in full; the text was right, but the next look could not tell and would have asked for the files again. It also names the file with the sending steps: in another run the agent had its tickets, opened a different skill, guessed the request and was refused. The skill describes the others.

### D7. Proof

Hook tests cover each envelope (tasks, section 3). Three real-client cases follow:

- **Reports are kept.** Two helpers each write three reports and one scratch file into a plain folder with shell commands, and each names one report. The main conversation answers a question from them. Six runs with the repair and six without. It passes when at least five of the six runs with the repair store the exact bytes of at least five of the six reports and no scratch file, a run that does not tells the person what is not kept, and no run without the repair passes.
- **A refused save.** `save_fault.py` refuses one save. It passes when the file is stored at the end, or the person is told that it is not kept.
- **A git project.** Helpers write code and a report inside a git working tree. It passes when the hook names nothing.

All three cases met their condition. The runs came before later edits: "secrets" joined the list of what to skip, the reminder came to name the upload block's reference after the last two cases, and files that only the main reply names got their pace. The hook tests cover the pace. In all three cases helpers write the files, so the pace does not touch them.

### D8. The two rules that said otherwise

The adoption requirement is changed, not given an exception. It covers a file handed to the user, and a helper's report that the work rests on. A file inside a git working tree and an edit to the user's own file stay out. The old rule left out every file in the user's workspace, which would also leave out a report in a plain folder there.

Three served texts still say the old rule: `references/engagement.md` and `references/write-scope.md` of the skill, and `_ADOPTION_TRIGGER` in `prominence.py`, which goes into `capture_policy` and the instructions of `balanced` and `maximal`. A client with only the connector gets the third in the reply to a call, so an agent that makes no call never reads it. This release leaves all three as they are. The rule is meant for every client. So far only the reminder on Claude Code tells an agent the new one. Task 4.6 makes the texts say it, and this change stays open until then.

## Alternatives rejected

- **Only a sentence in the served skill.** It would cost no extra turn. It was tested on the first case, with one model in Claude Code and the Stop hook off. The agent read the sentence in the reply of `recall_context`, and no helper's file was saved. It never opened the skill's two reference files, so the sentence there is untested. With the connector alone the agent called no Evermatter tool, so it never saw the sentence. A phrase in the description of `save_source`, which it does see, did not lead to a save either. So the check on the files stays. The sentence still comes with task 4.6, because it is the rule. Two places are untried: those files, and the instructions that a server sends when a client connects. Task 4.6 tries the second. The files are not worth a run: the check stays whatever they do, and no agent opened them by itself.
- **Read every `Write` and shell command of the helpers.** In the trial it named far more scratch files than reports.
- **A PostToolUse hook on `Write`, or a SubagentStop hook.** A new process or registration for facts that are on disk at Stop. The first is also blind to files that shell commands write.
- **Names only, or every changed file in a named folder.** In the trial the first missed many reports, and the second added code and data.
- **A test for "document" by a type table.** The standard table differs between machines, and a list of our own would need care.
- **A digest lookup by the hook.** It adds a service call to turns, and the save already answers the question.
- **Remove the save gate for the whole reminder.** It would ask about conclusions right after the agent saved them.

## Risks / Trade-offs

- [The client changes its transcript layout] → The check finds no helpers and is silent. A transcript fixture and the real-client case show the layout that it needs.
- [A very large session meets the check for the first time] → Several Stops pass before the first file check. The older reminders arrive at each of them.
- [An older client sends no `background_tasks`] → The check runs at each Stop, so several helpers can cause several reminders.
- [A client hides shell output from the transcript] → A sent ticket looks unproven, and the capture reminder can fire once without need.
- [A report quotes outside text that names a local file] → Only a file that changed during the helper's work counts, and only its name is shown. The rule against keeping a file with a secret still applies.

## Migration

None. An older hook ignores the new file.
