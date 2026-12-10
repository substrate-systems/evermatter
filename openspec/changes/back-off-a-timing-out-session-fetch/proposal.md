## Why

In native MCP activation mode the prompt hook asks the service for the session context before every prompt, inside a wall budget of under a second. On a slow service that request can outlast the budget. The hook then abandons it at the deadline, so each prompt waits the whole budget and gets nothing. The continuity token is saved only from an answer that arrives inside the budget, so a service that stays slower than the budget never gets a warm request, and every later prompt waits the same way.

## What Changes

- After two session-context fetches in a row time out, the hook pauses the session's fetch for one minute, then tries once. Each further timeout doubles the pause, up to ten minutes. An answer inside the budget ends the run, and so does a compaction. A prompt that skips the fetch logs `session=skipped` and otherwise behaves as a timeout.
- The back-off removes the wait. It does not bring the map, stance and skills blocks to a session whose service answers slower than the budget. On such an install native session context does not arrive at all, today and after this change. No change owns that latency yet; it is deferred (`design.md`), and this change does not fix it.
- `scripts/context-footprint.py` models native MCP mode beside the reminder mode it already models.
- The user note says what a person notices: a slow memory service no longer delays every reply.
- This change also carries the archive of `deliver-capture-reminder-next-turn`, whose trial ended with `stop` kept as the default. The archive adds its requirement to the canonical `agent-bootstrap-contract` spec and moves its strict-baseline key.

The activation text keeps going out in full on every prompt. A once-per-session text was compared with it on real models and was not shown to be safe (`design.md`), so it is not part of this change.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `retrieve-inject-hook`: "Native activation injects changed session context" fetches unless the session's fetch is paused, and an added requirement holds the back-off.
- `agent-bootstrap-contract`: gains the archived capture-reminder delivery requirement.

## Impact

- `src/evermatter/_hooks/exomem_retrieve_nudge.py` and `exomem_continuation_checkpoint.py`, with their committed copies under `plugins/claude-code/` and `plugins/cloud/generated/`. The checkpoint hook clears one more per-session file on a lifecycle event.
- `scripts/context-footprint.py` and `tests/test_native_session_context.py`.
- `openspec/changes/archive/2026-12-09-deliver-capture-reminder-next-turn/`, `openspec/specs/agent-bootstrap-contract/spec.md` and `openspec/strict-baseline.json`.
- No tool schema, service route or stored data changes. Clients without hooks are unaffected.
