# Design

## 1. A missing vector takes the word rank

Rank fusion adds one contribution for each lane. A statement without a vector gets nothing from the vector lane, which is the score of a statement whose meaning is as far from the query as possible. Nobody measured that: the vector is only not there yet. With enough statements that have both ranks, the one without a vector leaves the results, although its words fit best.

The word rank is the only evidence on this statement, so it stands in for the missing one. In hybrid mode the statement gets the contribution that the vector lane gives to that rank. Vector mode has no fused score, and a cosine and a word score share no scale. There the two orders are merged by place, and on the same place the better word match goes first.

The alternatives were worse. A fixed middle rank ignores the words. Leaving the lane off costs every other statement its meaning. Making the vector during the search would let a read wait for indexing work.

## 2. Everyday words lend no rank

With the first rule alone, a statement that shares only "the" with the query gets two contributions for it, and stands before the statement that answers in other words. A shared everyday word says nothing about meaning.

A word is everyday when more than half of the statements that the filter admits hold it. That is the point where word ranking gives a word a weight below zero, so the rule reuses the test that ranking already has. It needs no word list for any language. In a category about cranes, "crane" is an everyday word too.

The fallback is for a query in which every word is everyday. Then no better evidence exists, so each match lends its rank. A query word that no statement holds is not everyday: it shows that the query asks for more than the shared words, so the fallback does not apply.

The cost is small. In hybrid mode an everyday match keeps its contribution from the word lane. In vector mode it follows the statements that have a vector.
