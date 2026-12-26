## ADDED Requirements

### Requirement: Keyword search answers a plain question when nothing matches literally

When a keyword search's literal match holds no page that the caller may see, the search SHALL rank the pages that the caller may see by BM25 on the query's content words. A withheld page SHALL neither hold back this answer nor appear in it; in file mode only, word statistics may count it and so reorder visible pages. Ranking evidence, when requested, SHALL name the BM25 lane. The keyword fallback of hybrid search SHALL stay literal, because hybrid search has already ranked the query by BM25.

#### Scenario: A question in ordinary words finds its page

- **WHEN** no page holds every word of an unquoted question and one page holds its content words
- **THEN** keyword search returns that page first, with the BM25 lane named when the caller asks for ranking evidence

#### Scenario: A withheld match does not hold back the answer

- **WHEN** the only page that holds a question literally is withheld from the caller, and a page that the caller may see holds its content words
- **THEN** the caller gets the second page

### Requirement: Exact lookups and literal answers stay as they are

A query with a quoted phrase, a query with a wikilink and a query of one spaced word SHALL be exact lookups in keyword search. An exact lookup SHALL return only pages that hold it. Text in a script written without spaces SHALL not count as one word. A query with a visible literal match SHALL keep that match's pages and their order, except for an added successor.

#### Scenario: An exact lookup with no match returns nothing

- **WHEN** a caller searches for an identifier or a quoted phrase that no page holds
- **THEN** keyword search returns no page

#### Scenario: A question in a script without spaces still gets an answer

- **WHEN** a question is written without spaces and no page holds it as a whole
- **THEN** keyword search ranks pages by BM25, as it does for a question of several words

### Requirement: A keyword hit says when it does not hold the query

A keyword hit that does not hold the query literally SHALL carry `match`, in compact and in full detail. Its `kind` SHALL be `partial` for a page that BM25 ranked, and `successor` for an added successor, whose `of` SHALL name the superseded page that matched. A literal hit SHALL carry no `match`. The field SHALL never name a page that is withheld from the caller.

#### Scenario: A partial match is marked

- **WHEN** keyword search answers a question with a page that holds only some of its words
- **THEN** the hit carries `match` with the kind `partial`

#### Scenario: A literal match is not marked

- **WHEN** a page holds every needle of the query
- **THEN** its hit carries no `match`

### Requirement: Keyword search leads from a superseded page to its current successor

When a keyword search prefers current pages and would return a superseded page, it SHALL place that page's current successor directly before it, ahead of the limit cut. For an exact lookup, the successor SHALL hold the query itself; for any other query it need not. The successor SHALL meet the request's scope and filters. A search that does not prefer current pages SHALL add no successor.

#### Scenario: The current page wins a result of one

- **WHEN** only a superseded page holds an unquoted query of several words and the caller asks for one result
- **THEN** the result is the successor, and the literal match falls outside the limit

#### Scenario: An exact lookup keeps the page that holds it

- **WHEN** a superseded page holds a quoted phrase, its successor does not, and the caller asks for one result
- **THEN** the result is the superseded page

#### Scenario: A page that was split leads to one page

- **WHEN** a superseded page names two successors
- **THEN** keyword search follows the first one only

### Requirement: A successor link names its page as the vault resolves it

Keyword search SHALL read a successor link with the vault's own link resolver, over the pages the caller may see. It SHALL follow a path from the vault's root or the managed folder, and a page's unique name. It SHALL follow no path that leaves the vault.

#### Scenario: The managed folder is opened as its own vault

- **WHEN** a superseded page names its successor by a path from the managed folder
- **THEN** keyword search leads to that successor, as it does for a path from the vault's root

#### Scenario: A link repair shortens the link to the page's name

- **WHEN** a superseded page names its successor by its unique name alone
- **THEN** keyword search leads to that successor for the owner and for a restricted caller who may see it

### Requirement: An added successor never reaches past what the caller may see

Keyword search SHALL add no successor when the caller may not see a page on the way to it. A search over a projection that a restricted caller reads SHALL add no successor that its own lanes did not select.

#### Scenario: A withheld successor is not added

- **WHEN** a superseded page matches and its successor is withheld from the caller
- **THEN** the caller gets the superseded page alone

## MODIFIED Requirements

### Requirement: Keyword Substring Contract Preserved At Scale

The keyword lane's literal match SHALL be a strict case-insensitive substring match: every needle present, in title or body, mid-word matches included. A needle is a double-quoted phrase without its quotes, or a whitespace token outside one; a quote inside a word or without a partner is an ordinary character. For any query and corpus state, the indexed backend's literal match set MUST equal the in-process scan's. Needles below the trigram length MUST use the stored raw text.

#### Scenario: A quoted phrase finds the page that holds it

- **WHEN** a caller searches for a phrase in double quotes
- **THEN** the pages that hold those words together, in that order, are returned
- **AND** a page that holds the same words apart is not

#### Scenario: Indexed keyword lane matches the reference scan

- **WHEN** the same keyword-mode query runs once under the indexed backend and
  once under the in-process scan, over the same corpus
- **THEN** the literal match sets are identical, including mid-word substring matches

#### Scenario: Short needles still honor the contract

- **WHEN** a keyword query contains a token shorter than the trigram indexable
  length
- **THEN** the literal match set still equals the reference scan's
