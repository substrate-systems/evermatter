# Design

## Context

A recall already finds pages well enough for the lines to matter, and two of its parts already give text: `positions` serves dated positions, and a lead can carry the passage of a recording that matched. Nothing gives the lines of an ordinary page.

The terminal filter releases the packet after the activation returns. `recall_fit` then cuts the released packet to `max_chars`. The store snapshot is closed by then.

## Decisions

### 1. The block is built before the terminal filter

`page_lines` runs at the end of `op_activate_context`, after the leads, the slice and the positions are known and before `recall_summary.attach`. The filter then decides the block again and removes credentials from it, as it does for `positions` (`pin` and `guard_block`). Building it beside `recall_fit` was the first idea. Text read there would skip the filter.

### 2. Which pages

The pages that the reply names, in this order: `task_context` leads, `turn_slice` items, `positions` items. Each page counts once and the first eight are read. A page whose lead says that another page replaced it is left out when the successor is named too, and else keeps the lead's mark. A page that is itself the open skill or method of the reply is left out, since the reply holds it.

### 3. Which lines

- The body comes from `context_task.project_source`, which strips withheld units and returns nothing below full release. An excerpt-level caller gets no block entry for such a page, and no count.
- A line is a list item, a paragraph or a table row, with its nearest heading. Text of fewer than four words, code and comments are no lines.
- The score is the sum of the rarity of the request's content stems that the line or its heading holds. Stems of the page's title do not count, because every line of the page answers to those. Rarity comes from the term statistics that the recall already reads.
- A page gives its first two lines and its four best lines with a score above zero, in page order.
- A line longer than 120 words keeps the whole sentences around its best match, with `…` where text was left out. A sentence is never cut.
- Limits: 1,500 characters for a page and 6,000 for the block. A line that does not fit is skipped, never shortened further.

Word matches are the first version because the test used them and both engines already hold the same stems and rarities. A ranking model for lines further down on a page is a later change with its own measurement.

### 4. The standing of a line

A line that is a unit takes its state from unit admission: `replaced`, `expired`, `review_due`, and the unit's own `credence` and `verdict`. A replaced or expired unit is given only when nothing on the page replaced it by a line that is given; it then carries the mark. When the state could not be proven, the line says `unproven`.

### 5. What gives way

The block frees its own room. The order is fixed:

1. With at least one line in the block, the skills list takes the form that `recall_fit` already gives a short reply: the turn's own items, a count and the two calls.
2. A `turn_slice` item whose page has lines drops its description, which says less than the lines.
3. The block shrinks from its last page until it is no longer than what steps 1 and 2 freed, or 3,000 characters when they freed less, as on a later turn on which the list is not sent again.

So a first reply never grows, and a later one grows by at most 3,000 characters and stays within `max_chars`. The shortened list is not recorded as delivered. A later turn without lines therefore still offers it whole, as after a cut.

`recall_fit` gets one row for the block: it yields after `positions` and before `task_context`. It is a list, so it shortens by whole pages from the end.

### 6. The next step

A new state, `page_lines`, comes after `method_selected` and before `skill_check` and `task_read`. Its text tells the agent to answer from a line that settles the request, and to open the page with the read call before it relies on a part or says that memory does not hold the answer. Higher states stay first: a named skill, a cut Records read, a reset and a budget cut.

### 7. Time

The stage runs inside the request's budget. It starts only with room left for the final filter, reuses projections that the leads already read, and skips a page above the existing size limit for a semantic source. A stage that does not run leaves the reply as it is today, the whole skills list included.

### 8. The setting

`EVERMATTER_RECALL_PAGE_LINES`, default `off`, read by one function. Off, the reply is byte for byte what it was. The engine reads the same value from its frame.

## Proof before it is switched on

Marks fixed before any run. The answers are marked blind by people or agents that did not build this:

- On the requests of the small test, right answers from the first recall reach the mark that was fixed before it, and wrong answers do not exceed those with today's reply by more than two.
- On a set of ordinary turns no answer gets worse.
- On a set of requests that need one of the owner's skills, written by somebody who has not seen this design, each skill that today's reply shows is still in the reply. This is checked by program.
- The median length of a first reply is not above today's.
- The latency gate of the recall stays green, and both engines give the same bytes or a refusal by name.

## Risks

- **An agent takes a part for the whole.** Whole items, the mark for more and the next step answer that. The count of wrong answers decides.
- **An agent misses a skill that the short list left out.** The turn's own items stay, and session start still lists all. The skill set above decides.
- **Common words pick a poor line.** Rarity and the title rule lower that. The first lines still say what the page is.
