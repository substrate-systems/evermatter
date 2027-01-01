## Why

A valid request should succeed the first time, for the person and for the agent. Today a request can fail although its meaning is clear: a column is named almost right, or a reply shows a field that a query then refuses. The agent asks again, and sometimes the person has to help.

Three gaps let this return after each repair:

- A query refuses a column name that has only one possible meaning, and refuses the id that its own replies show.
- The tool counter counts a call as a success when it returns a reply. An accepted save whose end is still open, and a reply that reports a failed save, count as success. The count cannot show whether the product improves.
- No rule says when a kind of failure is closed, so the same cause returns under another message.

## What Changes

- Define when a column name in a query has exactly one meaning, and answer with that column.
- Answer a query without a column that the collection does not have, and say so first, when the name only asks for a column to return.
- Let a query use the id of a row that the replies of its collection show.
- Let six reads that cannot run without one field take that field under a longer or shorter name, such as `file_path` for `path`.
- Count each tool call by the outcome that its result states, in a new counter without content.
- Define when a kind of failure closes and when it opens again.
- Add a short section with the principles to `AGENTS.md`. A reviewer uses it as a checklist.

## What Does Not Change

- A save's reply states its outcome as `mutation-terminal-contract` says. Saves with an unknown outcome stay with `settle-unknown-save-outcomes`.
- Labels of saves, recall limits, date filters and retries keep their own changes. How a label is read is not decided here. The definition of a typing slip in this change holds for query columns only.
- A near spelling of an argument name is refused and SQL text matches exactly, as `make-agent-calls-hard-to-misuse` and `governed-sql-queries` say. The six reads above are the only exception. A tool may still declare a second name for a field, as `read_page` does with `path` and `ref` for `page`.
- A privacy class is never read from a near spelling here. `sensitivity-classification` decides what an unknown class does.

## Impact

- New capability: `request-success`.
- Changed capability: `command-surface`, one added requirement: a recall that a hook sends names the tools of the agent that reads it.
- Code: one function that reads the outcome of a call, used in `src/evermatter/command_surface.py`, `server.py`, `server_rest.py` and `read_door_control.py`.
- Code: `src/evermatter/public_surface.py` holds the list of the six reads.
- The existing counter stays as it is, because saved totals would otherwise mix two meanings.
