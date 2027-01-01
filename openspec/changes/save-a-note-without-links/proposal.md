## Why

A person should have to say something once. Today a new or changed note is refused whole when it links to no page that exists. The agent must send the note again with a link or a reason, and when it does not, the fact is lost. The replay case `an-unlinked-page-lands-on-one-corrected-retry` shows both outcomes. A note without a link is worth less than a linked one, and worth more than no note.

## What Changes

- **A page that links to no existing page saves as sent, in the first call.** Its missing link is a warning. The server adds no link and records no decision in anyone's name.
- **The page shows in the existing `unlinked` review queue** while it has no link at all. There is no new queue and no new switch.
- **The reply says that the page is saved.** When the page has no link at all, it adds `not_linked_yet` and one optional next step: how to add a link to the saved page. It never says to send the page again or to ask the person.
- **A "no link applies" decision becomes optional.** An incomplete one no longer refuses a save: the page saves without the decision, with one warning. A decision for other content is still refused. A complete one for a page without an id of its own is dropped in the same way, because it is stored under that id.
- **BREAKING for a caller that waits for the refusal:** `RELATION_DISPOSITION_MISSING` and `RELATION_DISPOSITION_STALE` are warnings on a saved page. The codes stay.
- **A move and its undo name what they disconnect.** The preview and the reply warn of the pages whose last connection the operation takes, over the pages that the caller may see: their number, and the names of up to three. A recovery warns of a recovered page that has no connection itself.
- The guidance to agents says to save first.

This reverses the part of `land-every-valid-save` that made this refusal name what to write, so that a corrected retry lands. The design says what stays of it.

## What Does Not Change

- A generic relation, a plain link and a malformed relation line are refused as today. The change `save-the-note-first`, a change on another branch, deals with them after this one.
- A saved schema that requires a relation for a type still refuses a page without it.
- What an agent may see: a link to a page that is hidden from the writer reads as a link to a page that does not exist.
- An approved adoption page still records the approver's reason as its decision.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `semantic-write-contract`: a missing relation disposition is a warning, and an incomplete decision is dropped with a warning.
- `relation-vocabulary-evolution`: the finding advises an edit of the saved page, never a second send.
- `mutation-terminal-contract`: a reply may name one optional next step, and it says that the step is optional.
- `existing-edit-review-handshake`, `command-surface`, `guarded-note-operations`, `governed-curation-lane`: the review fields are optional.
- `adoption-studio`: an approval records the approver's reason when a review applies, not when one is required.
- `action-first-audit`: every page without a disposition is in one group, older or new.
- `busy-write-intake`: a queued or kept save of such a page closes as a whole save.
- `agent-bootstrap-contract`: the guidance says to save first.

## Impact

- **Code:** `semantic_contract.py`, `relation_review.py`, `semantic_writes.py`, `guarded_notes.py`, `curation.py`, `move_file.py`, `recover_from_trash.py`, `adoption_proposals.py`, `audit.py`, `observe_memory.py`, `mutation_terminal.py`, `commands.py`, `public_tools.py`, `agent_refusal.py`, `semantic_authoring.py`, `cli_ops.py`, the terminal app and the shipped skill.
- **People:** more pages in `unlinked`, and no note refused because it has no link.
- **The Rust core:** the same rule, from the cases in the design.
- **Data:** no page is rewritten and no stored format changes.
