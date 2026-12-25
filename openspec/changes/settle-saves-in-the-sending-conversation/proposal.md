## Why

A save that Evermatter cannot keep should be settled in the conversation that sent it, as early as possible. Three faults break that.

- **Failures reach the wrong conversation.** `save_notice` names every failed save of the caller's client registration on every owner reply. A registration serves many conversations, so each reply in an unrelated conversation repeats up to five other conversations' failures, a diagnostics line and "Tell the person what failed and why". Agents then report failures that the person never asked about.
- **One refusal arrived only at commit, unexplained.** `add_record` refuses an unknown field or a missing required field at call time only for a plain append on a known declaration. Other rows are queued as accepted and then fail at commit with `SCHEMA_UNKNOWN_FIELD`. The sending turn has already told the person the row was saved.
- **Some refusals do not say what to change.** `EPISODE_EMPTY` names the content it needs but not the argument. Some `INVALID_EDIT` refusals name no field. A missing `title` on the typed tools reaches the agent through a generic refusal.

The decision is what stands in for "the sending conversation", which remote MCP does not identify, and how a failure that outlives its conversation still reaches the person. A durable spec helps because the notice, the intake queue, the review surface and every client must agree.

## What Changes

- **A failure is named while its conversation is active.** A failed save is named in full for 15 minutes after it fails, and on the reply to a call that resends it. After that, every reply carries one count line with the review route and no name, and every reply but a compact recall the gather offer. When nothing newer is counted, the line has the agent leave the failure out of answers about something else and tell the person after it saves something for them or when they ask; a reply's `user_summary` does not carry it. The window never changes what clears a failure.
- **A recall answers first.** A compact recall gives the details of an unsettled save in one place, leaves the gather offer to the review and the save replies, and shortens the rest before it gives up anything that the question reached. A login with a receipt from an older sign-in no longer has every old failure named.
- **A failure that outlives its conversation is not lost.** The count line stays until the owner reviews the saves or for its seven days, and the queued-write review (`review_memory` with mode `queued-write`, named in each surface's own call) names each one, a record or plan save by its item's title and a session recap by its subject. A later sign-in of the registration is told through that line on a local service, and its review lists the earlier sign-in's failures where it may already look them up by reference.
- **The queued-then-failed row is diagnosed.** The row that was answered as queued and failed at commit is traced to its branch and fixed under the existing records contract, or reported to its owner.
- **Every refusal names what to change.** `EPISODE_EMPTY`, each `INVALID_EDIT` and a missing `title` name the argument and the accepted shape.

Out of scope: who may dismiss a failure, and how long a failure stays named. The active changes `name-every-failed-save` and `settle-unknown-save-outcomes` keep those.

## Impact

- Specs: `busy-write-intake` (the notice, the `unsettled_writes` block, `user_summary`, the queued-write review's list and the stored titles) and `command-surface` (refusal guidance).
- Code: the save notice, the queued-write review, the memory settings' count of listed failures, the stored title of a record, plan or recap save (declared in the operation table), the login-check allowance of a list read, the transport's wording of a refused list read, and the refusal texts. The diagnosis of the queued-then-failed row changes code only under `keep-every-write-attempt`.
- Active changes: this change MODIFIES "A failed save is named on its sender's next owner reply", which `name-every-failed-save` adds and `land-every-valid-save` also MODIFIES. This block restates the `land-every-valid-save` text, the later one. The change that archives second refreshes its copy first.
- `context-activation`: "A fitted reply keeps its status" already lets the unsettled saves shorten for a find; this change says what of them stays.
- Active changes: `name-every-failed-save` gave a list read the short login-check allowance; this change gives it the longer one and corrects that change's design in place.
- Active changes: `land-every-valid-save`'s scenario "An old failure leaves the list" ended `user_summary` with the sentence about older saves. That sentence now ends the block's own summary only, and this change corrects that scenario in place.
- Active changes: `settle-unknown-save-outcomes` requirements near its `spec.md` lines 570 and 590 say a failure stays named to other logins. This change narrows that to the 15-minute window, and the second archiver refreshes.
- Active changes: this change ADDS a window rule for the `unsettled_writes` block, which `keep-every-write-attempt`'s "Unsettled saves stay on every reply until their state settles" defines; the rule narrows that requirement with its owner's agreement, and the second archiver refreshes.
- Command-surface: the ADDED refusal requirement extends "An Argument Refusal Names Every Problem At Once" from `make-agent-calls-hard-to-misuse` and does not repeat it.
