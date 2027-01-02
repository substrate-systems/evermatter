# Design

## Context

Recall finds pages first and quotes lines second. The lines come from blocks that each select one kind by a declared trait. The unit search reads the same lines of every kind, because each typed line of a compiled page is one indexed unit.

## Decisions

### 1. The unit search ranks the lines

The block calls `lexstore.search_semantic_units_result` with the message's words and the reached pages as `allowed_parent_paths`. The material lane of the working set and the unit part of `search_memory` use the same call. It counts a rare word for more than a common one, divides by a line's length, and gives no weight to a word that no line holds. So a misspelled name has no say and the other words decide, and a long block does not win by its size.

There is no threshold beyond a match. A line that shares one common word with the message can therefore appear; the block's framing says so. A threshold would be a second way to choose, with its own faults.

### 2. The pages are the ones the turn reached

They are the task context's pages, the turn slice's and those of the domain profiles that the turn touched, each one that the caller may see. A profile serves as much of its page as fits, in the page's order, so the line that answers can be the one it left out.

### 3. Admission is that of the other unit blocks

`session_units.admit` reads each line from its page's own bytes and applies lifecycle, replacement and release. `session_units.current` drops what expired or has not begun. Pages are admitted one at a time, best line first, until no unread line could still be chosen. One page that cannot be read then costs only its own lines, and the block says `partial`.

Only semantic units are lines: typed lines and blocks of compiled pages. A plain paragraph, a plain bullet without a category and a captured Source give none. `search_memory` still finds them.

### 4. Bounds

Three lines of a page and six of a reply keep one page from filling the block. 8,000 characters is the most that a vault can give `positions`. It is a constant, because no case asks for a setting. These bounds hold for a first page; a next page of the block (`page-recall-lists`) has none of them. A line that does not fit is named by reference and costs no other line its place.

The block runs under the time cap of the rules in force, `request_budget.standing_rules_seconds()`. It compiles after every block whose lines it must not repeat.

### 5. Release

- The block is decided again at the terminal, by the guard of `positions`: each line, each reference and each line that is only counted. Any failure withholds the whole block, so a count cannot tell of a line that the caller may not see.
- A caller who is served excerpts gets one excerpt of a page, not one per block: the characters that other blocks show of the page count against the same bound.
- In a vault that the store holds, the search counts words for a filtered caller over the pages that this caller is released, so withheld pages do not move the order. In a vault of plain files, or while the store's admission rows are behind, the search has no such cut: withheld pages then give no line and no name, and can still shift the order of two released lines. `search_memory` and the packet's other unit lanes have the same limit.

### 6. Place and cut

The block stands after `positions` and `standing_rules` and before the agenda. `recall_fit` first shortens it to three lines, as it does with the other lists. It drops the block after the general lists, the records and the positions, and before the leads and the rules.

A reply in which no line matched, and nothing failed, carries no block: its absence means that nothing was found. A failure is a state with its reason, and `limits` names it.

### 7. The summary

With many leads the summary names three. Leads that the message names (`match: named`) now come first among those three. The leads themselves, their order and their count stay as they were. When a turn reached only a domain profile, the pages of the matching lines are what the summary counts, so it never says that nothing matches beside a line that does.

### 8. Two engines

Python is the reference. The read engine serves an unfiltered owner only. It ports the block as one part, whose rules (caps, room, framing) come from Python with each call. When the ranked read fills its 512 rows, the engine leaves the recall to Python.

## Rejected

- Showing the best line in each lead's description: it changes every lead and its size, and a lead has no reference to the line.
- Widening `positions` to every kind: its framing says that the lines are the person's own views.
- Ordering the leads by their matching lines: it changes which pages a recall finds first, which is a separate question.

## Undo

Revert the change. The reply then lacks the block, and the summary names leads in their order. The extra column of `served_context` stays and nothing reads it.
