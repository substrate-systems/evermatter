# Design

## Decision: weigh query words by their rarity in the hit's own text

The ranking already chose the page and, for a semantic hit, the chunk. What is missing is where inside that
text the answer sits. Three inputs were available: matched semantic units, passage scores and lexical
matches. Matched units exist only for unit filters, so most hits have none. The passage ranking chose the
chunk but scores no position inside it. A corpus document frequency for each query word would rank words
well, but the keyword lane reads it only under a term budget and does not hand it on, so using it would add a
catalogue query to every search.

The selector therefore works on the text the hit already holds. Each distinct query word, and its stem, is
looked for at the start of a word. A stem counts only where the whole text word at that place stems back to
the same stem, or equals the query word's surface form. A word weighs one over the number of places it holds
in this text: a word the page repeats everywhere, such as its subject or a function word, places the excerpt
less than a word the page says once, which is where an answer usually is. Windows are anchored at each place
and rank by the greatest summed weight of distinct words in the window; ties rank by the smallest span that
covers those distinct words from the anchor, then by more places in the window, then by the earliest anchor.
The excerpt opens no further back than half its length before the covering span and never more than forty
characters before its first match. It opens at the nearest line start inside those bounds when one exists,
and it never cuts an ASCII word.

No word list is involved: word-start matching and stemming apply to ASCII words, other scripts match
anywhere, and a case fold that changes the text's length yields no lead excerpt.

## Bounds

At most 16 distinct query words, 64 accepted places per word and 256 stem-verification rejections per word
form. The text is the page body or the matched chunk, already in memory. Predicate callers that only ask
whether a page matches use a separate check and do no window work.

## Release plane

A search excerpt is chosen from the same text as before, before the release projection, which then strips or
withholds it exactly as it did. A lead's excerpt is cut from the released page body of the lead's own
projection, after origin carriers are removed, so it is a part of what the caller's read returns. When the
release changed that body for the caller, the lead carries no excerpt, as a search hit under a release strip
carries none. The final guard re-checks the lead's source version, which covers the body the excerpt came
from.

## Allowance

A lead's excerpt is charged in the task block's allowance as part of its line. Every lead, first link,
method, named-lead pass and links-tail pass is seated first. Excerpts are then computed lazily for the
served leads in lead order, skipping a page also served as a method, a named lead re-added for links, and a
skill lead. When one excerpt does not fit it is dropped and the next lead is tried, so excerpts never cost a
lead, a link or a method.
