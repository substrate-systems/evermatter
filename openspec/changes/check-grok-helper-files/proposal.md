## Why

Grok Build can hand a helper's work back to the main agent as a file. The
existing capture and episode reminders can leave that file behind even when
the agent saves its conclusions.

## What Changes

- At a normal root Stop on Grok Build, check for files named by finished
  helpers and ask about those whose storage the session cannot prove.
- Run at `balanced` and `maximal`, and join an existing reminder when one is due.
- Use the existing Stop registration, bounded file check, receipt rules and
  private list. The check reads local session records and sends only names.
- Announce the check to users once a run on a real client has shown it.

## Impact

- Affected spec: `agent-bootstrap-contract`.
- Affected surfaces: Grok Build's capture hook and plugin documentation.
