# Design

## Context

A recall already finds pages well enough for the lines to matter, and two of its parts already give text: `positions` serves dated positions, and a lead can carry the passage of a recording that matched. Nothing gives the lines of an ordinary page.

The terminal filter releases the packet after the activation returns. `recall_fit` then cuts the released packet to `max_chars`. The store snapshot is closed by then.

## Decisions

### 1. Two stages: lines before the terminal filter, room after it

`page_lines` is built at the end of `op_activate_context`, after the leads, the slice and the positions are known and before `recall_summary.attach`. The filter then decides the block again and removes credentials from it, as it does for `positions` (`pin` and `guard_block`). Building it beside `recall_fit` was the first idea. Text read there would skip the filter.

The room is made only after the filter, from the released packet, and only when at least one line survived. The filter restores the pinned text of the skills list and of the slice (`skills_context.guard_block`, `context_views.pinned_slice_block`), so a form shortened before it would come back whole. And a reply whose lines were all withheld would lose the list for nothing.

### 2. Which pages

The pages that the reply names, in this order: `task_context` leads, `turn_slice` items, `positions` items. Each page counts once and the first eight are read. A page whose lead says that another page replaced it is left out when the successor is named too, and else keeps the lead's mark. A page that is itself the open skill or method of the reply is left out, since the reply holds it.

### 3. Which lines

- The body comes from `context_task.project_source`, which strips withheld units and returns nothing below full release. An excerpt-level caller gets no block entry for such a page, and no count.
- A line is a list item, a paragraph or a table row, with its nearest heading. Text of fewer than four words, code and comments are no lines.
- The score is the sum of the rarity of the request's content stems that the line or its heading holds. Stems of the page's title do not count, because every line of the page answers to those. Rarity comes from the term statistics that the recall already reads.
- A page offers its first two lines and its four best lines with a score above zero. A page gives at most 2,000 characters.
- **The block takes the strongest lines of all pages first**, until its room is full. A page's first line comes with its first taken line, so that the reader knows what the page is. A page without a scored line gives its first line when room is left. The reply shows the taken lines by page, in page order. On the requests of the small test this order kept more of the needed lines in little room than one line of each page in turn.
- A line longer than 120 words keeps the whole sentences around its best match, with `…` where text was left out. A sentence is never cut.
- A line that does not fit is skipped, never shortened further.

Word matches are the first version because the test used them and both engines already hold the same stems and rarities. A ranking model for lines further down on a page is a later change with its own measurement.

### 4. The standing of a line

A line that is a unit takes its state from unit admission: `replaced`, `expired`, `review_due`, and the unit's own `credence` and `verdict`. A replaced or expired unit is given only when nothing on the page replaced it by a line that is given; it then carries the mark. When the state could not be proven, the line says `unproven`.

The mark is part of the line. `recall_summary.ITEM_KEEP` does not hold these fields, so the block names its own set there. Where no room is left for a line with its marks, the line is left out. No form of the reply gives the text without them.

### 5. What gives way

After the filter, in this order:

1. The skills list takes the form that `recall_fit` already gives a short reply: the turn's own items, a count and the two calls.
2. A `turn_slice` item whose page has lines drops its description, which says less than the lines.
3. The block holds at most 6,000 characters on a reply that would have carried the skills list, and at most 3,000 on a later one. The weakest lines leave until a first reply is no longer than the same reply with the setting off, and a later one is longer by at most 3,000 characters.

Growth is measured against the reply that the same call gives with the setting off, which the program already holds before step 1. The shortened list is not recorded as delivered. A later turn without lines therefore still offers it whole, as after a cut.

`recall_fit` gets one row for the block, before `records`: under `max_chars` the lines go before any row, position or lead that the reply holds today. It is a list, so it shortens by its weakest lines.

### 6. What the reply says about them

A new state, `page_lines`, comes after `method_selected` and before `skill_check` and `task_read`. When a listed skill fits the turn, its text names that skill first and the lines second, so that the block never hides a skill that applies. It then tells the agent to answer from a line that settles the request, and to open the page with the read call before it relies on a part or says that memory does not hold the answer. Higher states stay first: a named skill, a cut Records read, a reset and a budget cut.

`user_summary` does not say that nothing was found, or that a page must be opened, when a line of the reply answers. The hook that prints a recall into a session prints the lines with their marks, in the service's own words. Without that, sessions that recall through the hook would get the short list and no lines.

### 7. No line twice

Lines of a page often fit several turns of one conversation. The continuity token holds short digests of the lines that the last replies gave, at most 64. A line whose digest it holds is not sent again while its text and its marks are the same. The digest covers both, so a line that was replaced since comes again with its mark. Only what the client received is recorded: neither a line that the filter withheld nor one that the fit removed. A client that sends no token gets the lines again.

### 8. Time

The stage runs inside the request's budget. It starts only with room left for the final filter, reuses projections that the leads already read, and skips a page above the existing size limit for a semantic source. A stage that does not run leaves the reply as it is today, the whole skills list included.

### 9. The setting

`EVERMATTER_RECALL_PAGE_LINES`, default `off`, read by one function. Off, the reply is byte for byte what it was. The engine reads the same value from its frame.

## Proof before it is switched on

Marks fixed before any run. The answers are marked blind by readers that did not build this:

- On the requests of the small test, with the whole reply and not the lines alone: right answers by both markers, and wrong ones, meet the numbers that were fixed before the run.
- On at least 40 requests that nobody used while building this, half of them with an answer that stands in a row, a position or a rule: right answers not fewer than with today's reply, and wrong ones not more.
- On 20 second and third turns of a conversation: no answer worse, and the median reply longer by at most 3,000 characters.
- On requests that need one of the owner's skills, written by somebody who has not seen this design: each skill that today's reply shows is present, which a program checks, and the agent opens it as often as with today's reply.
- The same first set through the hook of a session, where the lines must arrive.
- The median length of a first reply is not above today's.
- The latency gate of the recall stays green, and both engines give the same bytes or a refusal by name.

## Risks

- **An agent takes a part for the whole.** Whole items, the mark for more and the next step answer that. The count of wrong answers decides.
- **An agent misses a skill that the short list left out.** The turn's own items stay, and session start still lists all. The skill set above decides.
- **Common words pick a poor line.** Rarity and the title rule lower that. The first lines still say what the page is.
