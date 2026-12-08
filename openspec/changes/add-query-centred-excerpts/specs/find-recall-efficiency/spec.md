## ADDED Requirements

### Requirement: A hit's excerpt shows the part of its text that best matches the query

A page hit's excerpt SHALL be the window of its text, about 220 characters, that holds the greatest weight of
distinct query words. Each word SHALL weigh one over its number of places in that text. Among equal windows the
most compact SHALL win, then the earliest. A semantic hit SHALL choose its window inside its matched chunk. A text
that holds no query word SHALL keep its previous excerpt.

#### Scenario: The answering section wins over the first mention

- **WHEN** a page mentions the query's subject often in one section and holds a rarer query word beside it in
  a later section
- **THEN** the hit's excerpt shows the later section's line, in full and in compact detail

#### Scenario: A semantic excerpt shows its matching line

- **WHEN** a semantic hit's matched chunk holds the query's words only after its first 220 characters
- **THEN** the excerpt shows the line that holds them, not the chunk's opening

#### Scenario: A text without a query word keeps its old excerpt

- **WHEN** the hit's text holds no query word
- **THEN** its excerpt is the one the hit had before this requirement

### Requirement: Choosing an excerpt is bounded and changes no release

A query word or its stem SHALL count where it starts a word, and a non-ASCII word wherever it occurs. Choosing an
excerpt SHALL be bounded per hit by a fixed number of query words, places and scans over text already in memory,
and SHALL add no query. A check whether a page matches SHALL build no excerpt. The excerpt SHALL be chosen before
the release projection, which SHALL apply to it as before.

#### Scenario: A hit under a release strip still carries no excerpt

- **WHEN** a release strips a source from a hit
- **THEN** the hit carries no `excerpt`, in compact and in full mode
