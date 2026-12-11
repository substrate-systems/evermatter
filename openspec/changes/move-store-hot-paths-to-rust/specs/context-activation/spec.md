## ADDED Requirements

### Requirement: The native lexical stage runs as one GIL-released call

When the native lexical engine serves activation's lexical stage, one native call SHALL look up postings, compute statistics and score. That call SHALL release the GIL for its whole length. Only the query's stems, its limits and a handle to the admitted set SHALL cross into that call. An admitted set SHALL cross once for each content digest, not once for each query.

#### Scenario: An admitted set crosses once

- **WHEN** a restricted caller activates two turns with the same admitted set
- **THEN** the admitted set crosses into the native engine once
- **AND** the second query passes only its stems, its limits and the set's handle

### Requirement: The native lexical stage keeps its time beside busy threads

On the synthetic corpora of `scripts/activation_lexical_latency.py`, the native lexical stage SHALL keep its p95 within 1.5 times its unloaded p95. The bar applies beside two busy pure-Python threads at the service's GIL switch interval. The latency contract SHALL hold this ratio as a bar.

#### Scenario: Two busy threads do not stretch the stage past the bar

- **WHEN** the harness runs the native lexical stage on its synthetic corpus alone
- **AND** runs it again beside two busy pure-Python threads at the service's switch interval
- **THEN** the contended p95 is at most 1.5 times the unloaded p95

### Requirement: The native lexical stage ranks over the caller's admitted pages

The native lexical engine SHALL take its stems from the Python tokenizer and SHALL NOT tokenize text itself. For a caller with an admitted set, the engine's page count, average length and document frequencies SHALL cover only that caller's admitted pages. A page that the caller cannot see then moves no score.

#### Scenario: A withheld page moves no score

- **WHEN** a restricted caller activates a turn whose words occur on a page that the caller cannot see
- **THEN** the native engine's scores for the caller's admitted pages are the same as when that page does not exist

### Requirement: The native lexical ranking equals the reference ranking

The native lexical engine's paths, scores, order and tie-breaks SHALL equal Okapi BM25 over the admitted pages as `rank_bm25.BM25Okapi` 0.2.2 computes it. This includes the idf floor.

#### Scenario: The admitted ranking equivalence tests pass on the native engine

- **WHEN** the admitted ranking equivalence tests run against the native engine
- **THEN** every ranked path, score, order and tie-break equals the reference Okapi ranking over the admitted pages

### Requirement: A native lexical stage that cannot answer leaves the stage to the existing rung

The existing rung SHALL serve the stage with today's answer when the native module is missing or the native call fails. It SHALL also serve the stage when the native index holds another catalogue generation than the query's pinned one. The stage's span SHALL name the engine that served it.

#### Scenario: An index behind the catalogue leaves the stage to the existing rung

- **WHEN** a query is pinned to a catalogue generation that the native index does not hold
- **THEN** the existing rung serves the stage
- **AND** the stage's span names the existing rung as the engine that served
