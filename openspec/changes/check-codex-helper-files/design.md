## Codex source evidence

The format below is present in the public Codex CLI tags **0.144.3** and
**0.180.0**. It is an implementation format.

- The main turn ends at `Stop`. A helper uses `SubagentStop`, with its own
  `agent_transcript_path`, its parent's `transcript_path`, and its last assistant
  message. A synchronous Stop can return `decision: block` with a `reason`.
  Codex adds the reason as feedback and sets `stop_hook_active` for the
  continuation. The main hook receives no list of active helpers.
  [0.144.3 dispatch](https://github.com/openai/codex/blob/rust-v0.144.3/codex-rs/core/src/hook_runtime.rs#L298)
  [0.180.0 dispatch](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/hook_runtime.rs#L438)
  [Stop input and output](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/hooks/src/events/stop.rs)
  [Continuation](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/session/turn.rs#L957-L997)
- A local main thread and each of its helpers have a JSONL rollout under
  `$CODEX_HOME/sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl`. A Stop may
  have a null transcript path. The row envelope has a timestamp, type
  and payload. The first `session_meta` gives the thread and session
  IDs, creation time, working directory and source. A spawned helper has
  `source.subagent.thread_spawn.parent_thread_id`. The helper's
  `event_msg` with type `task_complete` carries `last_agent_message` after
  its turn ends. The recorder flushes that event.
  [Recorder paths](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/rollout/src/recorder.rs#L1864)
  [Row envelope](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/rollout/src/recorder.rs#L2319)
  [0.144.3 protocol](https://github.com/openai/codex/blob/rust-v0.144.3/codex-rs/protocol/src/protocol.rs#L3014)
  [Helper provenance](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/protocol/src/protocol.rs#L3417)
  [Terminal event](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/protocol/src/protocol.rs#L2518)
  [Terminal event flush](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/tasks/mod.rs#L1033-L1067)
- In 0.180.0, the first agent protocol delivers completed text in the
  `status.completed` member of a `<subagent_notification>`. The second
  forwards it as inter-agent communication. The terminal row holds the text
  in both. In the third, a helper reports through a message tool and its
  final text can be empty.
  [Status](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/agent/status.rs)
  [Notification](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/context/subagent_notification.rs)
  [Completion delivery](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/agent/control/completion.rs#L97-L134)
- `PatchApplyEnd` can name changed paths in its `changes` map when that
  event is kept. Shell execution has no structured list of files written.
  The check uses the final text for file names, including shell-written
  reports.
  [Patch event](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/protocol/src/protocol.rs#L4298)
- Most models call tools from code in an `exec` cell. The rollout holds the
  cell as a `custom_tool_call` with its code, and an output with only what the
  code prints. What the log tells of the calls inside depends on the
  `history_mode` of the first row. A `paginated` log has an `item_completed`
  row for each: an MCP call with its arguments and result, a command with its
  text, status and output. A `legacy` log has `mcp_tool_call_end` for MCP calls
  and nothing for a command. Without a cell, `response_item` rows hold the call
  and its result.
  [Tool mode](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/models-manager/models.json)
  [History mode](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/protocol/src/protocol.rs#L940-L947)
  [Retention policy](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/rollout/src/policy.rs#L139-L360)
  [Items](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/protocol/src/items.rs#L329-L592)
  [Cell output](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/tools/code_mode/mod.rs#L325-L338)
  [MCP conversion](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/protocol/src/models.rs#L2159)
  [Tool output body](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/protocol/src/models.rs#L2382)
- The second protocol forks a helper from its parent by default. The helper's
  log then starts with a copy of the parent's events, with the time of the
  copy, among them the end of each earlier turn. In 0.180.0,
  `subagent_history_start_ordinal` in the first row gives the `ordinal` of the
  helper's own first row. 0.144.3 has neither field.
  [Kept rows](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/agent/history.rs#L249-L305)
  [Marker](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/protocol/src/protocol.rs#L3709-L3714)

## Decisions

Use the existing root Stop, and find the helpers in the logs. The other route is
`SubagentStop`, which both versions run when a spawned helper's turn ends.

What `SubagentStop` would give: the helper's last message and the path of its
log arrive in the hook's input, a struct of the client's hook schema. The check
would need no search through the day's logs, no memory of other sessions' logs
and no rule for a helper that died in its turn, and it would read no report from
a log row. Those are the costliest parts of the chosen route. The search is the
only step whose time grows with what other sessions did, and the report comes
from a format that no schema promises.

What it would not give: proof of a save. No hook input carries the receipts, so
both routes read the root's and the helpers' logs for them: the same rows, the
same doubt about a save inside a cell, the same care for the rows that a fork
inherits. Most of the check's rules are of this kind, and they would stay.

What it would add: a registration for one more event in both Codex installs,
which a person who registered the hooks with `evermatter install-hook` gets only
by running it again; a process start at the end of every helper, at every level;
a place where helpers that end at the same moment leave their reports for the
root's next Stop; and the way from a nested helper to its root, because the input
names the direct parent and that path can be null. The root Stop would also not
know that a helper still runs unless it read the logs all the same.

Neither route has run on a released client.

The decision stands, by a small margin. The proof needs the logs on either
route, so `SubagentStop` would take the format risk from the reports alone, and
it would leave everyone with an older registration without the check. The margin
rests on two things that nobody has measured: whether the search costs Stops on
a real sessions folder (task 1.13), and whether the report rows hold on a
released client (task 1.5). If either fails, move the finding of helpers and
their reports to `SubagentStop` and keep the log reading for proof.

A `codex exec` run gets no held turn from this check, as `claude -p` gets none
from the hook. The root's first row says so in
[`source`](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/protocol/src/protocol.rs#L3331-L3344).
A script that started the run takes the last message as its result, and a held
turn could put the answer to a reminder there. The source did not settle whether
it does, so the check stays out. The person whose scripted run leaves a helper's
report unsaved pays: that run gets no reminder.

Discover helpers from rollout metadata within the local sessions directory from
the root's rollout date onwards. Inspect unrelated rollout headers for
provenance and read tool results and terminal events only from rollouts that
belong to this session. Read the logs that are known already first. Then search,
and remember each log that belongs to another session, because its first row
never changes. A search that runs out of time goes on at the next Stop.

Track each selected rollout's cursor so a long log can be read across Stops. A
running helper or a row that the client still writes delays the reminder. A
finished row above the size limit, or one that is no JSON, is skipped: to wait
for it would silence the check for the rest of the session. An already-held Stop
can advance the cursors and collect proof without issuing another reminder.

Only names in successful helper terminal text qualify. What a helper inherits
from a fork is no report and no proof of its own. Skip the rows before the
marker. In a log without one, a turn that ended before the fork, or at an
unknown time, gives no report. Reuse path extraction, hashing, receipt
recognition, private state and the two-reminder limit from `_FileCheck`. Resolve
relative paths against the helper's recorded working directory. Require a known
creation time after the root session began. Skip the client's own directories,
hidden paths, Git working trees and every temporary folder that the hook knows,
because a helper can use `/tmp` while `TMPDIR` names another.
The assistant applies the existing reminder's instructions about scratch files,
secrets and code. Candidate file bytes are used locally for hashing.

A save that names a file gets a ticket, and a command then sends the file. The
check ties the ticket to the file by the arguments of the save, inside a cell
too. A receipt counts wherever a row shows it and whatever failed after it.

Often the log shows that a file was sent and not what the server answered: the
command wrote the answer elsewhere, or the cell did not print it. A false
reminder about a kept file is worse than a missed one, so such a file is left
out until it changes. In a `paginated` log the doubt needs a command that
succeeded and names the address of a ticket. A `legacy` log has no row for a
command, so a cell is enough that speaks of an upload and calls one of the
client's own tools. An answer that refuses or holds the file ends the doubt. When
the command names no file that exists, the doubt covers every file that the
reports name until then. A ticket that no command used is no doubt. The state
holds no command and no secret of a ticket.

Keep the existing 1.5-second look and 2.5-second outer deadline. Store cursor,
receipt and naming state beside the root transcript using the hook's private
writer. The check makes no service request, and an unavailable or unreadable
log produces no file reminder.

What is broken or abandoned must not silence the check for good. A call whose
arguments are no JSON names no upload and is passed over. A finished row of a
shape that the check does not know is passed over alone, and so is a whole first
row of another shape. A log that nobody has written to for ten minutes counts as
abandoned: the check stops waiting for its first row, for its last row and for
the end of its helper's turn. A helper that is only silent for longer, inside one
long command, is read again as soon as it writes. Until then a reminder can come
before its report, and its files are named when it ends.

Each Stop at which the check passed something over, or ended on a fault, adds one
row to the hook's log: the kinds and their counts, and no name of a file or a
folder. A wait is counted once. A fault that returns at every Stop adds a row at
every Stop, and the log has no size limit.

## Limits

The public client schema does not promise a stable rollout format or that
every connector receipt reaches it.

Saves from inside a cell are the normal case. In a `legacy` log the check
usually cannot tell whether such a save worked, and it stays silent about that
file, also when the save failed. A `paginated` log settles most of them.

The largest gap is the git working tree. A file anywhere under a folder with a
`.git` entry is left out, because the check cannot tell a report from the code
beside it and the repository's own history keeps what is committed. A helper
that writes its report into the repository it works in, which is the usual
place, gets no reminder for it.

A file counts only with a known creation time after the session began. Where the
platform or the file system reports no creation time, no file counts: the check
is silent for the whole session, and the hook's log does not say so.

The design does not establish which `history_mode` a released client writes for
a new session. The tests write both, and task 1.5 records the mode of its run.

A file that was sent while no log shows the answer is dropped from the reminder
without a word. That sets this check against the rule that an unknown outcome
stays visible. The reminder is the check's only way to the person, and it holds
a turn: to name a file that is probably kept makes the assistant send it again or
report it as unsaved, and in a `legacy` log that would happen at most saves. A
check that is wrong in the normal case is turned off, and then it protects no
file. Silence was chosen for that reason. Its price: when such a send failed,
nobody is told. The file stays in the private list with its `unsure` mark, and is
named once its bytes change. The hook's log does not count these files.

Some kept files can still be named. A receipt in a skipped row, or one that the
client cut, stays unknown. So does a send by a script of the assistant's own that
does not show the address, a send that still runs at the Stop, and a save that
another session made, because the check reads only its own session's logs.

The Stop was not timed. The clock ends a look after 1.5 seconds and a test runs
with that limit, but how much of it a real sessions folder uses, cold and warm,
is unmeasured (task 1.13). The memory of other sessions' logs belongs to one
root, so each new root opens the first row of every log from its day onwards
once. A memory that roots share would save that, at the price of one more file
that several sessions write at the same time and that somebody must prune.
Scripted runs start the most roots, and they no longer search at all. If the
timing shows that the search costs Stops, share the memory or let `SubagentStop`
find the helpers.

Workers of the third agent protocol are not covered: they report through
messages, which the check does not read. Archived, compressed and remotely
hosted rollouts are not covered either. A report that appears after the last root Stop needs a later Stop
to be checked. The fixture tests exercise the local format and do not prove
delivery against a live client, model or server. Creation times cannot
distinguish a newly recreated file from a newly written report, and the
check does not classify report contents or detect remote filesystem mounts.
