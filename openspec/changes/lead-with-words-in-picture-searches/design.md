## Context

Search ranks pages by fusing word, text-vector and picture-vector lanes. A search restricted to pictures lists every picture and gives the picture lane weight 5, because a photo without text has no other evidence. Rank fusion sees only places, so the best of many unrelated pictures gets as many votes as a true match.

An earlier attempt let only pictures above the chance level vote. It moved the fault: a photo that the query describes, but that stays under that level, fell behind every picture with some text vote.

## Goals / Non-Goals

- A. A picture whose own text holds the query's words leads.
- B. When no picture holds them, no photo ranks lower than today.
- When some picture does hold them, a photo keeps a guaranteed place near its present one.
- Two engines give one order for the same search.
- Non-goal: a new score, weight or threshold.
- Non-goal: a guess, from the words of a query, that a picture is wanted.

## The rule

The input is the final order of a search restricted to pictures: fused, multiplied by the ranking factors and, when a rerank ran, reranked.

1. A picture is a **holder** when its own text holds every word of the query. Every other picture is an **other**.
2. Holders and others each keep the order of the input.
3. The output takes one holder, then one other, then the next holder, and so on.
4. When one kind runs out, the rest of the other kind follows.

Two facts follow. Without a holder the output is the input, so B holds exactly. A photo at place `r` of the input is never below place `2r` of the output, whatever number of pictures hold a common word.

A search is restricted to pictures when its filters require the file kind image or video, or name recognised people. That is the present condition for the raised weight. A vector-only search has no word lanes and keeps its order.

### Own text

A word lane matches the whole page: title, tags and body are one index row per page. It cannot tell a word on the picture from a word about it, so it only names candidates. The rule then reads the extracted-text section of each candidate's stored text.

| Counts | Does not count |
|---|---|
| Extracted text, as corrected | Title, file name, folder, tags |
| Current readings by a client or a person | Caption, album, date and camera terms |
| A video's transcript | Notes after the extracted text |
| The text of a video's frame or further part, for that video | Words that the reader was not sure of |
| | Marks that stand for missing text, such as "(no text detected)" |

The caption stays out because a model or a person wrote it about the picture. It still votes in the word lanes. A mark for missing text must stay out, or the query "text" would make every photo without text a holder.

Each page behind a result is checked by itself. Words from two frames of one video do not add up.

The stored text puts a current reading above the extracted-text heading, where a caption also stands. When a page holds the words only outside its extracted text, the rule opens the page to look for readings. It opens at most 32 pages in one search, in the input's order and, behind one result, in path order. Past that number the extracted text alone decides.

### Whole word

Text and query are split as the word lane splits them, before stemming: normalised, case folded, letters and digits only. Every word of the query must stand in the text, anywhere and in any order. "cat" does not match "category", and "painting" does not match "paint".

A Latin word of the text also matches without its accents, as in the word lane. An accent in the query must stand in the text. A script without spaces has no word marks, so the query's whole run must stand unbroken in a run of the text. A query without letters or digits has no holder.

### Tie-breaks

The rule adds none: it compares no scores, and on each turn the holder goes before the other. The input's order must be the same in both engines, so its tie-breaks are part of the contract:

| Step | Order |
|---|---|
| Picture lane | Similarity descending, then the order in which the pictures entered the index |
| BM25 lane | Score, best first, then path ascending |
| Keyword lane | Update date descending, then path descending |
| Fusion | Score descending, then path ascending |
| Ranking factors | Adjusted score descending, then path ascending |
| Rerank | Adjusted reranker score descending, then the place before the rerank |

## Alternatives

- **All holders first, then the present order.** It is the simplest rule and meets A and B. It loses on a common word: with eight flyers that say "dog", the photo of a dog starts at place 9, and in a larger library it leaves the first page. Turns bound that loss at double the place. The cost is that every second place among the holders goes to a photo.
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

The rule reads stored rows that ranking reads in batches already. It walks the present order until it has enough holders or until no candidate of the word lanes is left. The worst case is a query that many pictures match in part and none holds whole: it reads the stored row of each of them once. An explained search reads the same rows today. Only the 32 openings read files.

## The native engine

The rule goes into `search/mod.rs` of `native/read-engine`, in `Run::select`, between the adjusted order and the walk that builds the hits, and only when `only_visual` is set. `search/rank.rs` (`weights`, with its `only_visual` argument) and `search/images.rs` (`lane`, where `alone` sets alpha to 0 so that every picture counts) stay as they are, because the rule takes their order as input. `Passages::extracted` in `search/passage.rs` gives the own text. The engine must prove the order inside each kind, not only the first places of the mixed list. Three searches keep going to Python as they do now: a result joined through a frame or a part, a page that holds readings, and a similarity too close to the chance floor. A page that holds the words only outside its extracted text must be opened there too, so that a page with readings is seen.

The cases in `tests/fixtures/picture_words/cases.json` hold pictures, similarities, a query and the expected order, with no term of either engine. The parity tests under `native/` can read the same file.

## A separate case, not built here

A question about photos should return the photos, each with its path, on the first call. That is not ranking: the search that ranks is never asked. It belongs to the first call of a turn, `recall_context`, whose reply would carry a small block of pictures with a path each, filled by the same picture search. The agent has to say that pictures are wanted, by a parameter, because this capability forbids a guess from the words of the query. It needs its own change under `picture-findability`.

## Risks / Trade-offs

- [A query that describes a sign, such as "quillwort sign", has a word that is not on the sign] → no holder, so the order stays as today.
- [A photo that led a search now stands second when an unrelated picture holds the word] → accepted: the word is exact evidence, and the photo keeps the next place.
- [A video holds a word that is only said in it] → accepted: the transcript is the only text that a video has.
- [More than 32 captioned pictures hold the words and a reading holds them further down] → that picture keeps its present place.
