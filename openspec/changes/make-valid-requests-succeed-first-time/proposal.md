## Why

A valid request should succeed the first time, for the person and for the agent. Today a request can fail although its meaning is clear: a label in the plural, a column named almost right, a reply that is larger than its limit. The agent then asks again, and sometimes the person has to help.

Three gaps let this return after each repair:

- No rule says on which grounds an input may be refused. Each check decides alone.
- The service counts a tool call as a success when it returns a reply, also when the reply says that the save failed or is not confirmed. The count cannot show whether the product improves.
- A kind of failure has no rule for when it is closed, so the same kind returns under another message.

## What Changes

- Name the only grounds on which Evermatter may refuse an input. Each refusal code declares one ground, and a test fails for a new code without one.
- Accept an input that has exactly one meaning, and say in the reply which reading was used.
- Answer a read with what fits and name what was left out. Do not refuse it for its size.
- Retry a temporary fault inside the request's own time budget before the reply reports it.
- State in every reply to a save whether it is done, not done, accepted or not known.
- Count calls by that outcome, without content, so that an unconfirmed or failed save is not counted as done.
- Define when a kind of failure closes and when it opens again.
- Add a short section with these principles to `AGENTS.md`.

## What Does Not Change

- A check that protects data, privacy or a decision of the person stays.
- `land-every-valid-save` keeps its rules for the argument checks of saves. `settle-unknown-save-outcomes` keeps its rules for saves whose outcome is not known.
- Changes that already repair one kind of failure keep their own specifications.

## Impact

- New capability: `request-success`.
- Code: the tool outcome counters in `src/evermatter/command_surface.py` and `src/evermatter/server_rest.py`, one data file with the ground of each refusal code, and one guard test.
- Cost: a new refusal code needs one line in that file. When the test is wrong, the developer who adds the code pays with that line. No person and no agent sees the test.
