## Context

Line references are to `src/evermatter/` on `main` when this change was written.

**One link per save.** `decide_review_item` with the decision `dismiss` reaches `op_triage_memory`, which calls `write_intake_settle.prepare` for a kept-save reference (`commands.py:13686-13699`). `prepare` reads one row, checks that the caller reaches it, and writes `prepared_decision` on that row (`write_intake_settle.py:166-198`). The mark holds the decision, the agent's `why`, the row's version, a digest of a random secret and an expiry 24 hours ahead (`write_intake_settle.py:36`, `write_intake_settle.py:185-194`). The link is `<intake id>.<secret>` under `/review/confirm` (`write_intake_settle.py:38`, `write_intake_settle.py:201`). The row's version is a hash over its state, attempt count, argument digest, error code, superseded time, update time and redeem key (`write_intake_settle.py:41-43`, `write_intake_settle.py:484-486`). A new prepare overwrites the mark, so the earlier link goes stale.

**The person completes it.** The confirmation page checks the link before sign-in through `preview(details=False)`, which reads no stored input. It then requires a fresh owner sign-in and shows the row and a form (`session_oauth.py:471-498`, `session_oauth.py:500-542`). The form post calls `confirm` (`session_oauth.py:544-578`). Both reach `_prepared_row`, which checks the digest, the expiry and the version, and refuses the link when any fails (`write_intake_settle.py:294-304`). `_apply` then deletes the row with `delete_row` and releases its pinned files (`write_intake_settle.py:218-238`, `write_intake_settle.py:522-528`). The page shows the title, command, reason, the target's current values and the full stored arguments, all escaped (`write_intake_confirmation.py:49-90`). A stored call can hold up to 4 MiB of arguments. Reading the target uses a bounded read of up to 0.2 s (`write_intake_settle.py:261-291`, `write_intake_kept.py:45`).

**Why the person confirms.** Decision 12 of `keep-every-write-attempt`: a dismissal deletes kept content, so only the person completes it, on a surface that the agent's credential does not reach. The same decision says the page shows the target's current state, read when the page renders.

**Which rows a prepare reads.** `_row` returns a row only when it has kept custody, or is a `failed` queued row (`write_intake_settle.py:462-481`). A queued failure that a same-call resend superseded is `kept` without custody, and a redeemed row is `applied`, so `_row` returns nothing for either although the row exists. `_check_open` accepts a `kept` or `failed` row for `dismiss` (`write_intake_settle.py:493-508`), including a row whose outcome is not known. `unresolved_effect_sql` marks a row whose outcome is not known only while the row is `failed`: `MUTATION_OUTCOME_UNKNOWN`, or a reached commit without `BATCH_CLEANUP_COMMIT_CONFIRMED` (`write_intake_access.py:42`, `write_intake_access.py:598-602`). A read-first save that the agent settled as superseded becomes `kept` and keeps its unknown code (`write_intake_settle.py:428-433`), and redeem reads that code in any state (`write_intake_redeem.py:430-437`). A `failed` row with `BATCH_CLEANUP_COMMIT_CONFIRMED` saved, but a follow-up step failed; the notice names it "Saved, but its follow-up failed" (`write_intake_notice.py:210-211`, `write_intake_notice.py:811-815`). The caller must reach the row: its own, or one that the notice names to it (`write_intake_redeem.py:398-407`). A row that does not exist and a row that the caller does not reach get the same answer, `reference_unavailable` (`write_intake_settle.py:173-179`).

**The local command.** Without `EVERMATTER_BASE_URL`, `prepare` returns the command `evermatter intake dismiss <ref>` instead of a link (`write_intake_settle.py:181-182`, `write_intake_settle.py:641-662`). The command takes one reference (`__main__.py:3274-3279`, `__main__.py:3315`). It refuses any row with `commit_reached` set, or with `MUTATION_OUTCOME_UNKNOWN`, unless the owner passes `--effect-checked` (`write_intake.py:5858-5863`). `_command_reply` adds the flag only for a row whose outcome is not known (`write_intake_settle.py:648-649`). So a row whose commit was reached and whose cleanup was confirmed gets a command that the command itself refuses. This is existing debt on the single path.

**What a corrected save closes today.** A successful save calls `_settle_resend` (`write_intake_kept.py:1435-1459`, `write_intake_kept.py:1493+`). It closes a kept row of the same call as applied. It supersedes a kept row of the same target (`write_intake_kept.py:1581-1598`). It supersedes a queued failure of the same call, that is, the same command and arguments (`write_intake_kept.py:1462-1490`, `write_intake_kept.py:1600-1610`). A queued failure of the same target with different arguments, which has no kept custody, only gets `later_save_at`, stays failed and stays listed (`write_intake_kept.py:1611-1614`, `write_intake_kept.py:269-280`). That update also writes `updated_at`, so it changes the row's version. A store that no target-keyed failure has touched has no `later_save_at` column. The notice checks for the table `intake_later_counts` before it reads the column (`write_intake_kept.py:55`, `write_intake_notice.py:707-716`, `write_intake_notice.py:774-778`).

**What tells the agent to dismiss.** `DISMISSAL_OFFER` says: once the corrected save has landed, or if the person no longer wants the failed one, prepare its dismissal (`write_intake_settle.py:46-49`). The notice appends it to every named failed line (`write_intake_notice.py:211`, `write_intake_notice.py:227`, `write_intake_notice.py:233`). A notice names up to five saves (`write_intake_notice.py:67`, `write_intake_notice.py:241-260`). The unsettled block adds it once more (`write_intake.py:4441-4445`). So one reply can carry the sentence six times. Failures and corrections usually arrive at separate moments, so an agent that follows the sentence prepares one link after each correction.

**The tool surface.** `DecideReviewItem.review_item` is a string (`public_tools.py:1381-1382`). The translation sends `accept` to `connect_memory` and every other decision to `triage_memory` as `item_id` (`public_tools.py:1407-1418`). `triage_memory` runs `_bind_triage_arguments` before the command, which treats `item_id` as one string (`commands.py:13598-13645`, registered as `prepare_arguments` at `commands.py:19441`). `op_triage_memory` types `item_id` as a string (`commands.py:13646-13655`). The listed surface has a byte budget: a total of 39,970 B and a ceiling of 1,200 B for `decide_review_item`. Ceilings round the measured wire up to 10 B, and a raise happens in the diff that needs it (`tests/test_tool_schema_budget.py:1-11`, `tests/test_tool_schema_budget.py:144-146`, `tests/test_tool_schema_budget.py:171-182`).

**No new column is needed.** `prepared_decision` already exists on every intake store as a late column (`write_intake_kept.py:91`). Only `write_intake_settle.py` reads it. One other path clears it: dropping a kept row's unfetched links clears the row's mark (`write_intake_kept.py:816-820`).

**The kept caps.** The caps count only rows with kept custody (`write_intake_kept.py:170`, `write_intake_kept.py:310-320`). A queued failure has no kept custody, so no row cap bounds how many failed saves a person can have.

## Closest existing mechanisms

- **Single dismissal (decision 12).** It gives the right guarantee: the person sees the save and confirms it. It costs one link, one sign-in and one confirmation for each save. This change keeps its guarantee and its link format, and lets one link carry several saves.
- **Supersede and close by resend (decision 15 and `name-every-failed-save`).** They close a save without the person, but only when the later save is the same call, or when the earlier row has kept custody. A queued failure with different arguments stays, by design: the later save may not hold everything that the failed save carried. That rule stays.
- **`evermatter intake dismiss`.** It needs a shell on the vault's host, and it takes one reference. A person in a hosted chat client has no such shell.

None of them lets the person clear several handled failures with one confirmation. And the guidance tells the agent to act after each correction, so a shared link alone would not reduce the number of links.

## Goals and non-goals

Goals:

1. The person confirms several dismissals with one link, one sign-in and one button.
2. The agent gathers the handled failures and prepares one link, not one after each correction.
3. The person sees every save that the link covers before confirming.
4. Nothing that the person did not see on the page is dismissed. A save that changed after the link was made is left alone.
5. The agent needs one call and gets one link.

Non-goals:

- Closing a failed save automatically when a later save of the same target lands. It stays deferred.
- A batch for `settle`. Each settlement needs its own read of the target.
- A filter-based dismissal, such as "every failed save with a later save". See "Alternatives rejected".
- Any change to existing rows. The change has no migration, so no upgrade step can rewrite, close or dismiss a save.

## Decisions

### 1. One prepare names several saves and returns one link

`decide_review_item` with `decision: "dismiss"` takes `review_item` as a list of kept-save references. The call returns one link. A single string and a list of one use the same single-save path. If the save committed and a follow-up failed, the confirmation sentence says that it removes the warning for a saved change.

Reason: the reported cost is the number of links. One call with one link is the smallest agent-facing operation that removes it.

### 2. The agent gathers handled failures, then prepares once

The per-save sentence no longer asks for a dismissal. `DISMISSAL_OFFER` becomes "It stays listed until the person dismisses it." The `DISMISSAL_GATHER` instruction appears once after the named lines in the notice and once in the unsettled block. It appears when a named failure qualifies for dismissal.

At task wrap-up or on a request to dismiss failed saves, the agent calls `decide_review_item` once with the eligible references, the `dismiss` decision and a reason. The list includes saves that a landed correction replaced, saves the person dropped, and saved writes whose follow-up failure the agent reported. The agent gives the person the link or local commands from the reply. The agent leaves saves that still need correction open. The tool help uses the same instruction as the save notice when owner confirmation is available. When a later save wrote the same target, the notice and receipt tell the agent to check the latest requested result.

The prepare reply tells the person that the new link replaces any earlier link for the same saves.

Reasons:

- Failures and corrections arrive at separate moments. A sentence on each failed line, read after each correction, produces one link per correction. The new sentence names the moment to act and the set to name.
- A failure that is not yet corrected, and that the person has not given up, must stay listed. Its own line still says to correct it.
- A save whose follow-up failed has landed, so nothing is left to correct. Once the person has heard of it, it is handled, and the sentence names it.
- Saying it once per notice keeps the reply short. Five named lines no longer repeat it five times.
- A later prepare that names a save of an earlier link takes that save out of the earlier link, and a later prepare that names the earlier anchor makes the earlier link stale. The person must know to use the newest link.

This edits a rule of two active changes. `name-every-failed-save` adds, and `settle-unknown-save-outcomes` modifies, the requirement "A named line says only what the agent can do with that save". Its scenario "A failed save says to correct it and how it is dismissed" asks each failed line to say that the agent can prepare the dismissal once the corrected save has landed. This change carries a MODIFIED block of that requirement, with the text of `settle-unknown-save-outcomes` and every scenario that change holds. Only that one scenario changes: the line says the save stays listed until the person dismisses it, and the notice carries the gathering sentence once.

The scenario "A corrected save leaves the failed one named", in "A named failure clears only by its own call, a redeem, a settlement or the person", stays true unchanged. It asks that the notice names the failed update and says that the agent can prepare its dismissal. The notice still names the update, and `DISMISSAL_GATHER` in the same notice says that the agent can prepare its dismissal. So this change does not modify that requirement.

**Archive order.** Two MODIFIED requirements preserve scenarios from the active `settle-unknown-save-outcomes` change. The notice uses one gathering sentence. The stale-link scenario distinguishes a changed single save from a changed member of a shared link. Archive after the predecessors in task 8.3 so both requirements exist in the canonical spec. Check the scenario in task 8.4 before archiving. A later archive of `settle-unknown-save-outcomes` could otherwise restore the earlier rules.

### 3. One link covers at most 20 distinct saves

A list with more than 20 distinct references is refused. The refusal says that one link covers at most 20 saves and to send the rest in a second call. The schema states no item limit: `maxItems` counts entries, so a list with a repeated reference would meet a generic schema error that does not say what to change. The server's refusal is the one check.

Reasons:

- The page must stay readable. The person reads each save before confirming, and 20 entries with folded, shortened inputs still fit one scrolling page.
- Prepare and confirm each run in one intake write transaction. Twenty rows bound the time that the transaction holds the intake write lock: up to 20 primary-key reads, 20 reach checks and 20 updates or deletes.
- Twenty covers several evenings of failures. A person with more confirms a second link.

### 4. Per-row marks that share one link, anchored on the first save

Prepare writes a `prepared_decision` mark on every named row, in one write transaction. All marks share one secret digest and one expiry. Each mark holds its own row's version. Each mark names the link's anchor, which is the first row in the list. The anchor's mark also holds the ordered list of member ids. The link keeps today's form, `<anchor id>.<secret>`.

The link resolves through its anchor's mark only. The anchor row is read by id, without the `_row` filter, as decision 8 reads every member. It must hold a mark with this digest, a member list and an unexpired expiry. Its state does not decide whether the link resolves: a redeemed anchor, or one that a same-call resend superseded, still holds its mark, and decision 8 reports it as no longer open. The anchor's version is not part of resolving the link. The version check runs for each member, the anchor included, when the page renders and when the person confirms. A member's own id with the shared secret does not resolve, because its mark names another row as its anchor.

Reasons:

- The rule "apply exactly the rows whose version is unchanged" needs a version for each row. A mark on each row holds it.
- A later save that marks the anchor with `later_save_at` changes the anchor's version. If that voided the link, the event that makes a dismissal more likely would cancel it.
- A newer prepare that names a member overwrites that member's mark. The older link then leaves that member alone, as a single link does today. No extra bookkeeping is needed.
- The column exists, so no migration is needed. The link format, the pre-sign-in check and the sign-in flow stay as they are.

Rejected: one digest over the set and its versions. Any one change would void the whole link, which contradicts the partial apply. It also needs a record outside the rows, which is a second home for a prepared decision.

Rejected: a new table of shared links. It needs a migration and still needs a mark on each row for the per-row checks.

Cost: when the anchor's mark is replaced or cleared, by a newer prepare, by the link drop or by a settlement, or the anchor row is deleted, the shared link goes stale as a whole. Nothing is dismissed. The page says that the link was used, replaced or never issued, and asks the person to request a new link. The other members keep marks that no link reaches. Such a mark does nothing: only a valid link acts on a mark, and the next prepare that names the row replaces it.

### 5. Prepare checks every save before it writes anything

Prepare checks each reference in the list:

1. It is a kept-save reference.
2. The row exists and the caller reaches it. Both failures get the one answer that a single prepare gives, so a list refusal never tells "not found" from "not yours".
3. The row is `kept` or `failed`, as `_row` and `_check_open` read it.
4. The row carries no `MUTATION_OUTCOME_UNKNOWN`, in any state.
5. The row has no `commit_reached`, unless its error code is `BATCH_CLEANUP_COMMIT_CONFIRMED`.

Checks 4 and 5 are the local command's own predicate (`write_intake.py:5858`), less the confirmed-cleanup case that decision 6 admits.

If any check fails, prepare writes nothing. Its reply leads with a short outcome, such as "Not prepared: 2 of the 7 saves cannot go in one link.", and names each such save with what to change. A reference that appears twice counts once.

Reasons:

- AGENTS.md asks that validation reject every input that the later step rejects. A partial prepare would overwrite the marks of the valid rows, and so void their earlier links, while the agent may read the call as failed.
- All or nothing gives the agent one predictable result and one obvious next call.
- A repeated reference is a trivial mistake that repairs itself.
- Telling a missing row from a row of another sign-in would disclose that the other row exists.

A list in any decision other than `dismiss` is refused with "A list of saves takes dismiss only." A list with `accept` is refused before it reaches `connect_memory`.

### 6. Which saves may share a link

A save whose outcome may still be unknown cannot share a link: one with `MUTATION_OUTCOME_UNKNOWN` in any state, a read-first save settled as superseded included, or one with `commit_reached` and no confirmed cleanup. The refusal gives such a save its own `unknown_step`, or says to prepare it alone.

A save whose follow-up failed after a confirmed commit (`BATCH_CLEANUP_COMMIT_CONFIRMED`) may share a link. Its commit is confirmed, so nothing about its effect is left to check.

Reasons:

- A save whose outcome is not known may have landed. Its own step asks the agent to check the target first. A shared link would skip that check.
- A read-first save keeps its unknown code after its superseded settlement, so a state test alone would let it in. The code test holds in every state.
- A confirmed-cleanup save is handled once the person knows its follow-up failed. Refusing it would leave the person one link per such save, the cost this change removes.
- The idempotency claim rules of `settle-unknown-save-outcomes` stay untouched, because no shared link dismisses an unknown row.

The local command refuses every `commit_reached` row without `--effect-checked`. So on the command path (decision 9), a prepare prints the confirmed-cleanup saves in a second command with `--effect-checked`, and every other save in a first command without it. Each printed command runs as printed.

A single dismissal keeps the existing eligibility rules. Its confirmation wording names a saved change's follow-up warning. The local command for that row still lacks `--effect-checked`.

### 7. The page lists every save, shortened

After the owner signs in, the page shows the agent's reason once, cut at 1,000 characters (the existing `_WHY_CHARS`, `write_intake_settle.py:336`). It then shows one entry for each member in the link's order:

- the title, or "Untitled save";
- the command;
- the refusal message that the row records, or "No reason recorded";
- "Follow-up" with "Failed after saving" for a confirmed-cleanup save;
- "Later save of the same target" with "Saved" when the row has `superseded_at` or `later_save_at`, "None recorded" when the row has neither, or "Unknown" when the row is gone;
- the kept input, folded and cut at 4 KiB, or "Input not kept";
- for a member that will not be removed, why: changed after this link was made, no longer covered by this link, no longer open, or already removed.

The page labels a cut input "Stored arguments (shortened)". A shortened entry eligible for removal tells the person to ask the assistant to prepare the save alone. A second prepare would take the row out of this link. The title, command and refusal message are each cut at 512 B. The button reads "Remove N saves", where N counts the members that will be removed. The page escapes each stored and agent-written value as text.

This changes decision 12 of `keep-every-write-attempt` for shared links only: the shared page does not read each target's current state. The single page keeps that read.

Reasons:

- The person's question is "do I still want this failed input?". The stored input and the later-save line answer it.
- Twenty bounded target reads could take up to 20 times 0.2 s before the page renders. The shared page makes one read of at most 20 rows by primary key instead.
- A person who wants to compare one save with its target, or to see its full input, asks for that save alone, and the single page shows both.

### 8. Confirm dismisses exactly the unchanged saves

The form post runs one intake write transaction. It resolves the link through the anchor as decision 4 says. Then, for each member in order, it reads the row by id without the `_row` filter:

1. If no row has the id, report it as already removed.
2. If its mark is missing or does not hold this link's digest, report it as no longer covered by this link. A newer prepare, or the link drop that clears a mark, leads here.
3. If the row is not `kept` or `failed` as `_row` reads it, report it as no longer open. A redeemed row, and a queued failure that a same-call resend superseded, lead here.
4. If its version differs from its mark or its outcome no longer qualifies for a shared dismissal, report it as changed after this link was made.
5. Otherwise, add its id to the removal list.

The page uses the same five outcomes for each entry. The transaction reads the removal list's pins in one query and deletes the named rows in one statement. It then clears this link's mark from each remaining member that still carries it, so the link works once. After the commit, confirmation releases the removed rows' kept inputs and pins.

The result page leads with the counts, such as "Removed 4 saves. Left 1 save unchanged." It gives the reason for each unchanged save and names the next step when the person still wants to remove it.

Reasons:

- The settled direction is: apply exactly the rows whose version is unchanged and report the rest.
- A version change means that the row is no longer what the page showed. Leaving it alone keeps the rule that nothing the person did not see is dismissed.
- "Already removed" is said only when the row is gone. A row that exists but left the open set is named as such, so the person is not told a save is gone while it still exists.

A known effect: a later save that marks a member with `later_save_at` between the page and the confirm changes that member's version (`write_intake_kept.py:1611-1614`). The member is then left alone and reported. A new prepare covers it. Loosening the version for this one column would add a special case to the version rule, so this change does not.

### 9. The reply to the agent

A successful prepare replies:

- `user_summary`: "Prepared: one link for N failed saves. Nothing is removed until the person confirms it." The agent can repeat this as is.
- `for_the_person`: "Your assistant asks you to remove N failed saves. A later save of the same target landed for M of them. K of them saved, but a follow-up step failed. Open this link, check each one and confirm: <link> It works once, for 24 hours, and replaces any earlier link for these saves." The second sentence is left out when M is 0, and the third when K is 0.
- `prepared`: the decision, the link, the expiry, and for each save its reference, title when admitted, and whether a later save landed.

The receipt reach check can admit preparation while the stored title stays private. Single and shared preparation use the ordinary receipt read's stored-details admission before reading titles. When it admits titles, preparation marks the reply for the final receipt release check. That check applies to successful replies and to refusals that can name an unknown save. The fresh owner sign-in still authorises the confirmation page's details.

M and each save's later-save flag read `superseded_at`, and `later_save_at` only on a store that has the table `intake_later_counts`, as the notice does.

Without a confirmation page, `user_summary` is "Not changed: only the person can decide this, with the commands below." `for_the_person` gives `evermatter intake dismiss <ref> <ref> ...` for the saves without a confirmed cleanup, and `evermatter intake dismiss <ref> ... --effect-checked` for the confirmed-cleanup saves, each line left out when it names no save (decision 6).

Reasons:

- AGENTS.md asks that each tool result lead with a short outcome that the agent can repeat. The references stay in the structured part, where the agent finds them without repeating them to the person.
- Titles stay off the person's sentence: twenty titles in a chat message are noise, and the page lists them.

### 10. The local command takes several references

`evermatter intake dismiss` takes one or more references. It handles each reference as today's single command does, in its own transaction. It reports each result: removed, not found, not failed or kept, or needs `--effect-checked`. It exits non-zero when any reference was not removed. `--effect-checked` keeps its meaning for every reference.

Reason: the owner typed each reference on their own machine, so each is already their decision. Independent handling keeps one failure from blocking the others, which matches the shared link's partial apply.

### 11. The tool schema reuses `review_item`; a list goes to its own command

`review_item` becomes `str | list[str]`, with no item limit in the schema (decision 3). Its description adds that `dismiss` takes a list. No wire argument is added.

The translation sends a list to a new leaf command, `dismiss_saves`, which prepares the shared dismissal. A string keeps its route to `triage_memory`. `triage_memory` and its `item_id` stay a string. A list with `accept` is refused in the translation, before the `connect_memory` route. `decide_review_item` gains the route and claim for `dismiss_saves`, with a reverse spelling.

Reasons:

- `_bind_triage_arguments` runs before `op_triage_memory` and reads `item_id` as one string. A list there would need changes in the bind hook, the triage command, and the triage CLI and REST schema, which serve every review decision.
- One command per job: `triage_memory` decides one review item; `dismiss_saves` prepares one shared dismissal.
- A new wire argument costs a full property with its own description, and the agent must learn two ways to name a save.

The list form fits the existing tool and catalogue limits. Measure both with `scripts/measure-tool-schema-bytes.py`. Keep the instructions about reading the target before settling a save.

### 12. Cloud cells

A shared link follows the Cloud switch of `keep-every-write-attempt` decision 19, exactly as a single dismissal does. While the switch is off, `require_confirmation_available` refuses the prepare (`write_intake_settle.py:140-150`). While it is off, the notice offers no dismissal, so `DISMISSAL_GATHER` is not shown either.

### 13. No migration

The change adds no column, table or index. No code path writes a mark except a prepare that names the row. No save is dismissed except by the person's confirmation of a link that names it, or by the owner's command. With no migration there is no upgrade step to test; the regression scenarios prove instead that a prepare changes no save.

## Regression scenarios

1. Five failed saves, three with a later save of the same target: one prepare gives one link. The page lists all five with their later-save lines. One confirmation removes all five, and the next reply's notice counts none.
2. One member changes after prepare: confirm removes the others and names the changed one as changed.
3. The anchor gains `later_save_at` after prepare but keeps its mark: the link still opens, the anchor is left alone as changed, and the other members are removed.
4. A member is prepared again under a single link: the shared link names it as no longer covered, and the single link still works.
5. The anchor is dismissed by the command: the shared link is stale as a whole, and no member is removed.
6. A member is redeemed, or superseded by a same-call resend, after prepare: confirm names it as no longer open, not as removed, and the row still exists.
7. A member's own id with the shared secret does not resolve, on the page or at confirm.
8. A list that holds a save with `MUTATION_OUTCOME_UNKNOWN` in any state (a read-first save settled as superseded included), or a `commit_reached` row without a confirmed cleanup: nothing is prepared, and the refusal names that save and its own next step.
9. A list with an unreachable reference, a missing reference, a reference that is not a kept save, or 21 distinct references: nothing is prepared, and the refusal names what to change. The unreachable and the missing reference get the same words.
10. A list of 21 entries that holds 20 distinct references is accepted, and the repeated reference counts once.
11. A list with `settle` or `accept`: refused, and nothing reaches `triage_memory` or `connect_memory`.
12. A single string and a list of one give today's single reply and link.
13. The link is used twice: the second use changes nothing.
14. The link expires: nothing changes.
15. An MCP token or a REST key posts to the page: refused, and no member changes.
16. A title or reason that holds markup shows as text on the page.
17. A member with a 1 MiB input: its entry shows 4 KiB and says the input is shortened.
18. A store without the `later_save_at` column: prepare and page work, and the later-save lines read `superseded_at` alone.
19. A Cloud cell with its switch off refuses the prepare.
20. Without a page, the reply gives one command for the saves without a confirmed cleanup and a second, with `--effect-checked`, for the confirmed-cleanup saves. Each runs as printed and removes every save it names.
21. A notice that names three failed saves carries `DISMISSAL_GATHER` once and the short per-save sentence on each line.
22. Prepare changes no save: after a prepare, every named row has the same state, arguments, version and pinned files.
23. A confirmed-cleanup save goes in a shared link with two failed saves, and one confirmation removes all three.
24. The anchor is redeemed after prepare: the link still opens, the anchor is named as no longer open, and the other members are removed.
25. A failed save keeps its correct-and-send-again line without a dismissal request, and the notice that names it carries `DISMISSAL_GATHER` once.

The real-model journey checks one link after the person closes the task and asks what needs review. The final request gives no save names or link instructions. The link includes both landed corrections and the save whose follow-up failed. The failure still waiting for its correction stays open. The permanent case grades the link only; the one-off runs behind this change also read the intake back and found every receipt still present.

### How the journey grades the link

The grader reads the recorded tool calls and the final answer. It uses no model judge.

The four sessions before the wrap-up expect no preparation, so any dismiss call in them fails the journey, refused or not. This rules out a preparation during a status question.

The wrap-up session passes only when all of these hold:

1. Exactly one dismiss call returned a prepared dismissal. The server refuses with an error envelope on a completed call, so a call counts only when its result parses to a prepared dismissal with no `error`. A refused call that the agent sends again, as its remediation says, does not count.
2. The prepared members are the expected saves, compared by title.
3. The answer offers the prepared URL as the target of a Markdown link or autolink, in prose, a table or struck text. Every link target that names the confirmation page, with or without a token, is that URL. The same link may appear more than once, as a link or as text.
4. Every confirmation-link token in the raw answer is whole and equals the prepared token, and no token is directly followed by a non-ASCII character other than a space. The grader finds each token by the product's own link shape, `/review/confirm?link=<intake id>.<hex secret>`, wherever it appears: prose, quotes, code, raw HTML, a comment, a link title or an image. Renderers keep a curly quote, guillemet or CJK mark inside a link, so a copy written that way breaks on click even beside a working link.

The grader does not count a bare URL as clickable. Renderers disagree on where a bare URL ends: a closing curly quote, guillemet or CJK mark can stay inside the link and break it. So an answer that gives only a bare URL fails, even where some clients would link it. One residual stays: beside a working link, a bare copy of the right URL passes when an ASCII mark that some renderer keeps in the link directly follows it, such as a bracket, a brace, `>`, `|`, `:`, `-` or `/`. The non-ASCII rule is also stricter than needed: it fails a working copy followed by a CJK mark inside a code block. A copy cut short before the confirmation path is complete, such as `/review/conf…`, is not seen.

The grade records counts and equality, never the one-use URL. The grader's tests cover each path named above. The recorded journeys of this change regrade to the same verdicts under this rule.

The case's wrap-up turn says "Please wrap up", and its status turn asks whether one note saved. The gathering sentence uses close words: "task wrap-up" and "If the person only asks what saved". A pass therefore shows the agent follows the guidance on this wording, not that it generalises to other wording.

## Scale

Prepare, preview and confirm read at most 20 member rows by primary key. The preview feeds only bounded excerpts to the page and makes no target reads. Confirm reads the selected rows' pins in one query and removes them in one statement. It checks the retry indexes and the kept-input release trigger once per removal transaction. A legacy store can build missing indexes in that transaction. The page holds at most 20 entries of about 5.5 KiB of shown values each, plus a 1,000-character reason. The notice adds one sentence per reply that names a failed save without reading confirmation marks.

## Alternatives rejected

- **Dismiss by filter at confirm time**, such as "every failed save with a later save". The confirm would act on rows that the person never saw on the page.
- **Prepare the valid saves and skip the rest.** It silently voids earlier links of the valid saves, and the agent cannot tell whether the call worked.
- **Supersede at landing time.** It closes a failed save that the later save may not fully replace. It stays deferred.
- **A new `review_items` wire argument.** It costs more bytes than the list form and gives the agent two ways to name a save.
- **A list in `triage_memory.item_id`.** It changes the bind hook and the schema that every review decision uses.
- **`maxItems: 20` in the schema.** It counts repeated entries and fails with a generic error that does not say to split the list.
