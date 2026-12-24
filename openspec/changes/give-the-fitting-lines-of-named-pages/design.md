# Design

## Context

Three doors serve a recall. The connector cuts its default reply to `max_chars`: 6,000 characters by default, 8,000 at most (`recall_fit`). REST, the CLI and `response_detail="full"` are not cut. The session hook asks REST and trims to a limit of its own.

In a cut reply, status and titles use up the room. Recorded positions yield early, and the lines of ordinary pages have no place at all.

## Decisions

### 1. The block is built before the terminal filter, and nothing else moves

`page_lines` is built in `op_activate_context` once the leads, the slice and the positions are known, before `recall_summary.attach`. The filter decides the block again and removes credentials from it. No other block changes there. The skills list, the slice and the leads stay whole for REST, the CLI and `response_detail="full"`, which still list all skills.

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

### 5. The room in the connector's compact reply

`recall_fit` first makes the reply without the block. That is the reply with the setting off, by the same code. Then it puts the lines into that reply, and nothing is cut a second time. So what the owner relies on cannot be pushed out by a line: rules in force, rows, positions, limits, skills, the saving policy and every other field are the ones of the reply with the setting off.

The room comes from what the reply has left of `max_chars`, and then in this order, each step only when more lines fit by it:

1. A lead or slice item whose page has a line in the reply leaves its list. The page's entry in `page_lines` takes over what the lead said beside its title: links and their count, a recording passage, and the marks of a page that another one replaced.
2. The other leads and slice items lose their description and their links, and the links join the count `links_omitted`. The title, the ref and the marks stay, so the reply names every page that it names with the setting off.
3. The agenda shows its counts, with the sentences that `recall_fit` already has for that form, and joins `omitted`. The continuity token takes back that the caller holds the agenda, as it does today.

The block takes the largest number of characters that fits by these steps, at most two fifths of `max_chars`: 2,400 at the default size. Its weakest lines are left out first. When no line fits, the reply is the one with the setting off.

A reply that was not cut is treated in the same way. REST, the CLI and full detail are not cut: the block is added to them, at most 3,000 characters, and nothing gives way.

`Fitted.packet`, from which the deliveries are recorded, keeps a lead that moved into the block, since the reply holds its ref.

Two other ways were counted on the requests of the small test and left. When the cut ran again beside the block, the reply lost rules in force. When all other fields stayed whole and only the room of the lines' own pages was used, hardly any line fitted.

### 6. The next step

The step is chosen as today, without looking at the lines. One function then puts the state `page_lines` in its place when the reply holds a line and the chosen state is `skill_check`, `task_read`, `related`, `reply_cut` or the short "ask again" of the cut. Every other state stays: a reset, an ambiguous message, a selected method, a due review, rows to read, an unfinished recall.

It runs where the reply is final: after the terminal filter for REST, the CLI and full detail, and after the lines are put in for the compact reply. The filter keeps the step that it replaced beside the block's pin, and the cut starts from that one. So a reply without a line never speaks of lines, and no step is chosen twice.

The sentence is fixed and stays within the limit of 240 characters that `read_next_action` sets for every move: answer from a line in `page_lines` that settles this; a listed skill that covers the turn comes first; open the page with the read call before relying on a part of a fact or saying that memory does not hold it.

`user_summary` counts the leads as today. It does not say that nothing was found when the reply holds lines.

### 7. The session hook

The hook prints the lines with their marks in a room of their own of at most 1,500 characters, beside the positions and not from their room, and says how many it left out. Its limits for the other blocks stay, so its text grows by at most that much.

### 8. Time

The stage runs inside the request's budget, starts only with room left for the final filter, and skips a page above the existing size limit for a semantic source. The projections that `context_task` read for the leads are handed on to it, so that a lead's page is not read twice. A stage that does not run leaves the reply as it is today.

### 9. The setting

`EVERMATTER_RECALL_PAGE_LINES`, default `off`, read by one function. Off, the reply is byte for byte what it was. The engine reads the same value from its frame.

## What was left out on purpose

Lines that an earlier turn of the conversation gave may come again. Leaving them out needs a record in the continuity token, which itself takes room in the reply. It also goes wrong when a client trims what it received. Two fifths of the reply bound the cost.

## Proof before it is switched on

Marks fixed before any run. Every reply has the default size of the connector, and both arms, with the setting on and off, are answered by the same model. The answers are marked blind by readers that did not build this.

**Before the build.** A program makes the replies of both arms for the requests of the small test, from kept replies and by the rules of section 5. It checks field by field that the arms differ only in what section 5 names. Right answers by both markers, and wrong ones, have to meet the numbers that were fixed before the run. Otherwise nothing is built.

**After the build, before it is switched on:**

- On at least 40 requests that nobody used while building this, half of them with an answer that stands in a row, a position or a rule: right answers not fewer than with the setting off, and wrong ones not more.
- On requests that need one of the owner's skills, written by somebody who has not seen this design: the agent opens the skill as often as with the setting off.
- On a small new memory with a handful of pages, a first reply holds the line that answers.
- On requests that name a project whose main page holds the answer, the reply holds that page's fitting lines.
- One set through the session hook, where the lines must arrive.
- The latency gate of the recall stays green, and both engines give the same bytes or a refusal by name.

## Risks

- **An agent takes a part for the whole.** Whole items, the mark for more and the next step answer that. The count of wrong answers decides.
- **An agent misses a skill, or an agenda item that gave way to a line.** The step names a fitting skill first and the agenda keeps its counts. The skill set and the unused requests above decide.
- **Common words pick a poor line.** Rarity and the title rule lower that.
