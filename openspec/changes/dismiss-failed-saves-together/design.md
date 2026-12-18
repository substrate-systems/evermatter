## Context

Line references are to `src/evermatter/` on `main` when this change was written.

**One link per save.** `decide_review_item` with the decision `dismiss` reaches `op_triage_memory`, which calls `write_intake_settle.prepare` for a kept-save reference (`commands.py:13689-13699`). `prepare` reads one row, checks that the caller reaches it, and writes `prepared_decision` on that row (`write_intake_settle.py:166-198`). The mark holds the decision, the agent's `why`, the row's version, a digest of a random secret and an expiry 24 hours ahead (`write_intake_settle.py:36`, `write_intake_settle.py:185-194`). The link is `<intake id>.<secret>` under `/review/confirm` (`write_intake_settle.py:38`, `write_intake_settle.py:201`). The row's version is a hash over its state, attempt count, argument digest, error code, superseded time, update time and redeem key (`write_intake_settle.py:41-43`, `write_intake_settle.py:484-486`). A new prepare overwrites the mark, so the earlier link goes stale.

**The person completes it.** The confirmation page checks the link before sign-in without reading stored input, then requires a fresh owner sign-in, then shows the row and a form (`session_oauth.py:471-498`, `session_oauth.py:500-542`). The form post calls `confirm` (`session_oauth.py:544-578`). `confirm` checks the digest, the expiry and the version (`write_intake_settle.py:294-304`), then `_apply` deletes the row with `delete_row` and releases its pinned files (`write_intake_settle.py:218-238`, `write_intake_settle.py:522-528`). The page shows the title, command, reason, the target's current values and the stored arguments, all escaped (`write_intake_confirmation.py:49-90`). Reading the target uses a bounded read of up to 0.2 s (`write_intake_settle.py:261-291`, `write_intake_kept.py:45`).

**Why the person confirms.** Decision 12 of `keep-every-write-attempt`: a dismissal deletes kept content, so only the person completes it, on a surface that the agent's credential does not reach.

**Which saves a dismissal takes.** `_check_open` accepts a `kept` or `failed` row for `dismiss` (`write_intake_settle.py:493-508`), including a row whose outcome is not known; the person's sentence then says so (`write_intake_settle.py:625-632`). A row's outcome is not known when it is `failed` with `MUTATION_OUTCOME_UNKNOWN`, or reached its commit without a confirmed cleanup (`write_intake_access.py:598-602`). The caller must reach the row: its own, or one that the notice names to it (`write_intake_redeem.py:398-407`).

**The local command.** Without `EVERMATTER_BASE_URL`, `prepare` returns the command `evermatter intake dismiss <ref>` instead of a link (`write_intake_settle.py:181-182`, `write_intake_settle.py:641-662`). The command takes one reference (`__main__.py:3274-3279`, `__main__.py:3315`). It refuses a row that reached or may have reached its commit unless the owner passes `--effect-checked` (`write_intake.py:5830-5873`).

**What a corrected save closes today.** A successful save calls `_settle_resend` (`write_intake_kept.py:1435-1459`, `write_intake_kept.py:1493+`). It closes a kept row of the same call as applied. It supersedes a kept row of the same target (`write_intake_kept.py:1581-1598`). It supersedes a queued failure of the same call, that is, the same command and arguments (`write_intake_kept.py:1462-1490`, `write_intake_kept.py:1600-1610`). A queued failure of the same target with different arguments, which has no kept custody, only gets `later_save_at`, stays failed and stays listed (`write_intake_kept.py:1611-1614`, `write_intake_kept.py:269-280`). That update also writes `updated_at`, so it changes the row's version. The notice and the unsettled block then tell the agent to prepare the dismissal (`write_intake_settle.py:46-49`, `write_intake.py:4441-4445`, `write_intake_notice.py:204-233`).

**The tool surface.** `DecideReviewItem.review_item` is a string (`public_tools.py:1381-1382`). The translation passes it to the triage command as `item_id` (`public_tools.py:1407-1418`). `op_triage_memory` types `item_id` as a string (`commands.py:13646-13655`). The listed surface has a byte budget: a total of 39,970 B and a ceiling of 1,200 B for `decide_review_item`. Ceilings round the measured wire up to 10 B, and a raise happens in the diff that needs it (`tests/test_tool_schema_budget.py:1-11`, `tests/test_tool_schema_budget.py:144-146`, `tests/test_tool_schema_budget.py:171-182`).

**No new column is needed.** `prepared_decision` already exists on every intake store as a late column (`write_intake_kept.py:91`). Only `write_intake_settle.py` reads it. One other path clears it: dropping a kept row's unfetched links clears the row's mark (`write_intake_kept.py:816-820`).

## Closest existing mechanisms

- **Single dismissal (decision 12).** It gives the right guarantee: the person sees the save and confirms it. It costs one link, one sign-in and one confirmation for each save. This change keeps its guarantee and its link format, and lets one link carry several saves.
- **Supersede and close by resend (decision 15 and `name-every-failed-save`).** They close a save without the person, but only when the later save is the same call, or when the earlier row has kept custody. A queued failure with different arguments stays, by design: the later save may not hold everything that the failed save carried. That rule stays.
- **`evermatter intake dismiss`.** It needs a shell on the vault's host, and it takes one reference. A person in a hosted chat client has no such shell.

None of them lets the person clear several handled failures with one confirmation.

## Goals and non-goals

Goals:

1. The person confirms several dismissals with one link, one sign-in and one button.
2. The person sees every save that the link covers before confirming.
3. Nothing that the person did not see on the page is dismissed. A save that changed after the link was made is left alone.
4. The agent needs one call and gets one link.

Non-goals:

- Closing a failed save automatically when a later save of the same target lands. It stays deferred.
- A batch for `settle`. Each settlement needs its own read of the target.
- A filter-based dismissal, such as "every failed save with a later save". See "Alternatives rejected".
- Any change to existing rows. No migration rewrites, closes or dismisses a save.

## Decisions

### 1. One prepare names several saves and returns one link

`decide_review_item` with `decision: "dismiss"` takes `review_item` as a list of kept-save references. The call returns one link. A single string, and a list of one, keep today's single behaviour exactly, so every existing caller and test holds.

Reason: the reported cost is the number of links. One call with one link is the smallest agent-facing operation that removes it.

### 2. One link covers at most 20 saves

A list of more than 20 distinct references is refused, and the refusal says to split the list. The schema states the limit as `maxItems: 20`, and the server checks it too.

Reasons:

- The page must stay readable. The person reads each save before confirming, and 20 entries with folded inputs still fit one scrolling page.
- Prepare and confirm run in one intake write transaction each. Twenty rows bound the time that the transaction holds the intake write lock: up to 20 primary-key reads, 20 reach checks and 20 updates or deletes.
- Twenty covers several evenings of failures at once. The kept caps allow 64 rows per scope (`write_intake_kept.py:170`), so a person at the cap needs at most four links, not 64.

### 3. Per-row marks that share one link, anchored on the first save

Prepare writes a `prepared_decision` mark on every named row, in one write transaction. All marks share one secret digest and one expiry. Each mark holds its own row's version. Each mark names the link's anchor, which is the first row in the list. The anchor's mark also holds the ordered list of member ids. The link keeps today's form, `<anchor id>.<secret>`.

The link resolves only through its anchor. A member's own id with the same secret does not resolve, because its mark names another anchor.

Reasons:

- The rule "apply exactly the rows whose version is unchanged" needs a version for each row. A mark on each row holds it.
- A newer prepare that names a member overwrites that member's mark. The older link then leaves that member alone, as a single link does today. No extra bookkeeping is needed.
- The column exists, so no migration is needed. The link format, the pre-sign-in check and the sign-in flow stay as they are.

Rejected: one digest over the set and its versions. Any one change would void the whole link, which contradicts the partial apply. It also needs a record outside the rows, which is a second home for a prepared decision.

Rejected: a new table of shared links. It needs a migration and still needs a mark on each row for the per-row checks.

Cost: when the anchor itself is prepared again, or dismissed through another link or the command, the shared link goes stale as a whole. Nothing is dismissed, and the page asks the person to request a new link. The other members keep marks that no link reaches. Such a mark does nothing: only a valid link acts on a mark, and the next prepare that names the row replaces it.

### 4. Prepare validates every save before it writes anything

Prepare checks each reference in the list:

1. It is a kept-save reference.
2. The caller reaches the row.
3. The row is `kept` or `failed`.
4. The row's outcome is known.

If any check fails, prepare writes nothing. Its reply leads with a short outcome, such as "Not prepared: 2 of the 7 saves cannot go in one link.", and names each such save with what to change. A reference that appears twice counts once.

Reasons:

- AGENTS.md asks that validation reject every input that the later step rejects. A partial prepare would overwrite the marks of the valid rows, and so void their earlier links, while the agent may read the call as failed.
- All or nothing gives the agent one predictable result and one obvious next call.
- A repeated reference is a trivial mistake that repairs itself.

A list in any decision other than `dismiss` is refused with "A list of saves takes dismiss only."

### 5. A save whose outcome is not known cannot share a link

A row that `unresolved_effect_sql` marks is refused in a list. Its line in the refusal gives the row's own next step, which `settle-unknown-save-outcomes` defines: read the target once, then settle the row as `landed`, or prepare its own dismissal or settlement.

Reasons:

- Such a save may have landed. Its own step asks the agent to check the target first. A shared link would skip that check.
- The local command refuses the same rows without `--effect-checked` (`write_intake.py:5858-5863`). A shared link must not be the easier path past that check.
- The idempotency claim rules of `settle-unknown-save-outcomes` stay untouched, because no batch dismisses an unknown row.

A single dismissal of such a row stays as it is today.

### 6. The page lists every save

After the owner signs in, the page shows the agent's reason once, then one entry for each save in the link's order:

- the title, or "Untitled save";
- the command;
- what failed: the refusal message that the row records, or "No reason recorded";
- "A later save of the same target landed." when the row has `later_save_at` or `superseded_at`, and "No later save of the same target is recorded." otherwise;
- the kept input, folded, or "Input not kept";
- "Changed after this link was made; it will be left alone." for a member whose mark or version no longer matches.

One button reads "Remove N saves", where N counts the members that will be removed. Every stored and agent-written value is escaped as text, as the single page does.

The page does not read each target's current values.

Reasons:

- The person's question is "do I still want this failed input?". The stored input and the later-save line answer it.
- Twenty bounded target reads could take up to 20 times 0.2 s before the page renders. The batch page makes one read of at most 20 rows by primary key instead.
- A person who wants to compare one save with its target can ask for that save alone, and the single page still reads the target.

### 7. Confirm dismisses exactly the unchanged saves

The form post runs one intake write transaction. For each member, in order:

1. If the row is gone, report it as already removed.
2. If its mark is missing or does not hold this link's digest, report it as no longer covered by this link, and leave it. A newer prepare, or the link drop that clears a mark, leads here.
3. If its version differs from the version in its mark, report it as changed, and leave it.
4. Otherwise, delete the row with `delete_row` and collect its pinned files.

The same transaction then clears this link's mark from every member that it left. So the link works once. After the commit, the confirm releases the kept inputs and the pinned files of the removed rows, as `confirm` does today.

The result page leads with the outcome, such as "Removed 4 saves. 1 was left alone because it changed after this link was made." It then names each save that was left alone, and says to ask the assistant for a new link if the person still wants it removed.

Reasons:

- The settled direction is: apply exactly the rows whose version is unchanged and report the rest.
- A version change means that the row is no longer what the page showed. Leaving it alone keeps the rule that nothing the person did not see is dismissed.
- The anchor gets the same per-row check as the others. A changed anchor is left alone, and the other members proceed.

A known effect: a later save that marks a member with `later_save_at` between prepare and confirm changes that member's version (`write_intake_kept.py:1611-1614`). The member is then left alone and reported, although the change only strengthens the case for removing it. A new prepare covers it. Loosening the version for this one column would add a special case to the version rule, so this change does not.

### 8. The reply to the agent

A successful prepare replies:

- `user_summary`: "Prepared: one link for N failed saves. Nothing is removed until the person confirms it." The agent can repeat this as is.
- `for_the_person`: "Your assistant asks you to remove N saves that did not save. A later save of the same target landed for M of them. Open this link, check each one and confirm: <link> It works once, for 24 hours." The second sentence is left out when M is 0.
- `prepared`: the decision, the link, the expiry, and for each save its reference, title and whether a later save landed.

Without a confirmation page, `user_summary` is "Not changed: only the person can decide this, with the command below." and `for_the_person` gives one command, `evermatter intake dismiss <ref> <ref> ...`.

Reasons:

- AGENTS.md asks that each tool result lead with a short outcome that the agent can repeat. The references stay in the structured part, where the agent finds them without repeating them to the person.
- Titles stay off the person's sentence: twenty titles in a chat message are noise, and the page lists them.

### 9. The local command takes several references

`evermatter intake dismiss` takes one or more references. It handles each reference as today's single command does, in its own transaction, reports each result, and exits non-zero when any reference was not removed. `--effect-checked` keeps its meaning for every reference.

Reason: the owner typed each reference on their own machine, so each is already their decision. Independent handling keeps one failure from blocking the others, which matches the shared link's partial apply.

### 10. The tool schema reuses `review_item`

`review_item` becomes `str | list[str]`, with `maxItems: 20` on the list. Its description adds that `dismiss` takes a list. No argument is added.

The listed surface grows by the bytes of the list form and the added words, expected under 100 B but not yet measured. The implementation measures it with `scripts/measure-tool-schema-bytes.py`. It then raises the `decide_review_item` ceiling and `TOTAL_BUDGET` by the measured growth, rounded up to 10 B, with a comment line that names this change, as the test's header asks.

Reasons:

- A new argument costs a full property with its own description, and the agent must learn two ways to name a save.
- The other text of `decide_review_item` carries the read-first wording that a real-model run proved. Trimming it to make room would reopen that proof.

### 11. Cloud cells

A shared link follows the Cloud switch of `keep-every-write-attempt` decision 19, exactly as a single dismissal does. While the switch is off, `require_confirmation_available` refuses the prepare (`write_intake_settle.py:140-150`).

### 12. The dismissal offer names the list form

`DISMISSAL_OFFER` adds that one call can name several failed saves. The sentence is already on every notice and unsettled block that offers a dismissal, so the agent learns the list form where it needs it.

### 13. No migration

The change adds no column, table or index. No code path writes a mark except a prepare that names the row. No save is dismissed except by the person's confirmation of a link that names it, or by the owner's command.

## Regression scenarios

1. Five failed saves, three with a later save of the same target: one prepare gives one link. The page lists all five with their later-save lines. One confirmation removes all five, and the next reply's notice counts none.
2. One member changes after prepare: confirm removes the others and names the changed one as left alone.
3. A member is prepared again under a single link: the shared link leaves it, and the single link still works.
4. The anchor is dismissed by the command: the shared link is stale as a whole, and no member is removed.
5. A list that holds an outcome-unknown save: nothing is prepared, and the refusal names that save and its own next step.
6. A list with an unreachable reference, a reference that is not a kept save, or 21 distinct references: nothing is prepared, and the refusal names what to change.
7. A repeated reference counts once.
8. A list with `settle`: refused.
9. A single string and a list of one give today's single reply and link.
10. The link is used twice: the second use changes nothing.
11. The link expires: nothing changes.
12. An MCP token or a REST key posts to the page: refused, and no member changes.
13. A title or reason that holds markup shows as text on the page.
14. A Cloud cell with its switch off refuses the prepare.
15. Without a page, the reply gives one command, and that command removes every named save and reports each one.
16. Existing kept and failed saves are unchanged after the upgrade, and none is dismissed until the person confirms.

## Scale

Prepare, preview and confirm each touch at most 20 rows by primary key, in one transaction, with no scan. The preview makes no target reads. The added load on every save and every read is none: the notice reads no marks.

## Alternatives rejected

- **Dismiss by filter at confirm time**, such as "every failed save with a later save". The confirm would act on rows that the person never saw on the page.
- **Prepare the valid saves and skip the rest.** It silently voids earlier links of the valid saves, and the agent cannot tell whether the call worked.
- **Supersede at landing time.** It closes a failed save that the later save may not fully replace. It stays deferred.
- **A new `review_items` argument.** It costs more bytes than the list form and gives the agent two ways to name a save.
