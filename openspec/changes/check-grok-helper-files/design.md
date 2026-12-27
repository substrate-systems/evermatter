## Verified client contract

The source revision is [Grok Build 2bdd1d6a](https://github.com/xai-org/grok-build/tree/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8).
Its version crate defaults to [1.0.45](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-version/Cargo.toml#L1-L5)
and the [release build injects its version](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-version/src/lib.rs#L9-L17).
The [marketplace guide](https://github.com/xai-org/plugin-marketplace/blob/dd067d5cc476abc4c5dbc845c71fe185a956f559/README.md#L22-L33)
identifies the plugin hook entry point.

- The root `Stop` with `reason: "end_turn"` can continue the turn with
  `decision: "block"` or feed text to the model through
  `hookSpecificOutput.additionalContext`. Use the latter for a file reminder
  because it carries the longer text. `stopHookActive` marks a continuation,
  and `backgroundTasks` lists active helpers. [Stop gate](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/acp_session_impl/stop_gate.rs#L200-L334) · [Feedback](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-hooks/src/dispatcher.rs#L390-L416)
- `transcriptPath` points to `updates.jsonl` under
  `sessions/<encoded-cwd>/<session-id>/`. Each line contains a Unix-seconds
  timestamp, a method and parameters containing the update. The session's
  `summary.json` holds its precise creation time and cwd. A helper has the
  same log layout, located by the child session ID and cwd in the parent's
  `subagents/<id>/meta.json`. [Transcript path](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/compaction.rs#L516-L531) · [Envelope](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/storage/mod.rs#L718-L751) · [Summary](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/persistence.rs#L1150-L1171) · [Child metadata](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/agent/subagent/handle_request.rs#L910-L942) · [Cwd encoding](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-config/src/paths.rs#L58-L93)
- A blocking helper returns its output in the tool result. A background
  completion can wake the parent with a reminder. The parent's
  `subagent_finished` can carry the full final text. The child completion
  code also writes successful non-empty final output to `output.json`
  before it records completion in `meta.json`. Use that pair for both
  kinds of helper. [Task result](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-tools/src/implementations/grok_build/task/mod.rs#L744-L767) · [Parent notification and wake](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/agent/subagent/spawn.rs#L392-L435) · [Durable completion](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/agent/subagent/handle_request.rs#L2208-L2213) · [Output schema](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/agent/subagent/mod.rs#L2289-L2321)
- A write puts the path in `locations[].path` of its tool call update. A
  completed MCP or shell call keeps its result in `rawOutput`, with its
  arguments in `rawInput` on an earlier update. Those tool results supply
  proof of storage. The write location is useful for display. Eligibility
  follows the file name in the helper's final text. [Write location](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/acp_session_impl/tool_calls.rs#L2599-L2606) · [ACP conversion](https://github.com/xai-org/grok-build/blob/2bdd1d6a6369de0e8c68132ea4539e9abd9e14a8/crates/codegen/xai-grok-shell/src/session/acp_conversion.rs#L241-L340)

## Decisions

Both finished text and storage proof are available. Follow the local logs
incrementally and read receipts from the root and finished children before
naming any file. Keep the existing size and time limits. An incomplete or
unreadable log leaves the check quiet, and a continued Stop reads receipts
without naming any file.

Use the shared path and receipt rules with the child's cwd and the root
session's creation time. A file created in the session can precede its helper. Require a known creation time and exclude hidden
paths, git working trees and the temporary directory. A file must be named
in the helper's final text. The agent applies the shared reminder's judgement
about scratch files, program code, secrets and files the person already had.

The session format is verified against source and the tests use hand-made
logs. Live plugin access to the private list, notification timing relative
to the Stop, and releases with a different on-disk format still need client
verification.
