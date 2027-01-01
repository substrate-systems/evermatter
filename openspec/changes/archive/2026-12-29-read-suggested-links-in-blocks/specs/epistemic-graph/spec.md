## MODIFIED Requirements

### Requirement: Relation review queue assembly is graph-native and bounded

The batched relation-review queue SHALL assemble activation eligibility, coverage, deterministic structural candidates, authored-edge suppression, placeholder suppression, stable source ordering, and bounded source groups from one validated graph snapshot. The graph SHALL persist every versioned input needed to reproduce the exact public evidence object, ref, signal version, and fingerprint for each graph-representable deterministic generator, including raw authored body-wikilink target spelling and an internal occurrence order/location needed to select the same occurrence. Internal parity fields MUST NOT alter the public evidence shape. One queue request MUST NOT walk or parse the Markdown corpus, invoke embedding or model scoring, reconstruct the graph, or acquire the Markdown writer boundary. It SHALL preserve unchanged review identity and dismissal behavior, report coverage and truncation honestly, and leave embedding-proximity discovery available only through the explicit per-page suggestion operation.

#### Scenario: Small queue limit does bounded work at vault scale
- **WHEN** a current graph represents 3,600 eligible synthetic pages and the relation queue requests five source groups
- **THEN** candidate assembly uses one graph snapshot and a fixed number of indexed queries, beside one key-ordered query for each block of 500 pages that lists the pages
- **AND** a block query visits only the rows of its own block
- **AND** it performs zero full-vault Markdown parses and zero corpus cosine searches

#### Scenario: Concurrent mutations do not serialize the queue read
- **WHEN** mutation requests are active while a relation queue read begins
- **THEN** the queue reads a coherent published snapshot without taking the mutation boundary
- **AND** legitimate mutation-busy outcomes elsewhere do not force the queue into a corpus fallback

#### Scenario: Unavailable graph returns a typed state
- **WHEN** no current validated graph snapshot is available
- **THEN** the queue returns bounded `warming`, `pending`, or `unavailable` state with retry guidance and no candidate groups
- **AND** it does not fall back to a Markdown census or embedding work

#### Scenario: Indexed candidates preserve review fingerprints exactly
- **WHEN** an unchanged synthetic corpus is evaluated by the pre-change deterministic generators and by the graph-native batch
- **THEN** every candidate's public evidence object, stable ref, signal version, fingerprint, ordering, and dismissal visibility are byte-for-byte equivalent
- **AND** a body-wikilink candidate retains its authored target spelling and first-occurrence behavior while its public evidence remains exactly `source_path` plus `target`

#### Scenario: A read that was cut short says why
- **WHEN** the time of the call ends before the queue can answer, or the access rules change while its pages are judged
- **THEN** the queue returns `warming` with no candidate groups, names that reason and offers a retry at once
- **AND** it does not say that the graph is being rebuilt
