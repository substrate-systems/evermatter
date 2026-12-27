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
  forwards it as inter-agent communication. In the third, helpers send
  their own reports. The terminal row is independent of these transports.
  [Status](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/agent/status.rs)
  [Notification](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/context/subagent_notification.rs)
  [Completion delivery](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/src/agent/control/completion.rs#L97-L134)
- `PatchApplyEnd` can name changed paths in its `changes` map when that
  event is kept. Shell execution has no structured list of files written.
  The check uses the final text for file names, including shell-written
  reports. For saves, the rollout's `response_item` rows carry function and
  custom tool results. The output body can be a string or content items,
  including MCP text and printed shell receipts.
  [Patch event](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/protocol/src/protocol.rs#L4298)
  [Retention policy](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/rollout/src/policy.rs#L139-L199)
  [MCP conversion](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/protocol/src/models.rs#L2159)
  [Tool output body](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/protocol/src/models.rs#L2382)

## Decisions

Use the existing root Stop. Discover helpers from rollout metadata within the
local sessions directory from the root's rollout date onwards. Inspect
unrelated rollout headers for provenance and read tool results and terminal
events only from rollouts that belong to this session. Track each selected
rollout's cursor so a long log can be read across Stops. A running helper or
partial row delays the reminder. An already-held Stop can advance the cursors
and collect proof without issuing another reminder.

Only names in successful helper terminal text qualify. Reuse path extraction,
hashing, receipt recognition, private state and the two-reminder limit from
`_FileCheck`. Resolve relative paths against the helper's recorded working
directory. Require a known creation time after the root session began. Skip the
client's own directories, temporary paths, hidden paths and Git working trees.
The assistant applies the existing reminder's instructions about scratch files,
secrets and code. Candidate file bytes are used locally for hashing.

Keep the existing 1.5-second look and 2.5-second outer deadline. Store cursor,
receipt and naming state beside the root transcript using the hook's private
writer. The check makes no service request, and an unavailable or unreadable
log produces no file reminder.

Two broken records must not silence the check for good. A call whose arguments
are no JSON names no upload and is passed over. A log with no whole first row
can be a helper that just started, so the check waits; once nobody has written
to it for ten minutes, the check passes over it.

## Limits

The public client schema does not promise a stable rollout format or that
every connector receipt reaches it. Code-mode calls whose receipts stay
inside the cell, tickets without a logged call association, and activity in
archived, compressed or remotely hosted rollouts are outside the evidence
used here. A report that appears after the last root Stop needs a later Stop
to be checked. The fixture tests exercise the local format and do not prove
delivery against a live client, model or server. Creation times cannot
distinguish a newly recreated file from a newly written report, and the
check does not classify report contents or detect remote filesystem mounts.
