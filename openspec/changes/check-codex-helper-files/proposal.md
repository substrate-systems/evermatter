## Why

Codex CLI has a capture hook, but a helper's report can remain unsaved even
after the main agent saves its conclusions. Local Codex rollouts hold the
helper's final text and the tool results that can prove the report was kept.

## What Changes

- At a root `Stop`, check the local rollouts for files named by finished helpers
  and compare them with recorded save receipts. Leave a file out when the log
  shows that it was sent and not whether it was kept.
- Give up to two reminders through the existing capture channel at `balanced`
  and `maximal`. The assistant decides which reports the work rests on.
- Keep the existing hook registrations for both Codex installs.
- Announce the check to users once a run on a real client has shown it. Until
  then it is unverified end to end: the format was read in the client's source,
  the tests write invented logs, and no released client has run it with real
  helpers. It is active all the same for everyone at `balanced` or `maximal`,
  and a wrong firing costs one held turn with a reminder that names a file. The
  guides say that it exists and that nobody should count on it.

## Impact

- Adds a requirement to `agent-bootstrap-contract`.
- Updates the standalone capture hook and its packaged copies.
- Updates the Codex hook guides and the Cloud edition README. No user note.
