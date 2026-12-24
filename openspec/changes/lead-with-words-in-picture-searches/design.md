## Context

Search ranks pages by fusing word, text-vector and picture-vector lanes. A search restricted to pictures lists every picture and gives the picture lane weight 5, because a photo without text has no other evidence. Rank fusion sees only places, so the best of many unrelated pictures gets as many votes as a true match.

An earlier attempt let only pictures above the chance level vote. It moved the fault: a photo that the query describes, but that stays under that level, fell behind every picture with some text vote.

## Goals / Non-Goals

- A. A picture whose own text holds the query's words leads.
- B. When no picture holds them, no photo ranks lower than today.
- When some picture does hold them, that picture never ranks lower than today, except behind another one that a rerank prefers, and a photo keeps a guaranteed place near its present one.
- A page that release withholds from a reader never counts as one that holds the words and never takes a turn. Its place in the word lanes and in the pool of a rerank can still move the order, as it can today.
- Two engines give one order for the same search.
- Non-goal: a new score, weight or threshold.
- Non-goal: a guess, from the words of a query, that a picture is wanted.

## The setting

`EVERMATTER_SEARCH_PICTURE_WORDS` switches the turns, the look for the words and the order by path of equally similar pictures. Its default is `off`, only `on` switches it on, and `picture_words.enabled` is the one place that reads it. A change takes effect when the service restarts.

With the setting off, a search looks for no words, decides no release ahead of the ranking, gives the reranker the pool that it gave before, and sorts pictures as before. The replies, reads and cache are those of a search without this change. Nothing is stored in either position, so switching back needs no repair.

Switching on is a later step with its own delivery. It changes the default, removes the earlier sort of the picture lane, adds the user note, and needs the rule in the native engine where that engine serves searches. Until then an engine without the rule must hand a search restricted to pictures to Python while the setting is on. Today no other engine serves searches, and nothing hands one over: it is a requirement, and task 4.2 builds it.

## The rule

The input is the final order of a hybrid search restricted to pictures: fused, multiplied by the ranking factors and, when a rerank ran, reranked.

1. A picture is a **holder** when its own text holds every word of the query. Every other picture is an **other**.
2. The first turn takes the next holder. The second turn takes the next unplaced picture of the input, whatever its kind. The two turns repeat.
3. After the last holder, the rest of the input follows.

Holders and others each keep the order of the input. Three facts follow, and a test checks the last two on every list of up to 9 pictures:

- Without a holder the output is the input, so B holds exactly.
- A holder never ranks lower than in the input. "Rerank" gives the one exception.
- A photo at place `r` of the input is never below place `2r` of the output, whatever number of pictures hold a common word.

An earlier draft gave every second turn to an other. Four pictures with all the words then gave way to four with some of them, and a page of four lost two exact matches.

A search is restricted to pictures when its filters require the file kind image or video, or name recognised people. That is the present condition for the raised weight.

Three searches keep their own order:

- A vector search has no word lanes.
- A keyword search lists the newest page first. A caller who asks for that mode asks for that order.
- A search that also reaches outside the managed folder chooses its page after the turns: literal matches, then the rest, then a reserve from outside. The turns stay inside each part. Taking them again would mean a second choice of what the reserve displaces, in two code paths, for an option that is off by default.

### Rerank

A rerank scores the first `3 × limit` results of the order without turns. Turns taken before that cut would push photos out of the pool unscored, so the pool and the turns are separate:

1. The pool is what it was without the rule: the first `3 × limit` results.
2. Beside it stands the page that the turns alone would show, the first `limit` results of the output. A second turn on that page takes a picture from the first `limit` places of the input, which the pool holds. So only first turns bring new results. They are all holders, at most half of `limit`, rounded up: 5 for a page of 10.
3. The reranker scores the pool and the new results. A caller's `rerank_max_candidates` and the ceiling of 300 bound the total. A result past that bound stays behind the scored ones, in its present order.
4. The turns are taken over the reranked list. A new result takes first turns only. The second turn reads the reranked list without the new results, which is the list that a search without this rule gives. Otherwise five new results that the reranker puts first would take the second turns too, and push the best photo from place 1 to place 6.

A picture of the pool that holds the words can then stand behind new results that the reranker prefers, but never below `2r`. To keep that bound, the second turn can also place it before a new result that the reranker prefers.

A search that decides by itself whether to rerank decides on the pool alone, as today. When the rerank does not run, the page is the one that a search without a rerank shows.

### Withheld pages

Release decides each result for its reader after the search ranked it. A page can leave there under a policy rule. Turns that counted such a page would show in the order that a withheld picture, or a withheld frame of a video, holds the words. So the search asks the same release decision before it takes turns:

- A page counts only when it is released, and so is the result it stands for. It is left out before the bounds below, so it takes no place among the checked pages.
- A withheld result takes no turn. It passes on, and release drops it as today, with the notices and counts of today.

The turns are then those of the released pages alone. A test checks this on every list of up to 7 pictures, with the present order as given. It does not show that the present order is free of withheld pages. A withheld page still has a place in the word lanes, which moves the votes of the pages behind it, and it can take a place in the pool of a rerank. Both can move the order that a reader sees, with the setting off as well as on. This change does not close that.

This belongs in the search, before the page is cut, because all readers meet there. Files and a store both release a hit in one place after the search. Before it, the search cuts only what a content floor withholds from a reader who is not the owner, and in a store also what a rule withholds from that reader. A rule on the owner, and in file mode a rule on anyone, acts only after the search. The hosted projection refuses a search restricted to pictures.

The cost: a picture search for a reader from whom something may be withheld decides more pages, until 256 are released or the word lanes name no more. Withheld pages come on top of the 256, and the deadline of the call ends the look. Its result is not kept in the shared cache, because the order is that reader's own. In a store, a release decision is a required read: when the deadline passes during one, the search ends without results.

The rule promises this for the turns alone. Which pages a search lists is decided before the rule and does not change: in file mode, a video that only a withheld frame matches is still listed.

### Own text

A word lane matches the whole page: title, tags and body are one index row per page. It cannot tell a word on the picture from a word about it, so it only names candidates. The rule then reads the extracted-text section of each candidate's stored text.

| Counts | Does not count |
|---|---|
| Extracted text, as corrected | Title, file name, folder, tags |
| Current readings by a client or a person, unless doubted | Caption, album, date and camera terms |
| A video's transcript, in its page and its further parts | Its times and speakers' labels |
| The text of a video's frame or further part, for that video | Words that the reader was not sure of |
| | Notes after the extracted text |
| | Marks that stand for missing text, such as "(no text detected)" |

The caption stays out because a model or a person wrote it about the picture. It still votes in the word lanes. A mark for missing text must stay out, or the query "text" would make every photo without text a holder.

Each page behind a result is checked by itself. Words from two frames of one video do not add up.

The stored text puts a current reading above the extracted-text heading, where a caption also stands. When a page holds the words only outside its extracted text, the rule opens the page to look for readings. The stored text writes a reading's line break as a space, so for this test alone a run may have white space in it. It opens at most 32 pages in one search. Past that number the extracted text alone decides. The stored row does not tell a reading from a caption, so a captioned picture without readings also uses one of the 32.

A reading is **doubted** when its confidence lies under the floor that withholds a printed word from search. That floor exists (`ocr_models.word_floor`, 70 of 100 as shipped, with a setting), so the rule adds no number. A reading at the floor counts. So does a reading without a confidence: its reader measured none, and nobody doubted it. A doubted reading still replaces the printed words under it in the searched text, as today, so those words do not count either.

### Which pages are checked

The rule looks for the words in at most 256 pages that the word lanes matched. Results come by their better place in the BM25 and keyword lanes, equal places by path. The pages of one result come by path. The 32 openings fall in the same order. A holder behind these bounds counts as an other: it keeps its order and is never lost.

Before each page the search looks at the deadline of the call. When it has passed, the look for the words stops, and every page that it did not reach counts as an other. The reply then names `words_on_picture` among the stages that the deadline cut, as it does for other stages, and the result is not cached.

### Whole word

Text and query are split as the word lane splits them, before stemming: normalised, case folded, letters and digits only. Every word of the query must stand in the text, anywhere and in any order. "cat" does not match "category", and "painting" does not match "paint".

A Latin word of the text also matches without its accents, as in the word lane. An accent in the query must stand in the text. A script without spaces has no word marks, so the query's whole run must stand unbroken in a run of the text. A query without letters or digits has no holder.

A sign in such a script wraps between any two characters. One line break, with the spaces and tabs beside it, therefore joins two runs when a character of these scripts stands on both sides. The scripts are those that the word lane already treats as unspaced (`text_scripts`). An empty line, a punctuation mark or a break in a spaced script joins nothing, and neither do two readings.

Limit: the word lanes do not join the lines. A query whose every pair of characters is cut by a line break, such as "出口" on a sign that says "非常出" and "口はこちら", is found by no word lane, so the rule never checks that picture. Joining there would change the stored index, so it needs its own change.

### Tie-breaks

The rule adds none: it compares no scores, and the first turn is the holder's. The input's order must be the same in both engines, so its tie-breaks are part of the contract:

| Step | Order |
|---|---|
| Picture lane | Similarity descending, then the path of the picture file ascending, then the time of the frame |
| BM25 lane | Score, best first, then path ascending |
| Keyword lane | Update date descending, then path descending |
| Fusion | Score descending, then path ascending |
| Ranking factors | Adjusted score descending, then path ascending |
| Rerank | Adjusted reranker score descending, then the place before the rerank |

Paths compare by code point. The picture lane had no such order before: it partitioned and sorted with an unstable sort, so the number of pictures in the library decided between equals. The sort now takes every picture that ties at its cut and is stable. Only equal similarities change place, in a search of everything too. The other callers are the start-up warming, which drops the result, and tests.

## Alternatives

- **All holders first, then the present order.** It is the simplest rule and meets A and B. It loses on a common word: with eight flyers that say "dog", the photo of a dog starts at place 9, and in a larger library it leaves the first page. Turns bound that loss at double the place. The cost is that a holder far down the input gives every second place to the pictures before it.
- **Every second turn for a picture that is not a holder.** It bounds the photo in the same way, but it pushes holders down that already lead.
- **Turns taken again after release.** The order before the turns is gone by then, and the page is already cut, so the turns could miss a holder that the reader may see.
- **Holders in the order of the word lane.** It needs a second order with its own ties and gives no order when that lane fails. The present order already holds the word votes.
- **An extra lane or a larger weight for holders.** It needs a tuned number, and the number that puts one holder first also puts many holders first.
- **Votes only above the chance level** (the earlier attempt). It breaks B, as the context says.
- **Most of the words, or all words except function words.** A sign that says "pond" would lead the photo of "a duck on a pond". Dropping function words needs a word list for each language and makes that error more likely.
- **Stems in place of whole words.** Different words share a stem, so an unrelated picture would lead.

## Failures

- A lexical catalogue that is not ready refuses the search before ranking. The rule does not change that.
- When the BM25 lane fails, the keyword lane still names the candidates that hold the words as typed. An accent that stands only on the picture is then missed, and that picture keeps its present place. A hybrid search does not report this failure today. Reporting it would also change the reply of a search of everything, so it needs its own change.
- A page that changed after it was indexed is dropped as today. The turns are taken again over what is left.

## Cost

Three things are read beside the present search:

- **The check:** the stored rows of at most 256 pages, in one batch. They are read whenever a word lane finds something, also when no picture turns out to hold the words.
- **The openings:** at most 32 of these pages, from their files.
- **The walk:** the present order down to the last holder that the page needs, or to the last holder when there are fewer. It reads the row of every picture on the way, not only of the holders. Without a holder there is no walk beyond the present one.

The walk does not grow with the library. With the shipped weights, only pictures at the first `5 × (60 + w) − 60` places of the picture lane can stand before a picture at place `w` of one word lane, before the ranking factors. That is 245 for the best match and 1,520 for the last page that is checked. An earlier draft walked until the last partial match, which a common word can place at the end of the library.

## The native engine

The search files of the native engine that this section names are not merged yet. The rule goes into `search/mod.rs` of `native/read-engine`, in `Run::select`, between the adjusted order and the walk that builds the hits, and only when `only_visual` is set. `search/rank.rs` (`weights`, with its `only_visual` argument) and `search/images.rs` (`lane`, where `alone` sets alpha to 0 so that every picture counts) stay as they are, because the rule takes their order as input. `Passages::extracted` in `search/passage.rs` gives the own text, from which the port still takes the times and labels of a transcript. The engine must prove the order inside each kind, not only the first places of the mixed list. Three searches keep going to Python as they do now: a result joined through a frame or a part, a page that holds readings, and a similarity too close to the chance floor. A page that holds the words only outside its extracted text must be opened there too, so that a page with readings is seen.

The picture lane there must break equal scores by path as well, and the pool of a rerank must follow the section above. The port belongs to the step that switches the setting on.

The cases in `tests/fixtures/picture_words/cases.json` hold pictures, similarities, a query, the scores of a stub reranker where one runs, and the expected order, with no term of either engine. The parity tests under `native/` can read the same file. The port takes the released order too: the engine needs the release decision of each page that it checks and each result that it places.

## A separate case, not built here

A question about photos should return the photos, each with its path, on the first call. That is not ranking: the search that ranks is never asked. It belongs to the first call of a turn, `recall_context`, whose reply would carry a small block of pictures with a path each, filled by the same picture search. The agent has to say that pictures are wanted, by a parameter, because this capability forbids a guess from the words of the query. It needs its own change under `picture-findability`.

## Risks / Trade-offs

- [A query that describes a sign, such as "quillwort sign", has a word that is not on the sign] → no holder, so the order stays as today.
- [A photo that led a search now stands second when an unrelated picture holds the word] → accepted: similarity cannot see the word, and the photo keeps the next place.
- [A video holds a word that is only said in it] → accepted: the transcript is the only text that a video has.
- [More than 256 pages match better in the word lanes, or more than 32 captioned pictures hold the words and a reading holds them further down] → that picture keeps its present place.
- [32 captioned pictures without readings use every opening before a picture whose reading holds the words] → the same.
- [Capitals on signs often drop their accents: the query "école" does not find "ECOLE", nor "έξοδος" "ΕΞΟΔΟΣ"] → that picture keeps its present place. The query without accents finds a Latin sign with or without them.
- [In a script without spaces a word can stand inside a longer one: "京都" stands in "東京都庁"] → such a picture leads without being about the word. This is a match of characters, weaker than a whole word. The turns keep the next place for a photo.
- [Two short lines of a menu or a list join into one run] → a query that spans both would find it; the turns limit the harm in the same way.
