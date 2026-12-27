## ADDED Requirements

### Requirement: Contradictions And Supersession Between Packed Notes

The system SHALL surface, within the pack's `contradictions`, two measured relations
among the notes in the set: recorded `superseded` edges read from `status` /
`superseded_by` frontmatter, and `tension` pairs among the packed notes. Tension pairs
SHALL come from two distinct sources, each labelled with an explicit `provenance`
field: `asserted` pairs, read from authored `contradicts` graph edges between two
packed notes, and `proximity` pairs, whose pairwise cosine sits in the existing
contradiction band `[CONTRADICTION_FLOOR, DUP_THRESHOLD)`. A pair that is both
authored and in band SHALL be surfaced once, as `asserted`.

Asserted pairs SHALL be ordered before proximity pairs and SHALL NOT depend on the
embedding sidecar. A proximity pair SHALL be labelled as proximity, not polarity,
deferring the judgment to the reader, and SHALL be computed only among the packed
notes. When the embedding sidecar is unavailable (embeddings disabled or
unimportable), `embeddings_available` SHALL be `false` and no proximity pair SHALL be
surfaced, while asserted pairs and `superseded` edges (which need no embeddings) SHALL
still be surfaced. When embeddings are enabled and the band is not empty, every runtime
SHALL read the vectors of the packed notes that it compares from the embedding sidecar by
key, in one read transaction and in blocks of bounded size. Pack assembly itself SHALL NOT
request the corpus matrix, start its load or wait for one. The score of a surfaced
proximity pair SHALL take every stored chunk of both notes into account. A comparison that
the request deadline ends SHALL surface no proximity pair, and `truncation` SHALL then name
the deadline. When a comparison completes, a packed note whose stored rows are not its
current chunks SHALL contribute no proximity pair, and `truncation` SHALL say how many
such notes there are when at least one other packed note has current rows.

Pack assembly SHALL NOT consult review state: an authored or stanced pair is
reasoning context here, not a work item, and labelling it MUST NOT suppress it.

#### Scenario: A recorded supersession edge is surfaced

- **WHEN** a packed note's `superseded_by` points at another note in the set
- **THEN** `contradictions.superseded` carries that `{from, to}` edge, read from
  frontmatter without embeddings

#### Scenario: Embeddings-off still yields a useful pack

- **WHEN** `find(pack=true)` runs with embeddings disabled
- **THEN** `embeddings_available` is `false`, no proximity tension pair is surfaced,
  and `claims`, `neighborhood`, and `contradictions.superseded` are still populated

#### Scenario: An authored contradicts pair is surfaced without embeddings

- **WHEN** two packed notes carry an authored `contradicts` edge and embeddings are
  disabled
- **THEN** `contradictions.tension` carries that pair with `provenance: "asserted"`
- **AND** `embeddings_available` remains `false`

#### Scenario: Proximity pairs are labelled and ordered after asserted pairs

- **WHEN** a pack contains both an authored `contradicts` pair and an in-band
  proximity pair
- **THEN** the asserted pair appears first with `provenance: "asserted"` and the
  proximity pair follows with `provenance: "proximity"`

#### Scenario: A pack does not depend on the corpus matrix

- **WHEN** any runtime assembles a pack while no corpus matrix is resident
- **THEN** the pack surfaces the same proximity pairs as with a resident matrix
- **AND** the assembly loads no corpus matrix and starts no load of one

#### Scenario: The deadline ends a comparison

- **WHEN** the request deadline passes while the packed notes are compared
- **THEN** the pack surfaces its asserted pairs and no proximity pair
- **AND** `truncation` says that assembly stopped at the deadline

#### Scenario: A packed note without current rows is counted

- **WHEN** one packed note has no stored vectors and two others have current ones
- **THEN** the pack surfaces the proximity pair of the two others when it is in band
- **AND** `truncation` says that one packed note had no current embedding rows

## REMOVED Requirements

### Requirement: Contradictions And Supersession Among The Packed Set

**Reason**: Its scenario "A pack names a still-loading embedding matrix" no longer applies, because a pack does not use the corpus matrix.

**Migration**: "Contradictions And Supersession Between Packed Notes" states the rest of this requirement, and what a pack does when the deadline ends its comparison.
