## Why

A save that Evermatter cannot keep should be settled in the conversation that sent it, as early as possible. Three faults break that.

- **Failures reach the wrong conversation.** `save_notice` names every failed save of the caller's client registration on every owner reply. A registration serves many conversations, so each reply in an unrelated conversation repeats up to five other conversations' failures, a diagnostics line and "Tell the person what failed and why". Agents then report failures that the person never asked about.
- **Some refusals arrive only at commit.** `add_record` refuses an unknown field or a missing required field at call time only for a plain append on a known declaration. Other rows are queued as accepted and then fail at commit with `SCHEMA_UNKNOWN_FIELD`. The sending turn has already told the person the row was saved.
- **Some refusals do not say what to change.** `EPISODE_EMPTY` names the content it needs but not the argument. Some `INVALID_EDIT` refusals name no field. A missing `title` on the typed tools reaches the agent through a generic refusal.

The decision is what stands in for "the sending conversation", which remote MCP does not identify, and how a failure that outlives its conversation still reaches the person. A durable spec helps because the notice, the intake queue, the review surface and every client must agree.

## What Changes

- **A failure is named while its conversation is active.** A failed save is named in full for 15 minutes after it fails, and on the reply to a call that resends it. After that, every reply carries one count line with the review route and the gather offer, and no instruction to tell the person. The window never changes what clears a failure.
- **A failure that outlives its conversation is not lost.** The count line stays until the owner reviews the saves, and `list_review_items` names each one. A later sign-in of the registration is told through that line.
- **Validation matches commit.** The call-time check that `add_record` already runs also refuses, for an append to a file-backed collection, an undeclared field without `new_fields` and a missing required field.
- **Every refusal names what to change.** `EPISODE_EMPTY`, each `INVALID_EDIT` and a missing `title` name the argument and the accepted shape.

Out of scope: who may dismiss a failure, and how long a failure stays named. The active changes `name-every-failed-save` and `settle-unknown-save-outcomes` keep those.

## Impact

- Specs: `busy-write-intake` (the notice and the Records call-time check) and `command-surface` (refusal guidance).
- Code: the save notice, the Records call-time check in `record_memory.py`, and the refusal texts.
- Active changes: this change MODIFIES "A failed save is named on its sender's next owner reply", which `name-every-failed-save` adds and `land-every-valid-save` also MODIFIES. This block restates the `land-every-valid-save` text, the later one. It also MODIFIES "A Records value its declared fields refuse is refused before queueing", which `keep-every-write-attempt` rewrites; this block restates that text. The change that archives second refreshes its copy first.
- Active changes: `settle-unknown-save-outcomes` requirements near its `spec.md` lines 570 and 590 say a failure stays named to other logins. This change narrows that to the 15-minute window, and the second archiver refreshes.
- Command-surface: the ADDED refusal requirement extends "An Argument Refusal Names Every Problem At Once" from `make-agent-calls-hard-to-misuse` and does not repeat it.
