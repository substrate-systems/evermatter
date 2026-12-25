# Merge two pages in one call

## Why

A vault can get two pages for one person: "Bryony" from an early chat and "Bryony Vale" from a later one. Evermatter does not notice. The merge by hand takes many calls, and three of its results are wrong:

- The full name keeps leading to the archived page, and the kept page cannot take it as an alias.
- The archived page's memory id answers "not found", so every reference to it breaks.
- The archived page cannot move back, so the merge has no undo.

An ordinary user knows none of these terms. Some say that the two are the same person; most never notice. The assistant has to see the two pages, ask one plain question when the person has not said it, and do the rest.

## What Changes

- **Part A, the hand merge works.** `files.move` takes `merged_into`. Every old name, link, memory id and short id then leads to the kept page, and no link in another page is rewritten. Nobody sees a page through the merge that they could not see before. The archived page can move back. A second person with the old name still gets a page.
- **Part B, one call.** `curation.merge` adds what only the other page holds as one block and archives that page. `curation.revert` learns to undo it in one call, and finds that call by the old name in a later chat.
- **Part C, Evermatter notices.** A second page for a known name is questioned before it is made. Two pages that share a name and a contact value give one offer, in a sentence the assistant can repeat. A pair that only a name joins goes to the assistant first, not to the person.

Nothing is deleted in any part.

## Existing parts, and the gap of each

| Part | What it gives | Gap |
|---|---|---|
| `fold-duplicate` (`duplicate_fold.py`) | retires a copy, reverses byte for byte | identical Sources and Evidence only; no merge of text, no redirect, no offer |
| Prior paths (`moved_from`, `prior_paths`) | an old path and file name lead to the page, in Python and in Rust | only for a page's own moves; no id; a live title wins over an old file name |
| Curation lane (`curation.py`) | sealed plan, resume, compensation | no step that joins two notes; `curation.revert` undoes only a promotion |
| `identity_decision` (`link.py`) | asks before a second page with the same name | exact names only; an accepted `distinct` fails on a reserved path; the answer is not kept |
| Due items in recall, `structure_suggestion` in writes | one item per reply, with decisions remembered | no family for two pages that are one; no field for a ready call |

The change extends these parts. It adds no table, no store and no second approval flow.

## Capabilities

### New Capabilities

- `page-merge`: the merge, who may see it, its record on the kept page, its undo, and when two pages are offered as one.

### Modified Capabilities

- `stable-memory-references`: a merged page's memory id and short id lead to the kept page, and find the undo.
- `command-surface`: an archived page claims no name and can move back.
- `governed-curation-lane`: the merge step, which only the server derives.
- `write-time-identity-candidates`: the question before a second page, and a page for a second person of one name.
- `attention-queue`: the review family `page_merge`.

## Impact

- Code: `page_lineage.py`, `memory_refs.py`, `page_names.py`, `vault.py` (link order), `unit_fold.py`, `entity_candidates.py`, `kind_move.py`, `move_file.py`, `semantic_writes.py`, `curation.py`, `due_state.py`, `link.py`, the recall and write replies, and `native/read-engine`.
- Stored data: one new frontmatter field, `merged_from`, on kept pages. `OWNER_SCHEMA_VERSION` does not rise.
- Skill: step 6 of `evermatter-merge` becomes one call.

## Out of scope

- A failed write that is sent again after its cause was repaired still gets its old receipt. Another change owns write intake.
- Pages whose names share nothing, such as a nickname that no page lists as an alias, are not offered. A person can still ask for that merge.
