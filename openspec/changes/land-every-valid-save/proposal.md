## Why

Every valid save should land. A save that cannot land should be refused at its call, with the exact change that makes it land. No save should be accepted and then fail for a cause that its call already decided, where that cause reads the call alone or the store answers at the call. No save should lose data on the way. Five paths break this today, the edit preview disagrees with its own commit, and one reply misleads.

- `episode_memory` refuses a session recap whose summary, item or `said` line is longer than its own character cap, whose lists hold more than their count cap, or whose body passes 4096 bytes. The readers of a recap already clip or page what they show, so these caps refuse valid recaps. A line break or a tab inside a line is refused too, although a space keeps the same words.
- The check that runs before an observation reads its page drops the refusal of the observation's own canonical arguments: category, tags, context, relations and dates. Such a save can queue and fail at its replay.
- The edit preview counts an `old_string` that is not on the page, or that is on it more than once, and refuses nothing, while the commit refuses it with `STRING_NOT_FOUND` or `AMBIGUOUS_MATCH`. The edit call itself already gives that refusal while no save is open. An edit that queues behind an open save gets it at its replay, and this change keeps that, because the open save may add the text.
- A Records append without a required value is refused with the field's name alone. The agent must guess what the field takes, and it can invent a value.
- Only the commit refuses an Evidence filename that the vault already holds (`ARTIFACT_EXISTS`) and an edit of an append-only page under Sources/ or Evidence/ (`INVALID_EDIT`). A save that queues behind another save fails late, although its call and one read decide the cause.
- A refusal of a generic relation tells the agent to name a specific relation and names none, and the refusal of a page that links to no other page names no relation either. The agent guesses, and the guess can be refused again. Only the commit refuses a generic relation line, so such a save can queue and fail late.

- In a store-mode vault, a save reply says Saved when the store commits. The page's Markdown file and the search index can follow minutes later under load, because a projector pass ends quietly when the mutation boundary is busy. The reply carries no projection state, so a reader that checks the file or the index at once finds no text and calls a landed save lost.

The notice also needs one rule for the caller's own failed saves, so that each reply, read or write, names them the same way.

## What Changes

- Accept a recap in full when its subject, body and Decided count fit their limits. Remove the character limits on recap text lines and the count limits on the Worked on, Open and Said lists. Keep the `about` list's count and per-entry length limits. Fold each line break and tab into one space. Keep the refusal of every other control character and of each bidirectional override, and name the field, the item and the character in it. The wire model, the tool text, the writer and the recap parser read the bounds from one definition.
- Return the observation's canonical-argument refusal from its argument check, whatever `kind` or `verdict` the call states, so the existing check before queueing gives it at the call. The check never refuses an argument that the commit accepts.
- Give the edit preview and the commit one helper for `STRING_NOT_FOUND` and `AMBIGUOUS_MATCH`. An edit already matches its text before it waits for the boundary, so that refusal reaches the call while no save is open in the intake; behind an open save the edit queues and its replay refuses it, as today.
- Refuse a Records value that leaves a required field empty with the field's name, type and allowed values, and its description while the reason stays within the message cap. Invent no default. The busy check gives that refusal for a collection that the store serves, where the snapshot checks run; elsewhere the replay gives it, as today.
- Give the commit's refusal of a taken Evidence filename and of an edit of a Source page at the call, through the helpers that the commit raises. The filename check runs only while no other save is open or in flight, and never refuses a resend of a stored text. The relation disposition refusal stays at the commit; the design's "Not built" section gives the reason.
- Name the specific relations that qualify, read from the relation registry, in the generic relation refusal and in the remediation of the relation disposition refusal, beside the prose link and the reviewed-none retry. Give the commit's refusal of a generic relation line in a note's own lines, or in the relations of an observation that states a `kind`, at the call.
- Name the caller's own client registration's failed saves on every owner reply, read or write, as `name-every-failed-save` already says. Other registrations' failed saves stay where they are today: a count in the reply's diagnostics part, outside the sentence the agent repeats.
- In a store-mode vault, give each save reply and receipt lookup a `projection` state for its written paths in the diagnostics part, read when it renders: projected, pending with its age, held or unknown. The outcome sentence does not change, except that a held page file adds one plain blocker sentence. It names only the resolutions that the hold still offers and what each does: `keep-store` keeps this save and moves a person's edit to the held-exports folder, and `keep-mine`, until a later save closes it, replaces this save with the person's file or deletes the page whose file the person deleted. A queued save that lands on a held page tells of the hold only when someone looks up its receipt; the follow-up batch owns telling it on the next save or recall reply. The save tools' text says once to confirm a save with `read_page`, not the file or the search index.
- Fold each line break and tab in a note summary into one space too, and trim its ends, as a recap line does. `note.summary_refusal` refuses a line break today. The fold keeps every word and loses the line layout.
- Add a one-line user note with the implementation.

## What Does Not Change

- `remember` keeps its note-contract refusals at the call. The agent still holds the content, so nothing is lost.
- The acceptance check keeps its shape. This change adds no stored basis mark, target key, verdict column or index.
- Under contention, a refusal that depends on vault state stays at the replay. The exceptions run at the call where their guards allow: the refusals that `busy-write-intake` defines, the generic relation line, taken Evidence filename and Source page refusals, and the snapshot checks. The relation disposition refusal stays at the replay. The existing kept, settle and redeem paths tell a late refusal.
- An outcome that is not known stays with `settle-unknown-save-outcomes`.
- Store-busy contention stays with the single-store programme.
- Upload custody does not change.
- The capture of a save that the person did not ask for does not change.
- The synchronous answer stays off by default.
- Early receipts mode still accepts a save before dispatch, even when nothing else is waiting. The design's "Not built" section gives the reason.
- The Cloud switches do not change.
- A save that failed or was kept under an earlier rule is not replayed by this change's tasks. Its replay is operational work by the programme owner after release. The rule it follows: replay a kept input only when the rule that refused it has changed, through the review's replay path and the current acceptance checks, one save at a time, never past a refusal.

## Unverified on real models

Decision, open to contest: this change ships now, and its release does not wait for real-model proof. Three fixes ship unproven on real models:

- The relation naming of decision 10 has a real-model case, `an-unlinked-page-lands-on-one-corrected-retry`, admitted `open`. Its fix run is not recorded in the tree, so the naming is unverified.
- The rule to confirm a save with `read_page` has no real-model case. It is one added sentence in the save tools' text.
- The held blocker sentence has no real-model case. It is one added sentence on a reply whose page file a person changed or deleted outside Evermatter.

The other fixes change deterministic behaviour that tests prove: refusals at the call that replace late failures, folds that keep every word, and diagnostics that the agent does not repeat. Three of them also have a real-model case admitted as a regression in `admissions.jsonl`. The follow-up batch owns a real-model case for each unproven fix, and a relation refusal that shows one concrete retry line.

Two known real-model failures stay open. The follow-up batch owns both:

- An agent answers a receipt lookup with a one-word "Saved." (case `busy-receipt-one-word`, admitted `open`).
- An unchanged resend after an unknown outcome is refused as a stale relation disposition.

The replays of the earlier cases (task 5.4) that showed them are not recorded in the tree.

## Reversal

This change replaces these earlier rules within a bound.

- `keep-every-write-attempt`, "Every owner reply carries a save notice", and its task 8.27: a read carries "1 save failed; see review." with no title or reference only for a login with a connector restriction. An unrestricted login's read names the save, as `name-every-failed-save` says. This change states that rule in its delta and proves it in its own task 4.1. It does not edit the files of `keep-every-write-attempt`.
- `keep-every-write-attempt`, "A save its arguments condemn is refused, not queued": the recap check applies the current writer bounds.

This change does not close task 8.24 of `keep-every-write-attempt`.

## Disclosure

The disclosure basis does not widen. Another client registration's failed saves stay a count with no title, argument, reference or time, as today. The required-value refusal names only what the collection's own manifest declares about the field.

## Capabilities

### Modified Capabilities

- `agent-bootstrap-contract` keeps the recap text in full within the subject, body and Decided limits. The `about` list keeps its own limits.
- `busy-write-intake`: the observation's argument refusal, a taken Evidence filename, an edit of a Source page and a generic relation line are refused at the call, and an edit gives its match refusal at its own call while nothing is open; the notice names the registration's own failed saves on every reply and keeps other registrations' failures as a diagnostics count, as today.
- `mutation-terminal-contract`: a save reply says whether its page files have caught up.
- `records`: a missing required value is refused with what the field takes.
- `relation-vocabulary-evolution`: a relation refusal names the specific relations that qualify.

## Impact

- `episode_capture.py`, `public_tools.py` and `commands.py`: one definition of the recap bounds, folded line breaks and the named refusal. `episode_coverage.py` reads every recap that the writer writes.
- `observe_memory.py`: the argument check returns the canonical-argument refusal, for an insert as for an add, through one helper that decides a new unit.
- `edit.py`: one match helper, which the commit raises and the preview carries, and one append-only refusal, which the commit and the busy check share.
- `preserve.py`, `evidence_reuse.py`, `page_names.py` and `commands.py`: the taken-filename refusal, the duplicate lookup and the file-path test that the busy check reads, and the target checks in `declared_refusal_before_queueing`.
- `note.py` and `one_line.py`: `summary_refusal` folds each line break and tab into one space and trims the ends, instead of refusing a line break. `one_line.py` holds the fold that a recap line and a note summary share.
- `relation_options.py`, `relation_barrier.py`, `semantic_writes.py`, `semantic_contract.py`, `agent_refusal.py` and `commands.py`: the named relations, the shared generic relation refusal and its check at the call. Both relation modules read the authored origins from `relation_registry.AUTHORED_ORIGINS`.
- `records.py` (`_collect_schema_issues`), `structured_collections.py` and `plan_memory.py`: a one-row write's required-value refusal names the field's declaration, within the refusal message cap that `structured_collections` defines and `plan_memory` imports. `record_memory.value_refusal` reaches it unchanged. Imports and bulk rejection reports keep their shape.
- `mutation_terminal.py`, `vault_store/projector.py`, `writer_lease.py`, the receipt lookup in `write_intake.py` and the save tools' text, `upload_files` included: the projection state, read from a store snapshot that the reply opens for it, apart from the save's, with keyed reads of the projection queue and the hold table for the written paths.
- `write_intake_notice.py`: the notice names the caller's own registration's failed saves on every reply. The diagnostics count of other registrations' failed saves does not change.
- The intake adds no table, column, index or setting. No stored data changes, so the change needs no migration and no upgrade barrier.
- This change archives after `name-every-failed-save`, `keep-every-write-attempt` and `unify-durable-write-receipts`, because it modifies requirements that those changes add or modify.
