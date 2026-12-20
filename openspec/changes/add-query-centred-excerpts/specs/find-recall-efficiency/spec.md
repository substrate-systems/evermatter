## ADDED Requirements

### Requirement: A hit's excerpt shows the part of its text that best matches the query

Search SHALL choose a window of about 220 characters from page prose or the matching semantic chunk.
It SHALL prefer the greatest sum of distinct query word weights, each the reciprocal of its accepted match count.
Ties SHALL favour a shorter span, then more matches, then an earlier start.
A fitting quoted phrase SHALL take priority. Search SHALL retain the existing fallback for unsuitable chunks or text without matches.

#### Scenario: A quoted phrase qualifies a hit

- **WHEN** the page first uses the words in reverse order and later contains the quoted phrase
- **THEN** the excerpt shows the quoted occurrence

#### Scenario: The matching chunk cannot supply the passage

- **WHEN** a matching chunk has too little prose and the keyword excerpt exists
- **THEN** the hit keeps the keyword excerpt
- **AND** if the page includes an origin carrier, search uses the page's cleaned text instead of the stored chunk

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

A query word or stem SHALL count at an ASCII word start, a stem only where the whole word stems back to it or
equals the surface word, and a non-ASCII word anywhere. Selection SHALL be bounded per hit by fixed query-word,
accepted-place and stem-rejection caps over text already in memory, and SHALL add no query. A check for a literal match SHALL
build no excerpt. Selection SHALL precede the unchanged release projection.

#### Scenario: The text is too large for a window scan

- **WHEN** the selected text exceeds 262144 characters
- **THEN** search keeps its previous excerpt without scanning for a better window

#### Scenario: A hit under a release strip still carries no excerpt

- **WHEN** a release strips a source from a hit
- **THEN** the hit carries no `excerpt`, in compact and in full mode
