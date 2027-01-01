## MODIFIED Requirements

### Requirement: Find corroborates a BM25-only candidate by word majority

When no semantic, graph or keyword lane corroborates a candidate of hybrid search, the candidate SHALL be retained only when a strict majority of the query's whitespace words, at least one of them a content word, is present in the page. A word is present when every one of its required stems occurs. Whether the semantic lanes produce other candidates or miss this one SHALL not change the gate. When the vector lane produces no candidate, a page whose whole title, with at least one content word, stands in the query word after word SHALL be retained as well. The BM25 answer of keyword search SHALL be exempt.

#### Scenario: A natural question keeps its page while lanes are live

- **WHEN** the semantic lanes produce candidates for a natural-language
  question and a page ranked only by BM25 holds a strict majority of the
  query's words, including at least one content word, but lacks some of
  the question's phrasing words
- **THEN** the page is retained

#### Scenario: Half the words still vetoes under live lanes

- **WHEN** the semantic lanes produce candidates and a BM25-only page
  holds exactly half of the query's words
- **THEN** the page is vetoed

#### Scenario: A query that holds a page's whole title keeps the page

- **WHEN** the vector lane produces no candidate, a query holds the whole title
  of a page that only BM25 ranks, and most of the query's words are not in the
  page
- **THEN** the page is retained

#### Scenario: A function-word majority still vetoes under live lanes

- **WHEN** the semantic lanes produce candidates and a BM25-only page
  holds a majority of the query's words only among function words
- **THEN** the page is vetoed

#### Scenario: Keyword search keeps a page below the majority

- **WHEN** a keyword search finds no literal match and BM25 ranks a page that
  holds less than a majority of the query's words
- **THEN** the page is retained
