# Add Query-Centred Excerpts

## Why

An answer-level evaluation on a replayed vault, with agents answering multi-note questions through the
Evermatter tools, found a recurring failure: the page that held the answer was shown to the
agent and never opened. Nothing shown said that the page held the answer:

- A search hit's excerpt is not chosen for the query. A keyword excerpt opens around the first place where
  the first query word occurs, and a semantic excerpt is the opening of the matched chunk. A page whose
  answer sits in a later section, or deep inside its matched chunk, shows an excerpt from the wrong part.
- A `recall_context` task lead arrives as a title and a read ref only, so the agent cannot tell which lead
  answers the turn.

Agents then opened recap or sibling pages and answered from those.

## What Changes

- A search hit's excerpt shows the part of its text that holds the most of the query: the window of about
  220 characters that holds the greatest weight of distinct query words, where a word weighs less the more
  places of the text hold it. A semantic hit looks inside the chunk its ranking matched, so the section stays
  the one the ranking chose. A text that holds no query word keeps today's excerpt. The size bounds, the
  compact cut and every release rule are unchanged.
- A task lead in `recall_context` carries `excerpt`: the part of the lead's released page text that holds
  the most of the turn's and the focus's content words, chosen the same way. A lead with no such word, a
  skill lead and a lead whose release changed its text for the caller carry none. The excerpt counts in the
  packet's allowance; a lead that fits only without it is served without it.
- The compact recall reply keeps a lead's `excerpt`; no other block gains one.

## Impact

- Affected capabilities: `find-recall-efficiency` (how a hit's excerpt is chosen) and `context-activation`
  (a task lead's excerpt).
- Output shape: `task_context.candidates[]` gains an optional `excerpt`. Search hit shapes are unchanged.
- Cost: a bounded number of substring scans per hit over text already in memory, and no added query. A
  predicate that only asked whether a page matches no longer builds an excerpt.
- Privacy: search excerpts are still chosen before the release projection and pass through it unchanged.
  A lead's excerpt is cut from the page text the caller's own read releases whole, and is withheld when that
  release changed the text.
- Not changed: the start-of-turn hook still shows leads without excerpts.
