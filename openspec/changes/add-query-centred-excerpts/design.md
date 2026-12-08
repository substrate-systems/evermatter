# Design

## Decision: weigh query words by their rarity in the hit's own text

The ranking already chose the page and, for a semantic hit, the chunk. What is missing is where inside that
text the answer sits. Three inputs were available: matched semantic units, passage scores and lexical
matches. Matched units exist only for unit filters, so most hits have none. The passage ranking chose the
chunk but scores no position inside it. A corpus document frequency for each query word would rank words
well, but the keyword lane reads it only under a term budget and does not hand it on, so using it would add a
catalogue query to every search.

The selector therefore works on the text the hit already holds. Each distinct query word, and its stem, is
looked for at the start of a word. A word weighs one over the number of places it holds in this text: a word
the page repeats everywhere, such as its subject or a function word, places the excerpt less than a word the
page says once, which is where an answer usually is. The window holding the greatest weight of distinct words
wins; among equals, the one whose words sit closest together, then the earliest. It opens at the start of
the line holding its first matched word when that line starts within the window's slack, and it never cuts
a word.

No word list is involved: the weight comes from the text, so the rule is the same in every language. A
non-ASCII word matches anywhere, not only at a word start.

## Bounds

At most 16 distinct query words, 64 places per word and 256 substring scans per word form. The text is the
page body or the matched chunk, already in memory. Predicate callers that only ask whether a page matches
use a separate check and do no window work.

## Release plane

A search excerpt is chosen from the same text as before, before the release projection, which then strips or
withholds it exactly as it did. A lead's excerpt is cut from the released page body of the lead's own
projection, after origin carriers are removed, so it is a part of what the caller's read returns. When the
release changed that body for the caller, the lead carries no excerpt, as a search hit under a release strip
carries none. The final guard re-checks the lead's source version, which covers the body the excerpt came
from.

## Allowance

A lead's excerpt is charged in the task block's allowance as part of its line. A lead is admitted with its
excerpt when both fit, and without it when only the lead fits, so excerpts never cost a lead.
