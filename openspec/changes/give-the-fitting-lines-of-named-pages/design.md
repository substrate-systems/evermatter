# Design

## Context

Three doors serve a recall. The connector cuts its default reply to `max_chars`: 6,000 characters by default, 8,000 at most (`recall_fit`). REST, the CLI and `response_detail="full"` are not cut. The session hook asks REST and trims to a limit of its own.

In a cut reply, status and titles use up the room. Recorded positions yield early, and the lines of ordinary pages have no place at all.

## Decisions

### 1. The block is built before the terminal filter, and nothing else moves

`page_lines` is built in `op_activate_context` once the leads, the slice and the positions are known, before the next step is chosen and before `recall_summary.attach`. The filter decides the block again and removes credentials from it. No other block changes there. The skills list, the slice and the leads stay whole in every reply that is not cut, so `response_detail="full"` still lists all skills.

An earlier draft shortened the skills list in every reply to make room. It broke the full reply, it needed a stage after the filter that two of the doors do not have, and in a cut reply the list is short already.

### 2. Which pages

The pages that the reply names, in this order: `task_context` leads, `turn_slice` items, `positions` items. Each page counts once and the first eight are read. A page whose lead says that another page replaced it is left out when the successor is named too, and else keeps the lead's mark. A page that is itself the open skill or method of the reply is left out, since the reply holds it.

### 3. Which lines

- The body comes from `context_task.project_source`, which strips withheld units and returns nothing below full release. An excerpt-level caller gets no entry for such a page, and no count.
- A line is a list item, a paragraph or a table row, with its nearest heading. Text of fewer than four words, code and comments are no lines.
- The score is the sum of the rarity of the request's content stems that the line or its heading holds. Stems of the page's title do not count, because every line of the page answers to those. Rarity comes from the term statistics that the recall already reads.
- A page offers its first two lines and its four best lines with a score above zero, at most 2,000 characters.
- **The strongest lines of all pages come first.** First lines without a score come after every scored line. The block holds at most 3,000 characters and shows the taken lines by page, in page order. On the requests of the small test this order kept more of the needed lines in little room than one line of each page in turn.
- A line longer than 120 words keeps the whole sentences around its best match, with `…` where text was left out. A sentence is never cut. A line that does not fit is skipped.

Word matches are the first version because the test used them and both engines already hold the same stems and rarities. A ranking model for lines further down on a page is a later change with its own measurement.

### 4. The standing of a line

A line that is a unit takes its state from unit admission: `replaced`, `expired`, `review_due`, and the unit's own `credence` and `verdict`. A replaced or expired unit is given only when nothing on the page replaced it by a line that is given; it then carries the mark. A unit whose state could not be proven says `unproven`. An ordinary paragraph, list item or table row has no state, so it carries no mark. Its entry carries the page's own marks.

The mark is part of the line. `recall_summary.ITEM_KEEP` does not hold these fields, so the block names its own set there. No form of the reply gives the text without them.

The filter's second look covers both kinds. Units are decided again as `positions.guard_block` does it. For other lines the page's version and release are compared with those at the time of reading. When either changed, the page's entry goes.

### 5. The room in a cut reply

`recall_fit` treats the block as follows:

- The block takes at most two fifths of `max_chars`: 2,400 characters at the default size.
- A lead or slice item whose page has lines goes first of all, because the entry holds its title and its ref already.
- The block is cut by single lines, the weakest first, and not by whole pages.
- It yields last among the blocks that this turn reached, after the leads. One line that answers is worth more than several titles. At least its strongest line stays while any lead stays.

Rows of a strongly reached collection keep the place that they have today, and so do positions. That neither has room in a default reply is a fault of its own, whose larger part is the length of the status. This change does not make it worse: a test compares the rows and the positions in a cut reply with the setting on and off.

A reply that is not cut grows by the block, at most 3,000 characters.

### 6. The next step

A new state, `page_lines`, comes after `method_selected` and before `skill_check` and `task_read`. Its sentence is fixed and stays within the limit of 240 characters that `read_next_action` sets for every move: answer from a line in `page_lines` that settles this; a listed skill that covers the turn comes first; open the page with the read call before relying on a part of a fact or saying that memory does not hold it.

The block exists when the move is chosen. When the filter or the cut leaves no line, the move is chosen again without the state, by the path that already does so for a move whose block has gone (`_points_nowhere`). `user_summary` does not say that nothing was found when the reply holds lines.

### 7. The session hook

The hook prints the lines with their marks in the room that it gives to positions today, at most 1,500 characters, and says how many it left out. Its limits for the other blocks stay.

### 8. Time

The stage runs inside the request's budget, starts only with room left for the final filter, and skips a page above the existing size limit for a semantic source. The projections that `context_task` read for the leads are handed on to it, so that a lead's page is not read twice. A stage that does not run leaves the reply as it is today.

### 9. The setting

`EVERMATTER_RECALL_PAGE_LINES`, default `off`, read by one function. Off, the reply is byte for byte what it was. The engine reads the same value from its frame.

## What was left out on purpose

Lines that an earlier turn of the conversation gave may come again. Leaving them out needs a record in the continuity token, which itself takes room in the reply. It also goes wrong when a client trims what it received. Two fifths of the reply bound the cost.

## Proof before it is switched on

Marks fixed before any run. Every reply has the default size of the connector, and both arms, with the setting on and off, are answered by the same model. The answers are marked blind by readers that did not build this:

- On the requests of the small test: right answers by both markers, and wrong ones, meet the numbers that were fixed before the run.
- On at least 40 requests that nobody used while building this, half of them with an answer that stands in a row, a position or a rule: right answers not fewer than with the setting off, and wrong ones not more.
- On requests that need one of the owner's skills, written by somebody who has not seen this design: the agent opens the skill as often as with the setting off.
- On a small new memory with a handful of pages, a first reply holds the line that answers.
- One set through the session hook, where the lines must arrive.
- The latency gate of the recall stays green, and both engines give the same bytes or a refusal by name.

## Risks

- **An agent takes a part for the whole.** Whole items, the mark for more and the next step answer that. The count of wrong answers decides.
- **An agent misses a skill or a page whose title gave way to a line.** The skill set and the unused requests above decide.
- **Common words pick a poor line.** Rarity and the title rule lower that.
