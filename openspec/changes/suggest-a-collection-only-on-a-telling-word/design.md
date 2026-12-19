## Context

`collection_claims.route` picks one collection for a page. Declared `claims.match` predicates win first. Otherwise collections compete by coverage: how many of the page's words each one claims. The winner needs two matched words and a subject signal.

Today's signal is weak for three reasons. `record_governance.effective_claims` adds every enum or short string value that occurs twice to the claims, in one flat set. `_distinctive_matched_terms` accepts a word that at most half of the collections claim. `_strong` accepts one key value of several, or any text in the form of a date, a link or a number.

Four callers use `route`: a save (`semantic_writes`), the audit (`audit`), the served review list (`due_state`) and recall (`working_set*`). Recall builds its targets from declared claims alone.

## Goals / Non-Goals

**Goals**
- A page that shares only common words or row values with a collection gets no suggestion.
- A right suggestion survives when the owner titled or declared the collection with a telling word.
- The rule needs no new index, no new stored data and no model call.

**Non-Goals**
- Judging meaning. A rule over words stays an advisory hint.
- Changing declared `match` routing, its dispositions or recall's routing.
- A new suggestion that links an entity page to the rows that name it.

## Decisions

### 1. Row words add coverage, never the signal

A target carries its own words (title and declared claims) apart from the words of its row values. Only an own word can give the signal. The owner chose those words to say what the collection is about. A row value says only what one row holds.

Rejected: drop row words altogether. They rank two collections that share an own word, and without them more pages went to a wrong collection in the comparison.

### 2. A telling word is rare among pages

An own word is telling when at most the larger of 20 pages and 5% of the vault's pages hold it. An owner may declare words such as `evidence` that much of the vault holds, so "own" alone is not enough.

- The share and the number are provisional constants, named as such in the code like the coverage floor. The comparison tried shares from 0.5% to 20%. A lower share than 5% lost right suggestions, and a higher one kept more wrong ones.
- The number of pages serves a small vault, where 5% is one or two pages and every useful word would fail.
- The check set of known right pages is small and comes from one vault. The constants can move without a contract change, because the specification names no figure.

Rejected: count how many collections claim a word, as today. That population is small, and it says nothing about how common the word is in pages. Rejected: a fixed list of common words. The vault's own use decides, in any language.

### 3. The counts come from the search index

The search index keeps, for each word, the number of pages that hold it. The router asks it for the own words that matched, which are few. The lookup turns an own word into index words with the index's own tokenizer, and a word of several index words takes the smallest count.

- Without a ready index, no word is telling and the hint is absent. A wrong hint costs more than a missing one, and the review list picks the page up later.
- The counts cover every page, also those that the caller may not read. Only the presence of a hint depends on them, and no count or word of an unreadable page is returned.

Rejected: count words over page titles and tags. The comparison showed almost no gain, and it needs a new index.

### 4. Strong means one whole key

A target carries its rows' natural keys as tuples. A page gives the key signal when its terms hold every value of one tuple. For a key of one field, that one value is enough. The form check goes: any dated note passed it.

A key match also gives the signal, so a post that names its platform and its account still reaches the accounts collection.

### 5. One rule for every caller

Saving, the audit and the served list pass the same counts into `route`. The served list already routes each open entry again, so wrong entries leave it without a migration. Recall passes no counts and keeps today's rule, since its targets hold only own words.

## Cost

A save looks up the matched own words of the collections that reach the coverage floor. The audit and the served list read the counts once per run and reuse them for every page. Key tuples add one set per target, built where the flat set of key values is built today.

## Risks / Trade-offs

- **A right suggestion is lost** when a collection's title and claims hold only common words. The owner can declare a telling word or a `match`. The agent can still file the row on its own.
- **A hint changes as the vault grows**, because a word can pass the limit. The hint is advice for one save, and the list is computed when served.
- **The signal is still words.** Two collections about near subjects can still be confused. Declared `match` is the exact route.

## Proof plan

One check proves the change: a table of invented pages through `route` with real manifests, rows and index counts. It covers the cases of the specification, right and wrong. The private comparison over real pages runs again on the finished code, before and after, with the same script.

## Open Questions

None.
