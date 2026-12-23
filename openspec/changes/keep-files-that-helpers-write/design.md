## Context

The Stop hook `evermatter_capture_nudge.py` runs at the end of each turn. It reads the last part of the main transcript and decides whether to send one short reminder. It has never opened a helper's transcript.

### Facts checked in the code

- `_latest_turn` reads a bounded tail of the main transcript and stops at the last user row that has text. The notice that a background helper finished is such a row, so a "turn" can start after the helper's work.
- `_handed_over_file` accepts only a successful `Write` of the main conversation whose file name stands in the reply.
- `_stop` returns before any reminder when the turn has a successful save. It returns at once on a continued Stop (`stop_hook_active`).
- With next-turn delivery the hook leaves a marker without text. The prompt hook then adds the fixed capture reminder.
- `save_source`, `save_evidence` and `upload_files` recognise a file by its SHA-256. The reply says `already_stored` and nothing is written. Evidence is matched inside its own scope and category family. When the lookup cannot answer, a Source is stored again with a warning.
- No read-only call answers "is this digest stored". The lookup runs only inside a save.
- `upload_files` takes at most eight files per call. The upload block sends one file per run and can be run again.

- `duplicates.sources_by_url` finds the Sources of an address with one indexed read. It compares the canonical form, drops replaced Sources and pages that the caller may not read, and keeps "none" and "the index cannot answer" apart. `sources_by_url.lookup` wraps it for `evermatter save` and adds settings that this change does not need.
- `semantic_writes._structure_suggestion` runs after a compiled write has returned. It holds no lock, knows the page before an edit, and can fail without harm to the write. New notes, edits and observations pass there.
- `markdown_regions.external_links` returns Markdown links only. It does not see a bare address in prose.
- The HTTP service is stateless. It gives a call no lasting session ID, so it cannot know which calls belong to one conversation.

### Facts seen in real Claude Code transcripts

- Helpers write `<session>/subagents/agent-<id>.jsonl`, beside the main `<session>.jsonl`. Helpers of a workflow run write into `<session>/subagents/workflows/<run>/`.
- Each row has `timestamp` and `cwd`. The first row's time is close to the start of the helper.
- A helper's last assistant message is its report. It is plain text, or the input of a report tool. The tool differs: a helper that hands back uses one, and a workflow step with a fixed output shape uses another.
- Helpers often write a report with a shell command, not with `Write`.

### Assumptions that need a test on a live client

- The Stop payload has `background_tasks`, and a running helper or workflow stands in it with the type `subagent` or `workflow`. This is from the client's public documentation.
- A helper's last row is on disk when the Stop hook of the main conversation runs. The documentation says that transcripts are written asynchronously.
- The Stop payload has `last_assistant_message`. The hook already uses it and falls back to the transcript.

## Goals / Non-Goals

**Goals:** name the unsaved reports that the work rests on, once, at the first quiet moment. Use only files on disk. Call no service from the hook. On every client, name a cited address that no Source holds, at the save that cites it.

**Non-goals:** a perfect list of every file that a session wrote, a check on other clients, and a new way to upload.

## Decisions: hook half

### D1. Learn from reports, at Stop

A **report** is the last assistant message of a helper: its text and every string in its tool inputs. The hook reads the strings, not the tool's name, so both report tools work without a list. The reply of the main conversation is a report too.

At a Stop that is not continued, on Claude Code, at `balanced` or `maximal`:

1. If `background_tasks` shows a running `subagent` or `workflow`, do nothing. A finished helper wakes the conversation, so a later Stop follows. One reminder then covers all helpers.
2. List the helper transcripts of this session that changed since the last look, oldest first. Read the first row and the last 64 KiB of each.
3. Stop after 200 transcripts or two seconds. Store the change time of the last transcript that was read. The next Stop continues there.

A last look that is missing means that the session has not been checked yet, so all its helpers count.

### D2. Which files count

A path in a report is resolved against the helper's `cwd`. A bare file name is also tried in each folder that the same report names. A **named file** counts when all of these hold:

- it is a regular file that is not empty, not hidden and at most 32 MiB;
- it changed after the helper started. For the main reply: after the last look, or after the session started;
- it is not inside a git working tree (no parent folder holds `.git`);
- it is not below the client's own configuration folder, which the hook derives from the transcript path.

**Neighbours** of a named file count too: files in the same folder, not below it, with the same file name extension, that pass the same four tests. A report often names its main file or its folder and leaves out the rest. The root folder, the home folder and the temporary root have no neighbours. The hook lists at most 2,000 entries of a folder.

There is no list of file types and no list of words. The extension is only compared with that of the named file.

| Wrongly included | Cost |
| --- | --- |
| A helper names program code or data outside git. Its neighbours follow. | A few names in one reminder. The text tells the agent to skip scratch and program code, and the reminder counts files by extension. |
| A helper names a log or a settings file that it read and that another program changed meanwhile. | One name in one reminder. |
| A draft that a later report replaced lies beside it. | The agent decides. At worst one extra Source. |

| Wrongly left out | Cost |
| --- | --- |
| A report that no helper and no reply names, with no named neighbour of its type. | Not kept and not mentioned, as today. |
| A report inside a git working tree, tracked or not. | Not mentioned. The file stays in the project, where the adoption rule already leaves files to the project. |
| A file deleted before the Stop. | Lost, as today. |
| Files of helpers that still run when the person closes the session. | Not mentioned, unless the session is resumed. |
| Files from a second session or a program outside this one. | Not mentioned. |

This rule was tried on a private list of report files. Names alone missed many of them. Neighbours of the same type found most of those. The rule was chosen with that list in view, so the list is no independent proof. The real-client run in D7 is.

### D3. What the reminder says

The text is fixed, apart from the list:

> [Evermatter file check] Files written for this work that no save here names yet: LIST. Keep each one that the work rests on, as saving_without_asking says: upload_files, eight per call, as source, or as evidence for proof. Skip scratch and program code. Keep each outside page or paper that a conclusion cites too: save_source with its url. Tell the user which files could not be kept.

LIST has at most three folders. Each has its path, the number of files per extension, and the first names, at most eight names in all. Example: `"/work/tides": 12 .md (harbour.md, gauges.md, +10)`. More folders become one count. A path is cut to 160 characters and a name to 80. Both are JSON-quoted without control characters, because a file name is outside text that enters the agent's context.

The fixed text has a ceiling of 480 bytes and the list one of 900 bytes. Names are left out until the list fits. A test asserts both.

The reminder uses the channel and preamble of the capture reminder. When both are due, one Stop carries both, the file check first. When an episode ask is due, the file check joins it in the same way. The turn continues once. The continued Stop returns at once, as today, so the check cannot loop.

With next-turn delivery the marker carries the text, and the prompt hook adds that text. A marker that is dropped for its age drops its file names too.

### D4. Once per file, and never for a file that was saved here

The hook keeps one small state file per session: the time of the last look, and the short SHA-256 digests of the files that it named, at most 2,000. Bytes that were named once are never named again, also after a move or a copy. New bytes at the same path count as a new file.

A file is not named when a successful Evermatter call in the part of the transcript that the hook already reads carries its path or its digest. `save_source` takes the path and `upload_files` takes the digest. If the hook misses such a call, the cost is one name too many.

The file check ignores the cooldown and the save gate. It is bounded by "once per file" instead. If the state file cannot be written, the hook stays silent, because a reminder that it cannot remember would repeat.

### D5. Already stored, and a busy service

The hook never asks the service. A file that an earlier session stored is named once. The save then answers `already_stored` and writes nothing. That is one call for each file and only when the agent acts on a reminder.

If the service is busy, the save or the upload block says that the file is not kept or that the result is not known. The agent retries as that reply says, and it tells the person which files are not kept. The hook does not name the file again. This has a cost: an agent that ignores both the refusal and the instruction loses the file silently. Queuing a refused save belongs to the save path, not to this hook.

### D6. Many files

The closest things that exist today:

- `upload_files` with eight files per call, and a shell loop over the upload block with the tickets of that call. A hundred reports take thirteen calls. Each file gets its own Source or Evidence page.
- The import route: one archive through the lane `import`, then `imports.file`. One upload for the whole folder, and stored bytes are not stored again. The gap: it files Sources only.
- `evermatter attach`, one file per call, on the machine of the service.

No addition is needed. The reminder names `upload_files`. The skill already describes the import route for a folder.

### D7. Proof

Hook tests build invented transcripts for each envelope and check what is named (tasks, section 3). One real-client run compares the hook with and without this change on an invented research task: two helpers each write three reports into a plain folder with shell commands, and hand back one of the names. The main conversation answers a question from them. The measure is the share of the six files whose exact bytes are stored at the end, without a request to keep them. The run also counts files stored that the task calls scratch.

### D8. Clients without this hook

One sentence in the engagement reference: a report that a helper hands to the main agent, and that the work rests on, is kept like a file that is handed to the user.

## Decisions: server half

### D9. Name the address in the reply of the save

After a new note, an edit or an observation commits, the service takes the web addresses in the text that this write added to the page. It reads Markdown links and bare `http` and `https` addresses in prose, not those in code. For each address it asks `duplicates.sources_by_url`. Any live Source that holds the address counts, also one that keeps only the link, because the rules for paid pages chose that.

The reply gets one field, `unsaved_addresses`, with the addresses and this text:

> No Source that you can read holds these addresses. If the person gave you the text, or you or a helper read it and this note rests on it, keep it with save_source: its title, url and text, or the url alone to fetch the page. Otherwise ignore this.

At `advisory` the text says "offer to keep it". At `off` the field is absent. The text has a ceiling of 320 bytes, and an address is cut to 300 characters. The main outcome sentence of the reply does not change, so the person sees no new message.

A queued save gets no line, because its reply leaves before the commit. A Source, an Evidence page, a Record, a plan item, an entity page and a recap get none either: their addresses are data, not support for a conclusion.

### D10. Cost on the save path

A write whose added text has no `://` costs one string search. Otherwise the service parses the added text and makes at most eight indexed reads. This runs after the commit and holds no lock. A time limit of 50 ms ends it, and then the reply names only what is already found. If the index cannot answer, the reply names nothing. It never starts a rebuild for this line and never waits for one.

Task 5.1 measures the lookup on a large invented vault before the build. If the 95th percentile of the whole step exceeds 20 ms there, the step moves to the existing deferred advisory work, and the line then appears only where a client reads that result.

### D11. Addresses that are not sources

A pull request, a shop page and the person's own site look like any other address. The service has no list of hosts and does not guess. What limits the cost:

- The text is a condition that the agent checks. It knows whether it read the page.
- An address without a path and a query is a site, not a page, and is skipped. So is a local host: an IP address that is not public, or a host name without a dot.
- Purchases and contacts live in Records and entity pages, which get no line.
- After three named addresses of one host without a Source, that host is quiet while the memory of D12 lasts.

The cost of a wrong line is about a hundred tokens in one reply. At worst the agent saves a page that nobody needs, which the person can remove. The cost of a missing line is an article that is gone when its site changes.

A Source that was saved without its address is not found. The line then asks for something that is already kept. The save answers `already_stored` if the text is the same.

### D12. No repetition

- An address that the page had before the write is never named.
- The service process keeps the addresses that it named, at most 2,000, for 24 hours, by caller and as digests. It does not name them again. This stands in for "once per session", which the stateless service cannot see. A restart or a second service process forgets it, and then an address can be named once more.
- A reply names at most three addresses and says nothing about the rest. The rest are not remembered as named.

### D13. Both halves in one turn

The agent can see an address in a reply and then the general sentence about cited sources in the file check. The sentence names no address, so nothing is named twice.

### D14. Proof

One real-client case without hooks and without helpers: a person pastes an invented article with its address and asks a question, and the talk leads to a saved note. The measure is the share of runs in which a Source holds the article, with and without this half. A second case saves a note about an invented pull request. It must store no Source.

## Alternatives rejected

- **Read every `Write` and shell command of the helpers.** In the trial it named far more scratch files than reports, and it reads whole transcripts at Stop.
- **A PostToolUse hook on `Write`.** One more process for each write in every session, and blind to files that shell commands write.
- **A SubagentStop hook.** A new registration in each plugin edition for facts that are already on disk at Stop.
- **The client's list of files that a shell command changed.** It exists only inside a git working tree and is a beta feature.
- **Names only, without neighbours.** Simpler and quieter, but in the trial it missed many reports.
- **Every changed file in a named folder.** In the trial it added program code and data and hardly any further report.
- **A test for "document" by the standard type table.** The table differs between machines and Python versions, and some do not know Markdown. A list of our own would be one more list to maintain.
- **A digest lookup by the hook.** It adds a service call to turns, and the save already answers the question.
- **Refuse or hold a note that cites an address without a Source.** It stops good notes for a guess about a link.
- **A list of hosts that are not sources.** It is a word list, and it is wrong for a person whose sources are pull requests.
- **Say it in the outcome sentence.** The person would read it at each such save.
- **A stored record of named addresses.** It is one more table and one more write for each save. The memory of the process is enough for a hint.
- **Reuse the structure suggestion field.** Such a suggestion is a review item with a decision. This line needs none, and a reply holds only one of them.
- **Remove the save gate for the whole reminder.** It would ask about conclusions again right after the agent saved them.

## Risks / Trade-offs

- [The client changes its transcript layout] → The check finds no helpers and is silent. The real-client run and a transcript fixture show the layout that it needs.
- [`background_tasks` is missing] → The check runs at each Stop. Several helpers can then cause several reminders, each with different files.
- [A helper or workflow never ends] → The check waits as long as the client reports it as running. The files are named at the first Stop after it ends.
- [A report quotes text from the web that names a local file] → Only a file that changed during the helper's work counts, and only its name is shown. The rule that a file with a secret is not kept still applies.
- [Agents learn to ignore the address line] → The bounds of D11 and D12 keep it rare. The pull request case in D14 measures the opposite fault.
- [Slow disk] → The time limit stops the look, and the next Stop continues.

## Migration

None for either half. An older hook has no state file, and a new state file is ignored by an older hook.
