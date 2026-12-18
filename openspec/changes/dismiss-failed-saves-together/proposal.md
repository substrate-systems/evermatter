## Why

Only the person can dismiss a failed save, because a dismissal deletes the input that Evermatter kept. Today the agent prepares each dismissal through `decide_review_item`, and each one gets its own single-use confirmation link. A person with several failed saves must open one link, sign in and confirm, once for each save. Several failures in one evening mean several links.

Most of those saves are already handled. The agent sent a corrected save, and it landed. A corrected save does not close a queued save that failed at replay, because the corrected save has different arguments and may not hold everything that the failed save carried. So the failed save stays listed until the person dismisses it.

The person still wants to confirm each dismissal. The person does not want a separate link for each one.

## What Changes

- Let one `decide_review_item` call with the decision `dismiss` name up to 20 failed or kept saves. The existing `review_item` argument takes a list of save references. The call returns one confirmation link for all of them, and the link replaces any earlier link for the same saves.
- Tell the agent once per notice and once per unsettled block, not on each failed line, to gather the handled saves and prepare one dismissal when the person asks or at the end of the task. A handled save is one that a landed save replaced, that the person gave up, or that saved but whose follow-up failed once the person knows. A failed save that still needs its correction stays out.
- Check every named save before anything is prepared. If one save cannot go in the link, the call prepares nothing and names each save that cannot go and why. A save whose outcome is not known, or whose commit was reached without a confirmed cleanup, cannot go in a shared link.
- Show every save that the link covers on the confirmation page: its title, what failed, whether a later save of the same target landed, and its kept input, shortened. The person confirms once for the whole list.
- On confirmation, dismiss exactly the saves that are still open and did not change after the link was made. Leave every other save as it is, and name it with the reason on the result page.
- Keep single dismissal as it is today. A single reference, or a list of one, behaves exactly as before.
- On a local install without a confirmation page, give one command for the saves, and a second command with `--effect-checked` for the saves whose follow-up failed after a confirmed commit. Let `evermatter intake dismiss` take several references.

The change changes no existing save. It adds no column and no table, and has no migration. A save is dismissed only when the person confirms a link that names it, or the owner runs the command.

Out of scope, and still deferred: closing a failed save automatically when a later save of the same target lands. A later save may not hold everything that the failed save carried.

## Capabilities

### Modified Capabilities

- `busy-write-intake` owns the shared dismissal link, its confirmation page and its partial apply, the local command for several saves, and the guidance that gathers dismissals. The change modifies "A named line says only what the agent can do with that save", which `name-every-failed-save` adds and `settle-unknown-save-outcomes` modifies, so it archives after both.

## Impact

- `public_tools.py`: `DecideReviewItem.review_item` takes a string or a list of strings. The translation routes a list to a new leaf command, `dismiss_saves`, and refuses a list for any other decision.
- `commands.py`: `dismiss_saves` prepares the shared dismissal. `triage_memory` is unchanged.
- `write_intake_settle.py`: prepare, preview and confirm handle a shared link. `DISMISSAL_OFFER` becomes a short per-save sentence, and a new `DISMISSAL_GATHER` sentence carries the gathering guidance.
- `write_intake_notice.py` and `write_intake.py`: the notice and the unsettled block carry `DISMISSAL_GATHER` once.
- `write_intake_confirmation.py` and `session_oauth.py`: the page lists every save and reports each result.
- `write_intake.py` and `__main__.py`: `evermatter intake dismiss` takes several references.
- `tests/test_tool_schema_budget.py`: the `decide_review_item` ceiling and the total grow by the measured bytes of the list form.
- The change depends on the dismissal rules of `keep-every-write-attempt`, `name-every-failed-save` and `settle-unknown-save-outcomes`, and archives after them.
