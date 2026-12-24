# Design

## Context

Three doors serve a recall. The connector cuts its default reply to `max_chars`: 6,000 characters by default, 8,000 at most (`recall_fit`). REST, the CLI and `response_detail="full"` are not cut. The session hook asks REST and prints what it chooses.

In a cut reply, status and titles use up the room. The lines of ordinary pages have no place at all.

## Decisions

### 1. The lines stand on their lead

An item of `task_context.candidates` or `turn_slice.items` gets the field `lines`, and `more_lines_on_page` when the page holds more. Each line has its `text`, the nearest heading as `under`, and its marks. A page that stands in both lists has its lines once, on the lead.

An earlier draft built a second block. That block had to take over links, passages and marks from the leads, it needed a next step of its own, and pages stood in it that the cut reply no longer named. On the lead all of that stays where it is: the title, the ref, the marks, the links, the record of what was delivered and the next step.

Pages that only a recorded position names get no lines. A position already gives its statement.

### 2. Which pages

The first eight different pages of both lists, leads first. No lines are read for a page whose lead says that another page replaced it, when that page is named too, and none for the open skill or method of the reply.

### 3. Which lines

- The body comes from `context_task.project_source`, which strips withheld units and returns nothing below full release. An excerpt-level caller gets no lines of such a page and no count.
- A line is a list item, a paragraph or a table row. Text of fewer than four words, code and comments are no lines.
- The score is the sum of the rarity of the request's content stems that the line or its heading holds, from the term statistics that the recall already reads. Stems of the page's title do not count, because every line of the page answers to those. A line without a score is never given.
- A page offers its four best lines, and all pages together at most 3,000 characters. The strongest lines of all pages come first. An item shows its lines in page order.
- A line of more than 60 words keeps the whole sentences around its best match, with `…` where text was left out. A sentence is never cut. A line that does not fit is skipped.

Word matches are the first version because the tests used them. A ranking model is a later change with its own measurement.

### 4. The standing of a line

A line that is a unit takes its marks from unit admission: `replaced`, `expired`, `review_due`, and the unit's own `credence` and `verdict`. A replaced or expired unit is given only when nothing on the page replaced it by a line that is given. A unit whose state could not be proven says `unproven`. Ordinary text has no state and carries no mark of its own; the marks of the lead stand beside it. `recall_summary` keeps these fields for a line, and no form of the reply gives the text without them.

The terminal filter already compares the version and release of a lead's page with those at the time of reading, and drops the lead when they changed. The lines go with it. An item of the slice gets the same look when it holds lines, and units are decided again as `positions.guard_block` does it.

### 5. The room in the connector's compact reply

`recall_fit` first makes the reply without the lines, by the same code as with the setting off. Then it puts the lines on the items that this reply still names, and nothing is cut a second time.

- When that reply was not cut, the lines take only the room that is left up to `max_chars`. Nothing gives way.
- When it was cut, more room comes in two steps, each only when more lines fit by it. First the items of the two lists lose their descriptions. Then they lose their links, which join `links_omitted`. A first link that replaces, corrects, contradicts or settles stays, because an agent must not miss that a page is no longer the last word.

The lines take the largest number of characters that fits, at most two fifths of `max_chars`. The weakest are left out first. When none fits, the reply is the one with the setting off, descriptions and links included. No page leaves the reply, and every field outside the two lists is the one of the reply with the setting off, except the continuity token.

Lines that an item loses here are not reported as cut memory: `more_lines_on_page` counts them. `omitted` names the two lists only when the cut before had named them.

The cut fills the reply up to its limit, so the free room alone is no choice there. The agenda's room was considered and left: it would cost another block its content and change what a canonical requirement promises about it.

REST, the CLI and full detail are not cut: the lines are added, at most 3,000 characters, and nothing gives way.

### 6. The next step

It stays as it is. Where the reply names a lead it says to open that lead, and this is right with lines too: they are a part of the page. An agent that a line already answers needs no step.

### 7. The session hook

It prints no lines in this version. Its text has a limit above which a client shows only a preview, and the hook does not measure its whole text yet. Lines there need that first.

### 8. Time

The stage runs inside the request's budget, starts only with room left for the final filter, and skips a page above the existing size limit for a semantic source. The projections that `context_task` read for the leads are handed on to it, so that a lead's page is not read twice. A stage that does not run leaves the reply as it is today.

### 9. The setting

`EVERMATTER_RECALL_PAGE_LINES`, default `off`, read by one function. Off, the reply is byte for byte what it was. The engine reads the same value from its frame.

## Proof

Every number is fixed in writing before the first answer. Both arms are answered by the same model, and readers that did not build this mark the answers blind.

**Before the build.** A program makes the replies of both arms at the default size from kept replies, by the rules of section 5, and checks field by field that nothing else differs. The requests are those whose needed line is new in the reply, one whose needed line is lost to the room, and others drawn by a fixed seed.

1. *An agent that stops at the reply:* no tools. Pass when at least two thirds of the newly covered requests are right with lines and not without, and at most one more answer is wrong in all.
2. *An agent that can open pages,* only after a pass: a read tool over a copy of the pages. Stop when clearly fewer agents open a page where the line is missing, or clearly fewer answers are right, or two more are wrong.

What follows from each result: a pass in both opens the build. A stop in either ends this change, and it is closed with its numbers. A result between the marks leads to one repair of the form and one more run, not to a build.

**After the build, before it is switched on:**

- On at least 40 requests that nobody used while building this, drawn from real use: how many replies hold the needed line, counted without a model, and right and wrong answers of both arms. It is switched on only when more are right and not more are wrong. Without a gain it stays off.
- Half of those requests have their answer in a row, a position or a rule, and there the answers are not worse.
- On a small new memory with a handful of pages, a first reply holds the line that answers.
- The latency gate of the recall stays green, and both engines give the same bytes or a refusal by name.

## Risks

- **An agent takes a part for the whole.** Whole items, the count of further lines and the unchanged next step answer that. The count of wrong answers decides.
- **An agent stops earlier because a line looks like the answer.** The second step of the test looks for that.
- **Descriptions and most links leave a cut reply that holds lines.** An answer can stand in a description. The test holds such a request on purpose. A link that says that a page was replaced, corrected, contradicted or settled stays.
- **Common words pick a poor line.** Rarity and the title rule lower that.
