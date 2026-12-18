## ADDED Requirements

### Requirement: Keyword search answers a plain question when nothing matches literally

When a keyword search's literal match holds no page that the caller may see, the search SHALL rank the pages that the caller may see by BM25 on the query's content words. A withheld page SHALL neither hold back this answer nor appear in it. Ranking evidence, when requested, SHALL name the BM25 lane. The keyword fallback of hybrid search SHALL stay literal, because hybrid search has already ranked the query by BM25.

#### Scenario: A question in ordinary words finds its page

- **WHEN** no page holds every word of an unquoted question and one page holds its content words
- **THEN** keyword search returns that page first, with the BM25 lane named when the caller asks for ranking evidence

#### Scenario: A withheld match does not hold back the answer

- **WHEN** the only page that holds a question literally is withheld from the caller, and a page that the caller may see holds its content words
- **THEN** the caller gets the second page

### Requirement: Exact lookups and literal answers stay as they are

A quoted phrase, a wikilink and a query of one word SHALL stay exact lookups in keyword search and SHALL return nothing when nothing matches. A query with a visible literal match SHALL keep that match's pages and their order, except for an added successor.

#### Scenario: An exact lookup with no match returns nothing

- **WHEN** a caller searches for an identifier or a quoted phrase that no page holds
- **THEN** keyword search returns no page

### Requirement: Keyword search leads from a superseded page to its current successor

When a keyword search prefers current pages and would return a superseded page, it SHALL place that page's current successor directly before it, ahead of the limit cut, whether or not the successor matches the query. The successor SHALL meet the request's scope and filters. A search that does not prefer current pages SHALL add no successor.

#### Scenario: The current page wins a result of one

- **WHEN** only a superseded page matches, its current successor does not, and the caller asks for one result
- **THEN** the result is the successor

### Requirement: An added successor never reaches past what the caller may see

Keyword search SHALL add no successor when the caller may not see a page on the way to it. A search over a projection that a restricted caller reads SHALL add no successor that its own lanes did not select.

#### Scenario: A withheld successor is not added

- **WHEN** a superseded page matches and its successor is withheld from the caller
- **THEN** the caller gets the superseded page alone

## MODIFIED Requirements

### Requirement: Keyword Substring Contract Preserved At Scale

The keyword lane's literal match SHALL be a strict case-insensitive substring match: every whitespace token present, in title or body, mid-word matches included. For any query and corpus state, the literal match set of the indexed backend MUST equal that of the reference in-process scan. Needles below the trigram indexable length MUST still honor the contract via a fallback lookup over the stored raw text.

#### Scenario: Indexed keyword lane matches the reference scan

- **WHEN** the same keyword-mode query runs once under the indexed backend and
  once under the in-process scan, over the same corpus
- **THEN** the literal match sets are identical, including mid-word substring matches

#### Scenario: Short needles still honor the contract

- **WHEN** a keyword query contains a token shorter than the trigram indexable
  length
- **THEN** the literal match set still equals the reference scan's
