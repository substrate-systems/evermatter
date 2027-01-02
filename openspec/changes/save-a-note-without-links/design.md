# Design: save a note without links

## Context

`semantic_contract._disposition_finding` gives `RELATION_DISPOSITION_MISSING` or `RELATION_DISPOSITION_STALE` as an error when a page has no connection to a page that exists, and the commit blocks on it. The page is refused whole.

What this change needs exists already. `list_review_items(queue="unlinked")` lists each active compiled page that has no relation and no link in its text. A background pass computes it from the pages, and the finding is part of the default review since 2026-07-10 (#190). A page enters or leaves the queue at the next pass after its save.

## The rule

1. A page is never refused because it links to no page that exists.
2. The page is stored as sent. The server adds no link and writes no decision that the caller did not give.
3. The finding is a warning at the write and in every later check. The `unlinked` queue holds the page while it has no link at all.
4. The reply is that of an ordinary save, with at most one optional next step for the agent.

There is one rule for a create, a replacement, an edit, an activation, a status change, a move and a recovery, because all of them read the same finding.

## What changes in the code

**The finding.** Its severity is `warning`. The branch that blocks an edit because it ends an accepted disposition then has nothing to do. Removing it is cleanup: with the severity alone nothing blocks.

**The receipt.** A create commits with a receipt of the existing kind `qualifying`, which already means "transaction state only, no review". A release before this one reads such a receipt. The disposition keeps its honest value, `missing` or `stale`.

**The fields that other code reads.** `reviewed_none_required` becomes false and `committable_without_review` true for such a page. Two things hang on them today:

- `relation_review_hash` is derived from `reviewed_none_required`, so it would become null, and no caller could record a decision for a previewed draft. It must be derived from the disposition instead: set when the disposition is `missing` or `stale`, else null.
- Adoption reads `committable_without_review` to know that it must record the approver's reason. It must read `relation_review_hash` instead.

**An incomplete decision.** A decision without its reason or its hash is dropped with one warning that names the field. This is the rule for a page that needs no review today, now for every page whose text needs the decision. An edit of a page that has a connection, or whose decision still stands, needs none. There the fields are dropped without a warning, as before. A decision on an edit of a page that never had an id of its own is dropped with a warning too: the decision is stored under that id. A decision with a hash of other content is still refused, because the text is not the text that was reviewed. A hash alone, without the decision, is an incomplete decision. `reviewed_none` is the only decision that a call can name, and any other value is refused, as before.

**A relocation.** A move can take the last connection of a page that nobody wrote to: a second page with the name that its link uses makes that link ambiguous. So a move and its undo compare the page before and after, and put one sentence in `warnings`, in the preview and in the reply. It gives the number of those pages and names three. A typed link connects both of its pages, so the page that it names can be among them. A page that had no connection before is not among them, and a page that the caller may not see is neither named nor counted. A curation plan seals the names with the step, and shows a caller only those that it may see. A recovered page without a connection gets the sentence of any save; a recovered folder names its pages. A recovery does not judge pages outside the trash, as before.

**The page's own id.** See "What the old refusals also guarded".

## What the old refusals also guarded

Each round of review found one more thing that hung on the old refusal. So this is the whole list: every refusal code whose `raise` this change removes or narrows, what it guarded, and what guards that now.

| Code | What it guarded besides the missing link | Now |
|---|---|---|
| `RELATION_DISPOSITION_MISSING`, `RELATION_DISPOSITION_STALE` | that an edit without a reason does not take the id of an unlinked page; that a move does not take another page's last connection | the id: the check below. The connection: a warning that names the page |
| `RELATION_REVIEW_REQUIRED`, `INVALID_RELATION_REVIEW` | that a decision is complete | an incomplete decision, or one whose reason has the wrong type or length, is dropped with a warning. An unknown value of the decision is still refused. |
| `LIFECYCLE_TRANSITION_REVIEW_MISMATCH` | that a decision belongs to the text that was reviewed | still refused when the page needs a decision |
| `RELATION_REVIEW_HISTORY_LIMIT`, `SEMANTIC_FEEDBACK_LIMIT` | the size of a recovery's list of decisions | none is required; the list is cut to its bound and says how many it leaves out |
| `DRAFT_ID_IN_USE` | that a draft's id is used once | still refused, where the stored receipt is compared with the new one |
| `SEMANTIC_CONTRACT_BLOCKED` | every other error of the contract | still refused, by one test of all errors |
| `RELATION_REVIEW_STABLE_ID_REQUIRED` | that an edit does not take the page's own id, but only on a page without a link; that a decision is not recorded for a page that never had an id, or whose id another page has too | the page's own id: one check, below. A page that never had an id is saved, and the decision is dropped with a warning. A page whose id another page has too is refused with `SEMANTIC_IDENTITY_DUPLICATE`, as before |

An edit can take an id by accident: the writer of a field leaves the second line of a folded value behind, and that line joins the id above it. On a page with a link such an edit was saved before, and the id was lost. Every edit of an existing page now compares the id before and after. When the page had one, and the edit damages it or puts another in its place, the edit is refused and nothing is written. A link, a reason or a decision makes no difference, and neither does the kind of edit, because all of them pass the same check. A page that never had an id, and an edit that gives one its first id, are not touched by it. The code keeps its name, because callers and the engine's comparison cases know it. Its text names the field of the id that the page holds, and the call that changes the field in the whole page.

A call that replaces a whole file (`files.create` with `overwrite`) is no such edit, and this change leaves it as it was, but for one case. For a note or an entity page its older guard `STABLE_ID_BYPASS` refuses a text that lacks the id or holds another. A skill page gets a new id when the text holds none, and another untyped page can lose its id there. The one case is an untyped page with an id that becomes a note without a link. Only the old refusal kept its id there, so a new text that leaves the id out is refused, and the reply gives the line to add. The rest is an older fault with a cure of its own, because a copied page that shares its id with the original must stay able to get a new one.

The writer of a folded value keeps its fault for now. Where the line that it leaves behind joins the page's id, the edit now ends in this refusal. Below another field the page is still saved with that field damaged, as before. Its repair is a change of its own.

## The reply

The outcome sentence is that of an ordinary save. `not_linked_yet: true` stands in the reply when all of these hold: the finding is there, the page has no relation and no link in its text, and this write created or activated the page or took its last link. A later edit does not repeat it. The one `next_action` reads:

> Optional. The page is saved and links to no other page yet. When its text names a related page, edit the saved page: add a link to that page in the text, or a line `- <kind> [[page]]` under `## Relations`. Do not send the page again. Do not ask the person.

The finding's own text gives the same advice with the registry's first three kinds. Today it says to send the note again with a reason. On a saved note that would make a second note, so this text must change in the same commit as the severity.

A page whose links all go to pages that do not exist yet, or stand on lines with an unknown kind, gets the warning only. Its text is "No link of this page reaches a page that counts as a connection yet", which is true in both cases. The audit lists the first page under forward references and the second under unregistered relations.

## Cases, for two implementations

`Hub` exists, `Later` does not. Every case saves in the first call unless the last column says otherwise. The contract result of a preview holds the same warning and the same `not_linked_yet` as its commit; a preview has no outcome sentence and no next step.

| # | Write | Warning | `not_linked_yet` | Then |
|---|---|---|---|---|
| 1 | new note without a link | missing | yes | in `unlinked` |
| 2 | new note without a link, with a decision and a reason | none | no | in `unlinked`, as today |
| 3 | new note, a decision with a reason, from a named draft, no hash | missing, and the dropped decision | yes | in `unlinked` |
| 4 | as 3, with a hash of other content | | | refused, nothing written |
| 5 | new note, only link `[[Later]]` | missing | no | in forward references |
| 6 | as 5, and `Later` exists but is hidden from the writer | as 5, byte for byte | no | for a reader who sees it, linked |
| 7 | new note, only link `- applies_to [[Hub]]` with an unknown kind | missing, and the unknown kind | no | in the audit's unregistered relations |
| 8 | edit that removes the last link | missing, or stale after an older decision | yes | in `unlinked` |
| 9 | edit of another line of page 1 | missing | no | in `unlinked` |
| 10 | edit that adds `[[Hub]]` to page 1 | none of these | no | leaves `unlinked` |
| 11 | draft page without a link | none | no | nothing |
| 12 | page 11 becomes active | missing | yes | in `unlinked` |
| 13 | new note without a link, of a type whose schema requires a relation | | | refused by the schema, as today |
| 14 | queued save of 1 | as 1 | as 1 | its row closes as done |
| 15 | first page of an empty vault | none | no | as today |
| 16 | move that makes `[[Hub]]` ambiguous, the only connection of another page | that page by name, and `Hub` when it has no other connection, in the preview and in the reply | no | that page has a link in its text, so it is not in `unlinked` |
| 17 | recovery of page 1 from the trash | as any save, in the validation and in the reply | no | in `unlinked` |
| 18 | edit that damages or changes the id of a page that has one, with or without a link or a reason | | | refused, nothing written |
| 19 | whole new text for a skill page, without an id or with another | as any save | as any save | as before this change |
| 20 | whole new text that makes an untyped page with an id a note, without a link and without an id | | | refused, nothing written; with the line of the id it saves |

## What this reverses

- **The rule that a new page is linked or carries a reason.** It becomes a queue. Its reason still holds: an unlinked page is hard to find through the graph. "Who pays" below says who carries that now.
- **The refusal of a move that takes another page's last connection.** It protected a page that the caller did not write to, and a refused move lost no text. The move now goes through, and its preview and its reply name that page.
- **`land-every-valid-save`, decision 10, for this refusal.** It made the refusal name kinds and a link, so that a corrected retry lands. The retry itself is the fault. The kinds stay in the finding.
- **`land-every-valid-save`, "Not built: the relation disposition refusal at the call".** There is no refusal left to move there.
- **Two archived repairs taught agents the round trip** that clears a stale decision on an edit. The fields still work. No edit needs them.

## Texts that say the opposite

Six changes that are not archived yet hold texts that contradict this one. A delta cannot change a requirement of another change, and the longer ones are over the size that the gate accepts for a new text. So the build corrects these files in the commit that changes the code. If one of them is archived by then, the correction becomes a delta of this change.

| Place | It says | It must say |
|---|---|---|
| `replace-agent-tool-surface`, semantic-write-contract, "An Unlinked Reason Replaces The Relation Review Triple" | a write without a reason that links nothing is refused, with a retry | it saves with the warning; the reason is optional |
| `return-minimal-agent-replies`, command-surface, "An MCP refusal names what happened to the data and the exact retry" | three scenarios refuse a create, an edit and an observation change for the disposition | the three scenarios go |
| `return-minimal-agent-replies`, mutation-terminal-contract, "Compact Success Is The Default Projection" | a closed list of fields; `next_action` only when the agent must act | the list holds `not_linked_yet`; the sentence points to the optional step |
| `measure-real-note-connectivity`, semantic-write-contract, "Current Relation Review Disposition" | a copy of the text before this change | the copy goes, or takes this change's text |
| `judge-relocations-by-what-they-change`, semantic-write-contract, "A Relocation Refuses Only The Debt It Adds" | a relocation refuses a page whose disposition it breaks | the page moves with the warning |
| `land-every-valid-save`, relation-vocabulary-evolution, "A disposition refusal names what links the page" | the refusal names the retry | removed by this change's delta, so that change archives first |

In the current specifications, "Reviewed-None Compatibility Alias" in command-surface says that a missing reason writes nothing, and "Existing Edit Remediation Matches Its Public Schema" wants the advice to describe a second call. This change's delta corrects both.

`land-every-valid-save`, `add-guarded-note-operations` and `judge-relocations-by-what-they-change` archive before this change, because its deltas build on their texts.

One scenario title of "Current Relation Review Disposition" reads "Removing the last connection is refused despite an old decision". The specification tool cannot rename a scenario, and the requirement is too long to be added again under a new name. So the title stays, and the scenario describes the refusal that remains: a review that sends the hash of the old decision.

## Who pays

| Cost | Who pays | What limits it |
|---|---|---|
| More unlinked pages | The owner, whose queue grows, and a reader whose recall follows links | Search by words and by meaning does not need links. The graph also derives a `mentions` edge where a text names an entity that has a page. A note that names no such entity stays unconnected until someone links it. |
| A move can leave another page without a connection | The owner of that page | The preview and the reply name it, and moving the page back restores the link. |
| A new page with the name of another one does the same | The owner of the page whose link becomes ambiguous | Nothing in the reply of the create, as before. The next save of that page warns that it has no connection. |
| A reason that an edit sends for a page that needs none is not kept | The agent that sent it | Nothing tells the agent, as before. The page has a connection or a decision already. |
| Nobody works the queue today | The owner | The queue sends no reminder and no agent is assigned to it. It is in the default review, which shows 25 items of all kinds. `unlinked` is in the order of the paths, so later pages need a higher `limit`. An agent that works the review for the owner sees it there. Making the product connect old pages by itself is later work. |
| A dismissed page returns | The owner | It returns when its text or any field of its head changes, not only when its text changes. That is so today. |
| An older release after a rollback | The agent there: an edit of an unlinked page asks for a reason again. | Pages and receipts stay valid there. Task 4.3 checks it. |

## Shapes that were considered

| Shape | Verdict |
|---|---|
| Better refusals, so that the first retry lands | Built. It needs a second call, and the loss happens when there is none. |
| Record "no link applies" for the agent | A decision that nobody made, which later reads as a real one. |
| Remove the disposition and its stored decisions | The queue does not need them, so this may be the right end state. It deletes a large contract with stored files, which this outcome does not need. Follow-up. |

## Follow-ups

The newest page first in `unlinked`. Retiring the "no link applies" decision. A source that is captured without a kind was refused whole for its filing, which is the same loss. It is now saved under the kind `unclassified`, and its reply names the one call that sets the kind later and moves the page (change `save-a-source-before-its-kind-is-named`).
