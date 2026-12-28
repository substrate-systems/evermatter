## Verified client contract

The source revision is [Grok Build 2bdd1d6a](https://github.com/xai-org/grok-build/tree/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8).
Its version crate defaults to [1.0.45](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-version/Cargo.toml#L1-L5)
and the [release build injects its version](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-version/src/lib.rs#L9-L17).
The [marketplace guide](https://github.com/xai-org/plugin-marketplace/blob/dd067d5cc476abc4c5dbc845c71fe185a956f559/README.md#L22-L33)
identifies the plugin hook entry point.

- The root `Stop` with `reason: "end_turn"` can continue the turn with
  `decision: "block"` or feed text to the model through
  `hookSpecificOutput.additionalContext`. Both reach the model and are cut at
  the same length. The person sees a block as "Stop blocked by hook" and the
  other as feedback. A file reminder reports no fault, so it goes as feedback.
  `stopHookActive` marks a continuation,
  and `backgroundTasks` lists active helpers. [Stop gate](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/acp_session_impl/stop_gate.rs#L200-L362) · [Feedback](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-hooks/src/dispatcher.rs#L390-L417) · [Length](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-hooks/src/event.rs#L248)
- `transcriptPath` points to `updates.jsonl` under
  `sessions/<encoded-cwd>/<session-id>/`. Each line contains a Unix-seconds
  timestamp, a method and parameters containing the update. The session's
  `summary.json` holds its precise creation time as `created_at` at the top
  level, and its cwd as `info.cwd`. A helper has the
  same log layout, located by the child session ID and cwd in the parent's
  `subagents/<id>/meta.json`. [Transcript path](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/compaction.rs#L516-L531) · [Envelope](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/storage/mod.rs#L718-L751) · [Summary](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/persistence.rs#L1150-L1171) · [Info](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shared/src/session/info.rs#L4-L8) · [Child metadata](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/agent/subagent/handle_request.rs#L910-L942) · [Cwd encoding](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-config/src/paths.rs#L58-L93)
- A blocking helper returns its output in the tool result. A background
  completion can wake the parent with a reminder. The parent's
  `subagent_finished` can carry the full final text. The child completion
  code also writes successful non-empty final output to `output.json`
  before it records completion in `meta.json`. Use that pair for both
  kinds of helper. [Task result](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-tools/src/implementations/grok_build/task/mod.rs#L744-L767) · [Parent notification and wake](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/agent/subagent/spawn.rs#L392-L435) · [Durable completion](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/agent/subagent/handle_request.rs#L2208-L2213) · [Output schema](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/agent/subagent/mod.rs#L2289-L2321)
- A write puts the path in `locations[].path` of its tool call update. A
  completed MCP or shell call keeps its result in `rawOutput`, with its
  arguments in `rawInput` on an earlier update. A command in the background
  prints into the result of the call that asks for its output. Those tool
  results supply proof of storage. The write location is useful for display. Eligibility
  follows the file name in the helper's final text. [Write location](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/acp_session_impl/tool_calls.rs#L2599-L2606) · [ACP conversion](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/acp_conversion.rs#L241-L340) · [Background output](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/common/xai-tool-types/src/task.rs#L818-L874)

## Decisions

Both finished text and storage proof are available. Follow the local logs
incrementally and read receipts from the root and finished children before
naming any file. Keep the existing size and time limits. An incomplete or
unreadable log leaves the check quiet, and a continued Stop reads receipts
without naming any file.

A row that the client still writes can hold a receipt, so the check waits for
it. A finished row above the size limit, or one that is no JSON, is skipped: to
wait for it would silence the check for the rest of the session. So is a row
of a shape that the check does not know, such as an envelope without `method`.
A helper that died leaves its last row unfinished for good: once nobody has
written to a log for ten minutes, the check stops waiting for that row. Each
Stop at which the check passed something over, or ended on a fault, adds one row
to the hook's log with the kinds and their counts, and no name of a file or a
folder. A receipt
counts whatever the exit code of the command that printed it, because a later
step can fail after a save.

Use the shared path and receipt rules with the child's cwd and the root
session's creation time. A file created in the session can precede its helper. Require a known creation time and exclude hidden
paths, git working trees and every temporary folder that the hook knows,
because a helper can use `/tmp` while `TMPDIR` names another. A file must be named
in the helper's final text. The agent applies the shared reminder's judgement
about scratch files, program code, secrets and files the person already had.

## Limits

The check has not run on a real client, and it is active all the same (see the
proposal). Its records were read in the source above, and the tests write
invented logs with the fields of those structs, whose lines the test file names.
Until task 2.1 passes, no user note or guide says that Grok Build reminds. Access of the installed plugin to the private list,
the timing of a completion relative to the Stop, and releases with another
on-disk format are open until then.

A receipt that no result shows stays unknown, and its file can be named: one in
a skipped row, one that the client cut, or one of a background command whose
output nobody asked for. Four more cases:

- The client marks a command that ran out of time or was ended by a signal as
  failed. The check reads no result of a failed call, so a receipt that such a
  command printed before it ended is not counted.
- A save can take its arguments from a file (`tool_input_file`, or `file`) and
  not from the call. The check then does not learn which file the ticket is for,
  and the answer to that ticket proves nothing. A receipt with the file's digest
  still counts.
- A row in an envelope that the check does not know, such as one without
  `method`, is passed over. A receipt in it is not counted.
- A helper that died can leave its last row unfinished. The check waits ten
  minutes for it and then goes on without that row.

A file anywhere under a folder with a `.git` entry is left out, so a helper that
writes its report into the repository it works in gets no reminder for it. A
file counts only with a known creation time after the session began: where the
platform or the file system reports none, the check is silent for the whole
session, and the hook's log does not say so. A log that became shorter than the
part already read stops the check until it is longer again.
