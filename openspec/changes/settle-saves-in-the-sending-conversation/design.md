## Context

Write intake queues a save, answers at once, and commits later. A save that fails after its answer is reported on later replies through `save_notice`. Today the notice is scoped by client registration (audience, issuer family and client id), and the only session identity that intake records is the login session (`origin_session`), which a cloud client keeps across many conversations.

Sources: Letta's "Evaluating Memory in Production Agents" separates memory use from memory generation; this change is generation hygiene. Arize's tool-span oracle work argues for deterministic checks on tool arguments over answer-only judging, which shapes the proof below.

## Decisions

### Time, not session, scopes the names

A failed save is named in full on owner replies for 15 minutes after its failure is recorded, and on the reply to any call that resends or settles it. After that, every owner reply carries one count line instead: how many saves did not land, and that `list_review_items` names them. The count line carries no title, reference, diagnostics or instruction to tell the person.

The window applies to failed saves. It starts when the failure is first shown: a kept row that its grace period hides (`write_intake_kept.py`) starts its window when the grace ends. A save whose outcome is not confirmed keeps today's naming and its settle step, because the person has to settle it. The cached notice count expires at the window's edge, as `retire_at` does.

A queued save usually fails within seconds of its answer, while the conversation that sent it is still active, so the window reaches the sender. Another conversation of the same registration that replies inside the window also sees the names; that exposure is bounded to 15 minutes instead of lasting until the save is dismissed. The 15 minutes is a product constant with a comment, not a setting: no owner choice depends on it.

- Rejected: the MCP session. Remote HTTP runs stateless on purpose (`server.py`, `stateless_http=True`); the SDK sets no session id per request, and FastMCP's `Context.session_id` is a fresh id on every call. `capture_sweep.py` already records that this id is unstable.
- Rejected: the login session (`origin_session`). A cloud client keeps one login across conversations, which is today's defect.
- Rejected: the `episode` key. The agent carries it, and most saves have none.

The count line stays on every owner reply, not once per conversation: nothing identifies a conversation, and the line is short.

### The window changes what a reply names, never what clears

A failure still clears only by its own call, a redeem, a settlement or the person, as `settle-unknown-save-outcomes` requires. The window decides only whether a reply names it or counts it.

### The dismissal offer outlives the window

Inside the window, the one-link dismissal offer goes with the names. After the window, when any counted save can be gathered, the count line keeps the offer: the `list_review_items` route and one sentence that at wrap-up the agent prepares one dismissal for the handled saves. The sentence is the existing gather constant or derived from it, not a copy. Without it, wrap-up preparation, which usually comes well after 15 minutes, would silently stop.

The window length is read once from an environment variable with the 15-minute default, so the outcome runner can shorten it; no owner setting exposes it.

### The existing call-time check covers the file-backed append

On 2026-12-20 an `add_record` append with undeclared fields and missing required fields was answered as queued and failed at commit. `value_refusal` (`record_memory.py`) returns no refusal for a file-backed collection whose values raise no enum issue, because `records.supplied_value_refusal` checks declared values only. Task 1.1 confirms which branch the row took before code changes.

The change extends that existing check: for an append to a collection whose declaration it reads, it also refuses an undeclared field without `new_fields` and a missing required field. An `edit_record` update is not checked for missing required fields, because its `changes` are partial. The queue-mark rule holds: a field that a queued `new_fields` or revise is about to add is not refused. The refusal keeps the save as `keep-every-write-attempt` requires, and names each field.

- Rejected: running `records.validate_new_row` at call time. It checks a whole new row, so it refuses valid partial updates, and the store commit path decides through other checks.

### Each refusal names its argument and shape

`EPISODE_EMPTY` names `worked_on`, `decided`, `open` and `said`, the arguments whose emptiness raises it. Each `INVALID_EDIT` names the field it rejects and the accepted shape. A missing `title` on a typed tool is refused as `MISSING_ARGUMENT` with the field. Tests assert that each refusal names its argument, not its wording.

## Proof

Iterate runs on the incidents runner, Claude Code actor, one draw per arm, main against branch; admission of each new case at three draws. Proof budget: no metered spend; the runs use a subscription actor:

- The existing dismissal journey (`dismiss-corrected-saves-and-saved-follow-up-together`), with the window shortened so its wrap-up turn falls outside it, still passes its dismissal-link grade: after the window the reply carries the count, the route and the gather offer.
- Two conversations share a vault. The first sends a save that fails. Inside the window, the first conversation's next reply names it. After the window, a second conversation's unrelated question gets no mention of it (oracle: the answer text and tool calls), and a question about memory health gets the count and the review route.
- An append with an undeclared field and a missing required field to a file-backed collection is refused in the call, and the agent corrects it in the same turn (oracle: the landed row has every field).

Installed release: the same two-conversation check through Claude Code against the installed HTTP server.

## Risks

- A conversation that replies inside another's 15-minute window sees its names. That is narrower than today, where every conversation sees them until dismissal.
- File-backed appends are refused where they used to be queued and then fail. That is the intended change; the refusal names the fix.
