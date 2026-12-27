# Design

## 1. A missing vector takes the word rank

Rank fusion adds one contribution for each lane. A statement without a vector gets nothing from the vector lane, which is the score of a statement whose meaning is as far from the query as possible. Nobody measured that: the vector is only not there yet. With enough statements that have both ranks, the one without a vector leaves the results, although its words fit best.

The word rank is the only evidence on this statement, so it stands in for the missing one. In hybrid mode the statement gets the contribution that the vector lane gives to that rank. Vector mode has no fused score, and a cosine and a word score share no scale. There the two orders are merged by place, and on the same place the better word match goes first.

The alternatives were worse. A fixed middle rank ignores the words. Leaving the lane off costs every other statement its meaning. Making the vector during the search would let a read wait for indexing work.

## 2. Each word match lends its rank, also a common word

A statement that shares only "the" with the query takes its word rank too, so it can stand above the statement that answers in other words. An exception for words that more than half of the statements hold would prevent that. It was tried and removed, because it brings the first fault back.

In a category about cranes, "crane" is on most statements. With the exception, a new statement that shares only "crane" with the query gets one contribution, and each older one gets two. The new statement then comes last and leaves the results at the limit. The number of statements that hold a word does not tell the topic of a category from an article.

The two errors do not cost the same. A rank that is lent wrongly puts the answer lower until the vector exists. A rank that is withheld wrongly hides a statement that was just saved.

The accepted cost grows with the number of new statements. When many of them share a common word with the query, a hybrid search can return them all before the answer.

A word that most statements hold ranks them by little more than their length. So a new statement that shares only that word, and is longer than the others, can still leave the results at the limit until its vector exists. A search by words alone gives it the same place.
