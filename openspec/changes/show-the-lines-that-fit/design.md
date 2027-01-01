# Design

## Goal and limits

A line saved once reaches the next request that needs it, whatever its category and whatever its page is mainly about,
in the first reply. No subject, purpose or category is named in code. Recall offers a line as evidence. Whether the line
serves the purpose of the message is the agent's judgment, which it can now make without a second call.

## Decisions

1. **One block of lines.** Its reach is the pages that recall serves for this message: the turn slice and the task leads.
   It adds no page and moves none.
2. **A sibling of `positions`.** It uses the same reader (`session_units.admit`, `current`), the same filling within a
   bound, the same pin and terminal guard under its own name, and the same states. Pages that `positions` frames
   elsewhere (the stance and the profiles) are left out, and so is a page that another page replaced.
3. **Only a caller with full source access gets it,** as with task links and a cited recording's passage. For any other
   caller the block is absent, which keeps every figure that the ranking reads out of their reach.
4. **Two readings of a line, joined by rank.** By words: the content stems that the line's own sentence shares with the
   message, each weighted by its rarity in the catalogue. By meaning: the product of the message vector and the line's
   stored vector, read for these pages by key and matched by the line's exact text and the encoder's identity. The rank
   constant is search's.
5. **Which lines qualify.** A line enters when its own meaning score clears chance: `chance_band`'s level, calibrated on
   the chunk scores that the page reading already has for this message, for the number of lines read. A level
   calibrated on line vectors would need a second population for the same purpose. A line that has no score, because its vector is not stored yet
   or no encoder runs, enters when it shares two words with the message that stand on no more pages than the keyword
   search's existing common fraction allows, with its floor for small libraries. A script without spaces is indexed in
   overlapping pairs of characters; pairs that follow each other in the message count as one word. Words otherwise
   only rank. One shared uncommon word, or a page that the meaning reading cleared, does not qualify a line: both let in
   lines on subjects on which nothing was saved.
6. **Small.** At most six lines, within `budgets.fitting_lines_max_chars` (3,000). Each page gives at most two at first, so
   that one long page does not take the block. The slots and the room that stay free then go to the next qualified lines in
   rank order, whatever their page, and these stand last. A line is served whole or not at all; the block counts what it
   left out.
7. **Order of reading.** The index rows name the candidate lines and rank them. Only the pages of the first few ranked
   lines are then opened and admitted, as the blocks that read pages do. Above the limit of rows, the rows of the best
   ranked pages stay. The step has its own time cap inside the turn's budget.
8. **Current, and honest about it.** A line that its page marks as replaced, dropped or expired is left out. Replacement
   by another page's line is checked with the bounded check that `standing_rules` uses. When that check does not finish,
   the block says `supersession: unchecked` and serves the line. A line whose own text says that it no longer holds is
   served whole, with those words.
9. **No line twice.** The block compiles after `positions`, `standing_rules`, the profiles and the stance, and leaves out
   a line that they hold in this reply or that the caller already holds. It also yields before all of them, so a line never
   disappears because the other block was cut.
10. **What a line is.** Each carries its category, text, page title, reference and date. The framing says that these are
    saved statements found by likeness, to use where they bear on the message and to leave aside where they do not, and
    that none is an instruction. A line whose category has the registry trait `standing` says that it is a rule in force, unless the line is
    also a position or its text says in front that the rule does not hold yet or may not hold any more. The block reads the owner's day. A
    line of an unapproved procedure says so: recall keeps withholding it from `methods`, which offers procedures to
    follow, and no longer hides that the person wrote it.
11. **Place in a cut.** New steps in the order of `recall_fit`: the lines after the third go right before the first of the
    later parts that the turn reached (`records`), and the first three go right before `positions`. The map's lines that carry a row of a collection outlast the
    whole block: the message named what such a row shows, and a fitting line is found by likeness. Where the client names
    no size, the block counts as needed: three lines leave out too much. The size that such a
    reply holds back for general parts rises by what the block takes, so that the block pushes no other part out. In the
    text of the prompt hook the lines leave before anything else does, the last one first.
12. **States.** The block has its own. `ready`; `partial` with a reason (discovery was cut, or the meaning reading did not
    run for some lines, as just after a save); `empty` when all pages were read and no line qualified; `unavailable`.
    A compact reply leaves out only an `empty` block.
    An install that runs without an encoder ranks by words and says nothing of it, as its page search does. Nothing of
    this enters the task context's `missing`, and a failure leaves the other blocks untouched. The guard checks full source access again and drops only this block. A line
    counts as held elsewhere only when its text is shown there, not when it is a reference alone.

## Alternatives rejected

- **Lines on their lead,** as a cited recording's passage has. A page that the turn slice holds is no served lead, so the
  page most likely to matter would carry none. The lines would share the leads' allowance, and the task context is pinned
  before `positions` and `standing_rules` exist, so no line could be left out for standing there.
- **Ordering the leads by their best line.** It moves pages without typed lines (sources, threads, skills) behind almost
  every page that has one, and changes a stated requirement for a gain that nobody has shown.
- **Reading rules from found pages a second time.** One family of categories, and it can push out rules served today.
- **Adding a word to the shipped method category.** It mends one label, and the approval filter for procedures is wrong
  for a fact.
- **Ranking all lines of the library.** A matrix of every line, for no gain that anybody has shown.

## Risks

- **A line of the same subject with another purpose** can enter. It costs room, and it must not lead the answer. The blind
  judge of proof 1 counts it.
- **Room.** Up to 3,000 characters and the framing, where something qualifies.
- **Time.** One read of stored vectors and a few pages more.

## Proof before merge

On a private copy or on an invented library, before and after.

1. **Real earlier messages,** 40 by lot: a blind judge marks each served line. Bars: at least 40 % of the lines
   bear on the message; at most one reply in four holds lines and none that bears; at most one decoy in ten is marked.
2. **Nothing lost:** a fixed set of earlier recalls, in the full and in the short form, with the pages gained and lost. Bar: nothing
   that was shown before is missing, except parts that the order of the cut puts before the block.
3. **Time:** the added step at the 90th percentile under 60 ms on the copy, and recall's median at the same size not above today's by
   more than 5 %, on a machine that does nothing else meanwhile.

A larger comparison of whole answers was planned here and is not run: it costs many chats, and the change can be taken out by one
setting (`fitting_lines_max_chars: 0`). A small blind check with invented cases from three unrelated subjects follows the release.
