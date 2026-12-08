## MODIFIED Requirements

### Requirement: Compact and Full Find Result Surfaces

The system SHALL support `find` detail modes `full` and `compact`; `full` is the default and keeps the full hit
shape. `compact` SHALL preserve ranked hits and routing fields while omitting detailed ranking signals. A compact
page hit SHALL carry `excerpt` when it has one, cut within 240 characters at a word boundary with an ellipsis when
cut, after the same release projection as full mode. A hit under a release strip SHALL carry no `excerpt`.
#### Scenario: Compact mode omits token-heavy fields

- **WHEN** `find` is called with compact detail mode
- **THEN** each returned hit includes its path and title
- **AND** each returned hit that has an excerpt includes `excerpt`, within the compact limit
- **AND** each returned hit omits detailed `signals`

#### Scenario: A long compact excerpt is cut at a word boundary

- **WHEN** a page hit has an excerpt longer than the compact limit
- **THEN** the compact excerpt ends at a word boundary within 240 characters and carries a trailing ellipsis marker
- **AND** the full-mode excerpt of the same hit is unchanged

#### Scenario: A hit without an excerpt has no compact excerpt field

- **WHEN** a page hit has an empty excerpt
- **THEN** its compact form has no `excerpt` field

#### Scenario: A withheld excerpt stays withheld in compact mode

- **WHEN** the release plane withholds a page in full mode
- **THEN** the compact hit for the same page is withheld
- **AND** no text appears in a compact excerpt that the whitespace-collapsed full-mode excerpt does not carry

#### Scenario: A hit under a release strip carries no excerpt

- **WHEN** a release strips a source from a hit, whether the excerpt was cut by length or is the whole text of its page
- **THEN** the hit carries no `excerpt`, in compact and in full mode
- **AND** the hit keeps its path, title and ref

#### Scenario: Full mode remains the default

- **WHEN** `find` is called without a detail mode
- **THEN** each returned hit has the existing full shape, including `excerpt` and any existing
  optional fields that would have been present before this change
- **AND** the ranking and default return type are unchanged

#### Scenario: Compact mode preserves ranking and routing metadata

- **WHEN** the same `find` request is made once with full detail and once with compact detail
- **THEN** the ordered paths are identical
- **AND** compact hits still include the metadata needed to choose a follow-up `get` call

## ADDED Requirements

### Requirement: A hit's excerpt shows the part of its text that best matches the query

A page hit's excerpt SHALL be the window of its text, about 220 characters, with the greatest summed weight of
distinct query words; each word weighs one over its places in that text. Ties SHALL rank by the smallest span
covering those words from the anchor, then more places, then the earliest anchor. A semantic hit SHALL choose inside
its matched chunk. A text holding no query word SHALL keep its previous excerpt.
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
accepted-place and stem-rejection caps over text already in memory, and SHALL add no query. A match check SHALL
build no excerpt. Selection SHALL precede the unchanged release projection.
#### Scenario: A hit under a release strip still carries no excerpt

- **WHEN** a release strips a source from a hit
- **THEN** the hit carries no `excerpt`, in compact and in full mode
