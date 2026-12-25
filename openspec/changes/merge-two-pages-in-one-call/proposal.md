# Merge two pages in one call

## Why

A vault can get two pages for one person: "Bryony" from an early chat and "Bryony Vale" from a later one. Evermatter asks only about equal names, so it makes the second one without a question. The merge by hand takes many calls, and three of its results are wrong:

- The full name keeps leading to the archived page, and the kept page cannot take it as an alias.
- The archived page's memory id answers "not found", so every reference to it breaks.
- The archived page cannot move back, so the merge has no undo.

An ordinary user knows none of these terms. When they say that the two are the same person, the assistant has to do the rest.

## What Changes

- **Part A, the hand merge works.** `files.move` takes `merged_into`. Every old name, link, memory id and short id then leads to the kept page, and no link in another page is rewritten. Nobody sees a page through the merge that they could not see before. The archived page can move back. A second person with the old name still gets a page.
- **Part B, one call.** `curation.merge` adds what only the other page holds as one block and archives that page. `curation.revert` learns to undo it in one call, and finds that call by the old name in a later chat.
- **Part C, a question before a second page.** A second page for a known name is questioned before it is made.

Nothing is deleted in any part.

## Existing parts, and the gap of each

| Part | What it gives | Gap |
|---|---|---|
| `fold-duplicate` (`duplicate_fold.py`) | retires a copy, reverses byte for byte | identical Sources and Evidence only; no merge of text, no redirect |
| Prior paths (`moved_from`, `prior_paths`) | an old path and file name lead to the page, in Python and in Rust | only for a page's own moves; no id; a live title wins over an old file name |
| Curation lane (`curation.py`) | sealed plan, resume, compensation | no step that joins two notes; `curation.revert` undoes only a promotion |
| `identity_decision` (`link.py`) | asks before a second page with the same name | exact names only; an accepted `distinct` fails on a reserved path |

The change extends these parts. It adds no table, no store and no second approval flow.

## Capabilities

### New Capabilities

- `page-merge`: the merge, who may see it, its record on the kept page, and its undo.

### Modified Capabilities

- `stable-memory-references`: a merged page's memory id and short id lead to the kept page, and find the undo.
- `command-surface`: an archived page claims no name and can move back.
- `governed-curation-lane`: the merge step, which only the server derives.
- `write-time-identity-candidates`: the question before a second page, and a page for a second person of one name.

## Impact

- Code: `page_lineage.py`, `memory_refs.py`, `page_names.py`, `vault.py` (link order), `unit_fold.py`, `entity_candidates.py`, `kind_move.py`, `move_file.py`, `semantic_writes.py`, `curation.py`, `link.py`, the recall anchors, and `native/read-engine`.
- Stored data: one new frontmatter field, `merged_from`, on kept pages. `OWNER_SCHEMA_VERSION` does not rise.
- Skill: step 6 of `evermatter-merge` becomes one call.

## Out of scope

- A failed write that is sent again after its cause was repaired still gets its old receipt. Another change owns write intake.
- Finding pairs of pages that exist already: see "Later" in the design. A person can still ask for any merge.
