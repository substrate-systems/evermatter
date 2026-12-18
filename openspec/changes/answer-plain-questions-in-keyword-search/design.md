## Context

Callers use keyword mode in two ways: to look up an exact name or identifier, and to ask a whole question without the embedding lanes. The first needs "nothing" as an honest answer. The second gets nothing today, because no page holds a question word for word.

## Goals / Non-Goals

**Goals:** a question in ordinary words finds its page; an old page leads to its current replacement; exact lookups do not change.

**Non-Goals:** a change to hybrid ranking or its gate; unit and passage search in keyword mode, which stay literal; a score floor for the BM25 answer.

## Decisions

1. **BM25 answers only after an empty literal match.** A threshold such as "fewer than three matches" would mix fuzzy pages into a correct short answer. With the empty condition, a literal answer keeps its order and pays for no second search.
2. **The form of the query marks an exact lookup.** A quote, a wikilink or a single word is exact. The existing intent classifier and content-word reader decide this, so no new word list appears. An unquoted name of several words can return partial matches; quoting it makes it exact, and the skill says so.
3. **The empty condition is judged on what the caller may see.** A withheld literal match must neither hold back the answer nor show that it exists. A restricted caller's answer therefore does not enter the shared result cache.
4. **The successor goes before the old page and before the cut.** With a limit of one, the caller gets the current page. The chain follows the first link of each page, as `evolution` does, and stops at a page that the caller may not see.
5. **Explain names the lane.** A BM25 answer reports lane `bm25`, so a caller that asks can tell it from a literal match.

## Risks / Trade-offs

- A question that no page answers now returns weak matches instead of nothing. Hybrid search, the default, already behaves this way.
- Every search that finds nothing literally pays for one BM25 query. The BM25 index already exists and the query is bounded.
- A reader of the index outside this package must add the same two steps, or its keyword answers differ.
