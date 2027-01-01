# Show the saved lines that fit

## Why

A person saves one useful line on a page about something broader: where to get a thing, which repair worked, what an
experiment settled. Weeks later they type a short need. Recall finds the page, if it finds anything, and returns its
title. The line stays unread, and the agent answers without it.

Three causes, each seen in a replay:

- A lead is a title, or a title and the page's description. Nothing says what on the page fits the message.
- Words are compared with whole pages. A strong line on a long page has no more weight than any other word there.
- The one search that ranks single lines covers only the categories that the role registry projects as methods.

The index already holds a meaning vector for every typed line. Recall does not use them.

## What changes

- Recall's reply gets one small block, `fitting_lines`: the saved lines, of any category, that fit the message best, from
  the pages that the reply already reaches.
- The leads, their order, and every other block stay as they are. The block yields before `positions` and before the
  third lead when a reply is cut.

## Impact

- `src/evermatter/`: a new module beside `positions.py`, which lends its filling, pinning and guard; `embedding_index.py`
  (a batch form of the existing read of one page's line vectors); `lexstore.py` (the rarity of the turn's kept terms, which
  the page search already reads); `working_set.py` and `context_task.py` (the message's vector, its
  chance level and the order of the served leads);
  `context_views.py` and `commands.py` (compile it); `governance/egress.py` (its guard and its place in the full reply); `recall_summary.py` and `recall_fit.py` (the compact reply and the cut);
  `served_context.py`; the activation conventions (one budget); the retrieve hook.
- `native/read-engine`: no change yet. The Rust engine does not know the block, and nothing makes it leave such a recall to
  Python: where its recall path is switched on, the reply lacks the block. So that path stays off until the engine has the
  same block, which comes before the release (task 3.1).
- No new index, no change to stored data, no model call beyond the message vector that recall already has.
- Archive order: after `keep-owed-lines-longer-than-later-leads`, `make-room-in-cut-recalls` and
  `keep-what-a-turn-needs-in-recall`. The order of a cut here joins the texts of the first two, as the code has it.
