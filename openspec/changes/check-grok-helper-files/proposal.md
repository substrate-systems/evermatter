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
- The check is active from the release on for everyone at `balanced` or
  `maximal`. No switch holds it back until the run on a real client (task 2.1).
  A wrong firing costs the person one held turn. The assistant gets a reminder
  that names a file by its name and folder, and can then save a file that was
  kept already, save one that the person did not want kept, or tell the person
  that a kept file is unsaved. A file is named at most twice. A check that
  wrongly stays silent costs what the client costs today: the file is not kept.

## Impact

- Affected spec: `agent-bootstrap-contract`.
- Affected surfaces: Grok Build's capture hook and plugin documentation.
