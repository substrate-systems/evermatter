## Context

Keyword mode has two uses. A caller looks up an exact name, identifier or phrase. An agent passes a whole question in this mode. The first needs "nothing" as an honest answer. The second gets nothing today, because no page holds a question word for word.

## Goals / Non-Goals

**Goals:** a question in ordinary words finds its page; an old page leads to its current replacement; exact lookups do not change.

**Non-Goals:** a change to hybrid ranking or its gate; unit and passage search in keyword mode, which stay literal; a score floor for the BM25 answer.

## Decisions

1. **BM25 answers only after an empty literal match.** A threshold such as "fewer than three matches" would mix fuzzy pages into a correct short answer. With the empty condition, a literal answer keeps its order and pays for no second search.
2. **The form of the query marks an exact lookup.** A quoted phrase, a wikilink or a single spaced word is exact. The query's syntax and the existing tokeniser decide this, so no new word list appears. In a script written without spaces a whole question is one token, so the tokeniser's script runs keep it a question. An unquoted name of several words can return partial matches; quoting it makes it exact, and the skill says so.
3. **The empty condition is judged on what the caller may see.** A withheld literal match must neither hold back the answer nor show that it exists. A restricted caller's answer therefore does not enter the shared result cache.
4. **The successor goes before the old page and before the cut.** With a limit of one, the caller gets the current page. Outside exact lookups, an added successor can therefore displace a literal match at the limit. An exact lookup adds no successor that lacks the query, because the caller asked for pages that hold it. The chain follows the first link of each page, as `evolution` does, so a page split in two leads to only one of them. It stops at a page that the caller may not see.
5. **A hit that is not literal says so.** `match` is on the hit itself, because the default result carries no ranking evidence and a restricted caller never gets it. A literal hit carries nothing new. An explanation also names the lane `bm25`.
6. **One function splits a query into needles.** The literal match, its excerpt, the index and the governed projection all use it, so a phrase means the same in each. A phrase opens only where a word starts. A quotation mark inside a word, such as an inch mark or a `key="value"` pair, stays a character, and a query of one such word keeps its match.
7. **Release is decided for ranked pages only.** For a restricted caller, the search ranks to the normal depth and drops the withheld pages. It doubles the depth while the caller sees too few pages and the ranking was full. Deciding the whole scope first would cost a decision for every page.
8. **A cut recall with no lead points at search, not at another recall.** The causes that fire the limits decide this, on the final reply, because a late block can still be cut or refused. A second recall can run out of time at the same place, and `search_memory` is a shorter call. The agent picks the names, because the server does not read which words are names. A cut recall that found a lead keeps `task_refresh`.

## Risks / Trade-offs

- A question that no page answers now returns weak matches instead of nothing. Hybrid search does not: it drops a page that only BM25 found when the page holds less than a majority of the query's words. Keyword mode keeps such a page, because it has no other lane to find the answer and the hit is marked as partial.
- In file mode, BM25's word statistics count pages that a policy withholds, as they already do in hybrid search. Store mode counts as if those pages were absent. Such a page is never returned or named, but it can change the order of two visible pages with close scores. Pages that the caller has no right to read at all stay out of the statistics. A caller who reads the visible pages can infer from a changed order that some withheld page holds a query word. This is accepted debt, not a guarantee: closing it needs statistics over the released pages, built once per policy and corpus version, for hybrid search as well.
- A phrase that a page breaks over two lines does not match, because the stored text keeps its line breaks.
- Every search that finds nothing literally pays for one BM25 query. The BM25 index already exists and the query is bounded.
- A reader of the index outside this package must split the query into the same needles and add the same two steps, or its keyword answers differ.
